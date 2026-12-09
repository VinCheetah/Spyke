"""Image validation, dimension inspection, resizing, background removal, and local caching utilities."""

from __future__ import annotations

import io
import re
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse

import httpx
import numpy as np
from PIL import Image, ImageOps

from spyke.config import settings

MAX_LOGO_BYTES = 8 * 1024 * 1024
MIN_LOGO_DIMENSION = 20
MAX_STORED_LOGO_DIMENSION = 512
_PREPROCESS_MAX_DIM = 768

_SVG_WIDTH_RE = re.compile(rb'\bwidth\s*=\s*["\'](\d+(?:\.\d+)?)', re.IGNORECASE)
_SVG_HEIGHT_RE = re.compile(rb'\bheight\s*=\s*["\'](\d+(?:\.\d+)?)', re.IGNORECASE)
_SVG_VIEWBOX_RE = re.compile(rb'\bviewBox\s*=\s*["\']\s*[\d.\-]+\s+[\d.\-]+\s+([\d.]+)\s+([\d.]+)', re.IGNORECASE)
_SVG_CONTENT_RE = re.compile(rb"<(?:path|circle|rect|polygon|polyline|ellipse|text|g|image|use|line)\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class ImageMetadata:
    """Validated image metadata extracted from raw or processed file bytes."""

    mime: str
    ext: str
    width: int | None
    height: int | None
    size_bytes: int
    has_alpha: bool = False

    @property
    def aspect_ratio(self) -> float | None:
        if self.width and self.height and self.height > 0:
            return self.width / self.height
        return None


def _parse_png(data: bytes) -> tuple[int, int] | None:
    if len(data) < 24 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    w, h = struct.unpack(">II", data[16:24])
    return (w, h) if w > 0 and h > 0 else None


def _parse_gif(data: bytes) -> tuple[int, int] | None:
    if len(data) < 10 or data[:6] not in (b"GIF87a", b"GIF89a"):
        return None
    w, h = struct.unpack("<HH", data[6:10])
    return (w, h) if w > 0 and h > 0 else None


def _parse_jpeg(data: bytes) -> tuple[int, int] | None:
    if len(data) < 4 or not data.startswith(b"\xff\xd8"):
        return None
    i = 2
    n = len(data)
    while i + 3 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        while i < n and data[i] == 0xFF:
            i += 1
        if i >= n:
            break
        marker = data[i]
        i += 1
        if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
            continue
        if i + 2 > n:
            break
        seg_len = struct.unpack(">H", data[i : i + 2])[0]
        if seg_len < 2 or i + seg_len > n:
            break
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if i + 7 <= n:
                h, w = struct.unpack(">HH", data[i + 3 : i + 7])
                return (w, h) if w > 0 and h > 0 else None
            break
        i += seg_len
    return None


def _parse_webp(data: bytes) -> tuple[int, int] | None:
    if len(data) < 30 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    chunk = data[12:16]
    if chunk == b"VP8 " and len(data) >= 30:
        w = struct.unpack("<H", data[26:28])[0] & 0x3FFF
        h = struct.unpack("<H", data[28:30])[0] & 0x3FFF
        return (w, h) if w > 0 and h > 0 else None
    if chunk == b"VP8L" and len(data) >= 25:
        b0, b1, b2, b3 = data[21], data[22], data[23], data[24]
        w = 1 + (b0 | ((b1 & 0x3F) << 8))
        h = 1 + (((b1 & 0xC0) >> 6) | (b2 << 2) | ((b3 & 0x0F) << 10))
        return (w, h) if w > 0 and h > 0 else None
    if chunk == b"VP8X" and len(data) >= 30:
        w = 1 + int.from_bytes(data[24:27], "little")
        h = 1 + int.from_bytes(data[27:30], "little")
        return (w, h) if w > 0 and h > 0 else None
    return None


def _parse_ico(data: bytes) -> tuple[int, int] | None:
    if len(data) < 22 or data[:4] != b"\x00\x00\x01\x00":
        return None
    count = struct.unpack("<H", data[4:6])[0]
    if count == 0:
        return None
    best: tuple[int, int] = (0, 0)
    for idx in range(min(count, 16)):
        off = 6 + idx * 16
        if off + 2 > len(data):
            break
        w = data[off] or 256
        h = data[off + 1] or 256
        if w * h > best[0] * best[1]:
            best = (w, h)
    return best if best[0] > 0 else None


def _parse_svg(data: bytes) -> tuple[int | None, int | None] | None:
    head = data[:4096].lstrip()
    if (
        not (head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in head))
        and b"<svg" not in data[:4096].lower()
    ):
        return None
    if b"<html" in head.lower() or b"<!doctype html" in head.lower():
        return None
    if not _SVG_CONTENT_RE.search(data[:65536]):
        return None
    wm = _SVG_WIDTH_RE.search(head)
    hm = _SVG_HEIGHT_RE.search(head)
    if wm and hm:
        return int(float(wm.group(1))), int(float(hm.group(1)))
    vb = _SVG_VIEWBOX_RE.search(head)
    if vb:
        return int(float(vb.group(1))), int(float(vb.group(2)))
    return None, None


_PILLOW_FORMAT_MAP: dict[str, tuple[str, str]] = {
    "AVIF": ("image/avif", "avif"),
    "PNG": ("image/png", "png"),
    "JPEG": ("image/jpeg", "jpg"),
    "WEBP": ("image/webp", "webp"),
    "GIF": ("image/gif", "gif"),
    "ICO": ("image/x-icon", "ico"),
    "BMP": ("image/bmp", "bmp"),
    "TIFF": ("image/tiff", "tiff"),
}


def _inspect_via_pillow(data: bytes) -> ImageMetadata | None:
    """Fallback image inspection using Pillow (handles AVIF, BMP, TIFF, and non-standard headers)."""
    try:
        with Image.open(io.BytesIO(data)) as im:
            fmt = (im.format or "").upper()
            mapped = _PILLOW_FORMAT_MAP.get(fmt)
            if mapped is None:
                return None
            w, h = im.size
            min_dim = 16 if fmt == "ICO" else MIN_LOGO_DIMENSION
            if w < min_dim or h < min_dim:
                return None
            has_alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
            return ImageMetadata(mapped[0], mapped[1], w, h, len(data), has_alpha=has_alpha)
    except Exception:
        return None


def inspect_image_bytes(data: bytes, content_type: str | None = None) -> ImageMetadata | None:
    """Validate raw bytes as a real image and extract format and dimensions."""
    if not data or len(data) < 32 or len(data) > MAX_LOGO_BYTES:
        return None

    # Reject HTML error pages disguised with HTTP 200
    head_low = data[:512].lstrip().lower()
    if head_low.startswith((b"<!doctype html", b"<html", b"<?php", b"{")):
        return None

    if dims := _parse_png(data):
        if dims[0] < MIN_LOGO_DIMENSION or dims[1] < MIN_LOGO_DIMENSION:
            return None
        return ImageMetadata("image/png", "png", dims[0], dims[1], len(data))

    if dims := _parse_jpeg(data):
        if dims[0] < MIN_LOGO_DIMENSION or dims[1] < MIN_LOGO_DIMENSION:
            return None
        return ImageMetadata("image/jpeg", "jpg", dims[0], dims[1], len(data))

    if dims := _parse_webp(data):
        if dims[0] < MIN_LOGO_DIMENSION or dims[1] < MIN_LOGO_DIMENSION:
            return None
        return ImageMetadata("image/webp", "webp", dims[0], dims[1], len(data))

    if dims := _parse_gif(data):
        if dims[0] < MIN_LOGO_DIMENSION or dims[1] < MIN_LOGO_DIMENSION:
            return None
        return ImageMetadata("image/gif", "gif", dims[0], dims[1], len(data))

    if dims := _parse_ico(data):
        if dims[0] < 16 or dims[1] < 16:
            return None
        return ImageMetadata("image/x-icon", "ico", dims[0], dims[1], len(data))

    if (svg_dims := _parse_svg(data)) is not None:
        w, h = svg_dims
        if w is not None and h is not None and (w < MIN_LOGO_DIMENSION or h < MIN_LOGO_DIMENSION):
            return None
        return ImageMetadata("image/svg+xml", "svg", w, h, len(data), has_alpha=True)

    # Pillow fallback for AVIF, BMP, TIFF, and non-standard JPEG/WebP headers
    if pillow_meta := _inspect_via_pillow(data):
        return pillow_meta

    # Fallback if content_type indicates jpeg without standard SOF
    if content_type and "jpeg" in content_type.lower() and data.startswith(b"\xff\xd8"):
        return ImageMetadata("image/jpeg", "jpg", None, None, len(data))

    return None


def _resize_rgba_premultiplied(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    """Resize an RGBA image with premultiplied alpha so transparent edges never bleed dark/white halos."""
    if img.size == (target_w, target_h):
        return img
    rgba = img if img.mode == "RGBA" else img.convert("RGBA")
    return rgba.convert("RGBa").resize((target_w, target_h), Image.Resampling.LANCZOS).convert("RGBA")


def _fit_max_dimension(img: Image.Image, max_dim: int) -> Image.Image:
    w, h = img.size
    longest = max(w, h)
    if longest <= max_dim or longest <= 0:
        return img
    scale = max_dim / float(longest)
    new_w = max(1, round(w * scale))
    new_h = max(1, round(h * scale))
    return _resize_rgba_premultiplied(img, new_w, new_h)


def _detect_uniform_border_bg(rgb: np.ndarray, *, is_lossy: bool) -> tuple[np.ndarray, float] | None:
    """Detect whether the outer border & corners share a uniform solid background color.

    Returns ``(bg_rgb, distance_threshold)`` when safe to flood-fill, or ``None``.
    """
    h, w, _ = rgb.shape
    if h < 12 or w < 12:
        return None

    patch = min(4, max(2, min(h, w) // 16))
    corners = [
        rgb[:patch, :patch].reshape(-1, 3),
        rgb[:patch, -patch:].reshape(-1, 3),
        rgb[-patch:, :patch].reshape(-1, 3),
        rgb[-patch:, -patch:].reshape(-1, 3),
    ]
    corner_meds = [np.median(c, axis=0) for c in corners]
    corner_stds = [float(np.mean(np.std(c, axis=0))) for c in corners]

    # Pick the best consensus among corners (handles circular crests touching edges, or 3/4 clean corners)
    best_group: list[int] = []
    for i in range(4):
        if corner_stds[i] > 14.0:
            continue
        group = [
            j
            for j in range(4)
            if corner_stds[j] <= 14.0 and float(np.linalg.norm(corner_meds[i] - corner_meds[j])) <= 22.0
        ]
        if len(group) > len(best_group):
            best_group = group

    if len(best_group) < 3:
        return None

    agreed_pixels = np.concatenate([corners[idx] for idx in best_group], axis=0)
    bg_rgb = np.median(agreed_pixels, axis=0).astype(np.float32)

    is_near_white = float(bg_rgb.min()) >= 220.0 and float(bg_rgb.max() - bg_rgb.min()) <= 28.0
    is_near_black = float(bg_rgb.max()) <= 32.0 and float(bg_rgb.max() - bg_rgb.min()) <= 22.0

    # Sample the full 2px outer border ring
    ring_parts = [
        rgb[:2, :].reshape(-1, 3),
        rgb[-2:, :].reshape(-1, 3),
        rgb[:, :2].reshape(-1, 3),
        rgb[:, -2:].reshape(-1, 3),
    ]
    border_pixels = np.concatenate(ring_parts, axis=0)
    border_dists = np.linalg.norm(border_pixels - bg_rgb, axis=1)

    if is_near_white:
        match_ratio = float((border_dists <= 28.0).mean())
        if match_ratio < 0.40:
            return None
        thresh = 28.0 if is_lossy else 22.0
        return bg_rgb, thresh

    # For black or solid colored backgrounds, require stronger uniformity across all 4 corners and border
    if len(best_group) < 4:
        return None
    if is_near_black:
        match_ratio = float((border_dists <= 22.0).mean())
        if match_ratio < 0.65:
            return None
        thresh = 22.0 if is_lossy else 16.0
        return bg_rgb, thresh

    match_ratio = float((border_dists <= 18.0).mean())
    if match_ratio < 0.78:
        return None
    return bg_rgb, (20.0 if is_lossy else 15.0)


def _flood_fill_border_connected(eligible: np.ndarray) -> np.ndarray:
    """Fast 4-connected flood-fill from image perimeter on a boolean eligibility grid."""
    h, w = eligible.shape
    mask = np.zeros((h, w), dtype=bool)
    mask[0, :] = eligible[0, :]
    mask[-1, :] = eligible[-1, :]
    mask[:, 0] = eligible[:, 0]
    mask[:, -1] = eligible[:, -1]

    if not mask.any():
        return mask

    # Iterative vectorized 4-neighbor expansion (very fast for <= 768px logo images)
    max_iters = h + w
    for it in range(max_iters):
        prev = mask.copy() if (it % 8 == 0 or it == max_iters - 1) else None
        mask[1:] |= mask[:-1] & eligible[1:]
        mask[:-1] |= mask[1:] & eligible[:-1]
        mask[:, 1:] |= mask[:, :-1] & eligible[:, 1:]
        mask[:, :-1] |= mask[:, 1:] & eligible[:, :-1]
        if prev is not None and np.array_equal(mask, prev):
            break
    return mask


def _remove_uniform_border_background(arr: np.ndarray, *, is_lossy: bool) -> np.ndarray:
    """Safely remove an edge-connected uniform background and decontaminate anti-aliased fringes."""
    rgb = arr[:, :, :3].astype(np.float32)
    alpha = arr[:, :, 3].astype(np.float32)

    # Skip if the image already has meaningful transparency
    border_alpha = np.concatenate([alpha[0, :], alpha[-1, :], alpha[:, 0], alpha[:, -1]])
    if float((alpha < 250.0).mean()) >= 0.02 or float((border_alpha < 250.0).mean()) >= 0.12:
        return arr

    detected = _detect_uniform_border_bg(rgb, is_lossy=is_lossy)
    if detected is None:
        return arr
    bg_rgb, thresh = detected

    dists = np.linalg.norm(rgb - bg_rgb, axis=2)
    eligible = dists <= thresh
    bg_mask = _flood_fill_border_connected(eligible)

    removed_frac = float(bg_mask.mean())
    if removed_frac < 0.015 or removed_frac > 0.90:
        return arr

    # Verify remaining foreground is cohesive and not almost empty
    if int((~bg_mask).sum()) < 64:
        return arr

    out = arr.copy()
    out[bg_mask, 3] = 0

    # Soft anti-aliased edge feathering + color decontamination on 2px perimeter touching background
    rim1 = np.zeros_like(bg_mask)
    rim1[1:] |= bg_mask[:-1]
    rim1[:-1] |= bg_mask[1:]
    rim1[:, 1:] |= bg_mask[:, :-1]
    rim1[:, :-1] |= bg_mask[:, 1:]
    rim1 &= ~bg_mask

    rim2 = np.zeros_like(bg_mask)
    rim2[1:] |= rim1[:-1]
    rim2[:-1] |= rim1[1:]
    rim2[:, 1:] |= rim1[:, :-1]
    rim2[:, :-1] |= rim1[:, 1:]
    rim2 &= ~(bg_mask | rim1)

    edge_zone = rim1 | rim2
    soft_band = 36.0 if is_lossy else 28.0
    soft_hi = thresh + soft_band

    ey, ex = np.where(edge_zone & (dists < soft_hi))
    if len(ey) > 0:
        ed = dists[ey, ex]
        a_norm = np.clip((ed - thresh) / soft_band, 0.0, 1.0)
        # Keep non-trivial foreground tint and unmix background contamination: C = a*F + (1-a)*B
        denom = np.maximum(a_norm, 0.18)[:, None]
        obs = rgb[ey, ex]
        unmixed = (obs - (1.0 - a_norm[:, None]) * bg_rgb[None, :]) / denom
        unmixed = np.clip(unmixed, 0.0, 255.0).astype(np.uint8)
        out[ey, ex, :3] = unmixed
        out[ey, ex, 3] = np.round(a_norm * 255.0).astype(np.uint8)

    return out


def _trim_transparent_margins(arr: np.ndarray, *, pad_ratio: float = 0.025) -> np.ndarray:
    """Crop empty transparent borders while keeping a clean subtle safety padding."""
    alpha = arr[:, :, 3]
    ys, xs = np.where(alpha > 8)
    if len(ys) == 0 or len(xs) == 0:
        return arr
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    ch, cw = y1 - y0, x1 - x0
    if ch < 8 or cw < 8:
        return arr
    h, w = arr.shape[:2]
    if y0 == 0 and x0 == 0 and y1 == h and x1 == w:
        return arr

    cropped = arr[y0:y1, x0:x1]
    pad = max(2, min(10, round(max(ch, cw) * pad_ratio)))
    canvas = np.zeros((ch + 2 * pad, cw + 2 * pad, 4), dtype=np.uint8)
    canvas[pad : pad + ch, pad : pad + cw] = cropped
    return canvas


def _open_pillow_rgba(data: bytes, meta: ImageMetadata) -> Image.Image | None:
    try:
        with Image.open(io.BytesIO(data)) as raw_im:
            raw_any = cast(Any, raw_im)
            if meta.ext == "ico" and hasattr(raw_any, "ico"):
                sizes = sorted(raw_any.ico.sizes(), key=lambda s: s[0] * s[1], reverse=True)
                if sizes:
                    raw_any.size = sizes[0]
            raw_im.load()
            transposed = ImageOps.exif_transpose(raw_im)
            return transposed.convert("RGBA")
    except Exception:
        return None


def process_logo_image(
    data: bytes,
    meta: ImageMetadata,
    *,
    remove_bg: bool = True,
    max_dim: int = MAX_STORED_LOGO_DIMENSION,
    trim: bool = True,
) -> tuple[bytes, ImageMetadata]:
    """Normalize a validated logo image: safe background removal, margin trimming, and aspect-safe resizing."""
    if meta.ext == "svg":
        return data, meta

    rgba_im = _open_pillow_rgba(data, meta)
    if rgba_im is None:
        return data, meta

    # Pre-cap huge images before flood-fill so processing stays sub-100ms
    rgba_im = _fit_max_dimension(rgba_im, _PREPROCESS_MAX_DIM)
    arr = np.array(rgba_im, dtype=np.uint8)

    if remove_bg:
        is_lossy = meta.ext in ("jpg", "jpeg", "webp")
        arr = _remove_uniform_border_background(arr, is_lossy=is_lossy)

    has_alpha = bool((arr[:, :, 3] < 250).any())
    if trim and has_alpha:
        arr = _trim_transparent_margins(arr)

    processed_im = Image.fromarray(arr, mode="RGBA")
    processed_im = _fit_max_dimension(processed_im, max_dim)

    final_arr = np.array(processed_im, dtype=np.uint8)
    has_alpha = bool((final_arr[:, :, 3] < 250).any())
    w, h = processed_im.size

    png_buf = io.BytesIO()
    processed_im.save(png_buf, format="PNG", optimize=True)
    png_bytes = png_buf.getvalue()

    # Keep lossless PNG whenever transparency exists or file is reasonably compact
    if has_alpha or len(png_bytes) <= 80 * 1024:
        return png_bytes, ImageMetadata(
            mime="image/png",
            ext="png",
            width=w,
            height=h,
            size_bytes=len(png_bytes),
            has_alpha=has_alpha,
        )

    # For large opaque photographic crests, store high-quality JPEG if noticeably smaller
    jpg_buf = io.BytesIO()
    processed_im.convert("RGB").save(jpg_buf, format="JPEG", quality=90, optimize=True)
    jpg_bytes = jpg_buf.getvalue()
    if len(jpg_bytes) < len(png_bytes) * 0.75:
        return jpg_bytes, ImageMetadata(
            mime="image/jpeg",
            ext="jpg",
            width=w,
            height=h,
            size_bytes=len(jpg_bytes),
            has_alpha=False,
        )

    return png_bytes, ImageMetadata(
        mime="image/png",
        ext="png",
        width=w,
        height=h,
        size_bytes=len(png_bytes),
        has_alpha=has_alpha,
    )


def inspect_cached_logo_file(file_path: Path) -> tuple[bool, int]:
    """Return ``(has_alpha, file_size_bytes)`` for a cached club logo file."""
    if not file_path.is_file():
        return False, 0
    size_bytes = file_path.stat().st_size
    if file_path.suffix.lower() == ".svg":
        return True, size_bytes
    try:
        with Image.open(file_path) as im:
            if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                alpha = im.convert("RGBA").getchannel("A")
                extrema = alpha.getextrema()
                low = extrema[0]
                return isinstance(low, (int, float)) and low < 250, size_bytes
    except Exception:
        pass
    return False, size_bytes


def club_logos_dir(data_dir: Path | None = None) -> Path:
    """Return (and ensure) the directory where downloaded club logos are stored."""
    base = data_dir or settings.data_dir
    target = base / "logos" / "clubs"
    target.mkdir(parents=True, exist_ok=True)
    return target


def logos_archive_dir(archive_dir: Path | None = None) -> Path:
    """Return (and ensure) the directory where logo source caches are stored."""
    base = archive_dir or settings.archive_dir
    target = base / "logos"
    target.mkdir(parents=True, exist_ok=True)
    return target


def save_club_logo_file(
    code_ffvb: str,
    data: bytes,
    meta: ImageMetadata,
    *,
    data_dir: Path | None = None,
) -> str:
    """Persist validated image bytes for a club atomically, then remove stale extensions."""
    directory = club_logos_dir(data_dir)
    filename = f"{code_ffvb}.{meta.ext}"
    target = directory / filename
    tmp = directory / f".{filename}.tmp"
    tmp.write_bytes(data)
    tmp.replace(target)
    for old in directory.glob(f"{code_ffvb}.*"):
        if old.name != filename:
            old.unlink(missing_ok=True)
    return filename


def delete_club_logo_file(code_ffvb: str, *, data_dir: Path | None = None) -> None:
    """Remove any cached logo file for the given club code."""
    directory = club_logos_dir(data_dir)
    for old in directory.glob(f"{code_ffvb}.*"):
        old.unlink(missing_ok=True)


_IMAGE_ACCEPT_HEADER = "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8"


def _origin_referer(url: str) -> str | None:
    parsed = urlparse(url)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}/"
    return None


def is_safe_public_url(url: str) -> bool:
    """Return True if ``url`` is an http(s) URL not targeting localhost or private/reserved IPs."""
    import ipaddress
    import socket

    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower().strip(".")
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        return False
    try:
        ip_obj = ipaddress.ip_address(host)
        return not (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        )
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return True  # Let httpx handle DNS errors or mocked test transports
    for _family, _type, _proto, _canon, sockaddr in infos:
        try:
            ip_obj = ipaddress.ip_address(sockaddr[0])
        except ValueError:
            continue
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            return False
    return True


async def _read_bounded_async(resp: httpx.Response, max_bytes: int = MAX_LOGO_BYTES) -> bytes | None:
    buf = bytearray()
    async for chunk in resp.aiter_bytes(64 * 1024):
        if chunk:
            buf.extend(chunk)
            if len(buf) > max_bytes:
                return None
    return bytes(buf)


def _read_bounded_sync(resp: httpx.Response, max_bytes: int = MAX_LOGO_BYTES) -> bytes | None:
    buf = bytearray()
    for chunk in resp.iter_bytes(64 * 1024):
        if chunk:
            buf.extend(chunk)
            if len(buf) > max_bytes:
                return None
    return bytes(buf)


async def async_download_image(
    client: httpx.AsyncClient,
    url: str,
) -> tuple[bytes, ImageMetadata] | None:
    """Download an image URL with bounded streaming and return bytes + validated metadata, or None."""
    if not is_safe_public_url(url):
        return None
    req_headers = {"Accept": _IMAGE_ACCEPT_HEADER}
    try:
        async with client.stream("GET", url, headers=req_headers) as resp:
            if resp.status_code == 403 and (ref := _origin_referer(url)):
                pass
            elif resp.status_code >= 400:
                return None
            else:
                data = await _read_bounded_async(resp)
                if data is None:
                    return None
                meta = inspect_image_bytes(data, resp.headers.get("content-type"))
                return (data, meta) if meta is not None else None
        ref = _origin_referer(url)
        if not ref:
            return None
        async with client.stream("GET", url, headers={**req_headers, "Referer": ref}) as resp:
            if resp.status_code >= 400:
                return None
            data = await _read_bounded_async(resp)
            if data is None:
                return None
            meta = inspect_image_bytes(data, resp.headers.get("content-type"))
            return (data, meta) if meta is not None else None
    except httpx.HTTPError:
        return None


def download_image_sync(url: str, *, timeout: float = 12.0) -> tuple[bytes, ImageMetadata] | None:
    """Synchronous helper to download and validate one logo URL with SSRF guard and size cap."""
    if not is_safe_public_url(url):
        return None
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": _IMAGE_ACCEPT_HEADER,
    }
    try:
        with httpx.Client(headers=headers, follow_redirects=True, timeout=timeout) as client:
            with client.stream("GET", url) as resp:
                if resp.status_code == 403 and _origin_referer(url):
                    need_retry = True
                elif resp.status_code >= 400:
                    return None
                else:
                    need_retry = False
                    data = _read_bounded_sync(resp)
                    if data is None:
                        return None
                    meta = inspect_image_bytes(data, resp.headers.get("content-type"))
                    return (data, meta) if meta is not None else None
            if need_retry and (ref := _origin_referer(url)):
                with client.stream("GET", url, headers={"Referer": ref}) as resp:
                    if resp.status_code >= 400:
                        return None
                    data = _read_bounded_sync(resp)
                    if data is None:
                        return None
                    meta = inspect_image_bytes(data, resp.headers.get("content-type"))
                    return (data, meta) if meta is not None else None
    except httpx.HTTPError:
        return None
    return None
