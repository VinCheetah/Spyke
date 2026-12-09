"""Extract club logo candidates from official FFVB club websites."""

from __future__ import annotations

import asyncio
import json
import re
import unicodedata
import warnings
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup, Tag, XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

DEFAULT_WEBSITE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
}

_SOCIAL_HOSTS = (
    "facebook.com",
    "fb.com",
    "instagram.com",
    "twitter.com",
    "x.com",
    "tiktok.com",
    "youtube.com",
    "linkedin.com",
)

_HOSTED_SUBDOMAIN_ROOTS = (
    "clubeo.com",
    "sportsregions.fr",
    "wixsite.com",
    "jimdo.com",
    "jimdofree.com",
    "e-monsite.com",
    "free.fr",
    "wordpress.com",
    "assoconnect.com",
    "helloasso.com",
    "kalisport.com",
    "footeo.com",
    "blogspot.com",
    "linktr.ee",
)

_BAD_URL_PATTERNS = (
    "facebook.com",
    "fbcdn.",
    "twitter.com",
    "instagram.com",
    "youtube.com",
    "tiktok.com",
    "linkedin.com",
    "clubeo-apple-icon",
    "wix.com/favicon",
    "assets.jimstatic.com",
    "gravatar.com/blavatar",
    "assets.assoconnect.com/legacy/assoconnect.com",
    "logo-asptt-federal",
    "badge-playstore",
    "badge-appstore",
    "play.google.com",
    "apps.apple.com",
    "ffvb.org",
    "ffvolley.org",
    "cookie",
    "gdpr",
    "axeptio",
    "tarteaucitron",
    "rgpd",
    "s0.wp.com",
    "s.w.org",
    "wordpress.com/i/",
    "e-monsite.com/medias/static",
    "default_favicon",
    "static.wixstatic.com/media/11062b_",
)

_GENERIC_CLUB_WORDS = frozenset(
    {
        "VOLLEY",
        "BALL",
        "VOLLEYBALL",
        "CLUB",
        "SPORT",
        "SPORTS",
        "SPORTIF",
        "SPORTIVE",
        "ASSOCIATION",
        "ASS",
        "UNION",
        "ENTENTE",
        "SAINT",
        "SAINTE",
        "MUNICIPAL",
        "ATHLETIC",
        "ATHLETIQUE",
        "OLYMPIQUE",
        "JEUNESSE",
        "STADE",
        "ETOILE",
        "AMICALE",
        "AVENIR",
    }
)

_LOGO_FILENAME_WORDS = frozenset(
    {
        "LOGO",
        "LOGOS",
        "BLASON",
        "ECUSSON",
        "CREST",
        "EMBLEME",
        "EMBLEM",
        "BADGE",
        "FANION",
        "SIGLE",
        "ARMOIRIE",
        "BRAND",
        "IDENTITE",
        "ENTETE",
        "LOGOTYPE",
    }
)

_BAD_FILENAME_WORDS = frozenset(
    {
        "PHOTO",
        "PHOTOS",
        "EQUIPE",
        "EQUIPES",
        "TEAM",
        "MATCH",
        "TOURNOI",
        "STAGE",
        "AFFICHE",
        "FLYER",
        "BANNER",
        "BANNIERE",
        "SLIDER",
        "CAROUSEL",
        "HERO",
        "BACKGROUND",
        "COVER",
        "COUVERTURE",
        "WALLPAPER",
        "ACTUALITE",
        "ACTUALITES",
        "NEWS",
        "ARTICLE",
        "SPONSOR",
        "SPONSORS",
        "PARTENAIRE",
        "PARTENAIRES",
        "PARTNER",
        "FFVB",
        "FFVOLLEY",
        "MAIRIE",
        "REGION",
        "DEPARTEMENT",
        "CONSEIL",
        "ERREA",
        "HUMMEL",
        "KAPPA",
        "MACRON",
        "MIZUNO",
        "ASICS",
        "ADIDAS",
        "NIKE",
        "MOLTEN",
        "MIKASA",
        "INTERSPORT",
        "DECATHLON",
        "QRCODE",
        "PLACEHOLDER",
        "AVATAR",
        "SPINNER",
        "LOADER",
        "ARROW",
        "CHEVRON",
        "BURGER",
        "FACEBOOK",
        "INSTAGRAM",
        "TWITTER",
        "YOUTUBE",
        "TIKTOK",
        "WHATSAPP",
        "CALENDRIER",
        "RESULTAT",
        "PODIUM",
    }
)

_CAMERA_FILENAME_RE = re.compile(r"^(?:dsc|img|pxl|vid|mvimg|screenshot|capture)[-_]?\d{3,}", re.IGNORECASE)
_UUID_ONLY_RE = re.compile(r"^[0-9a-f]{16,}$", re.IGNORECASE)
_DIM_IN_URL_RE = re.compile(r"(?<!\d)(\d{2,4})x(\d{2,4})(?!\d)", re.IGNORECASE)
_BG_URL_RE = re.compile(r"background(?:-image)?\s*:[^;]*url\(\s*['\"]?([^'\")\s]+)['\"]?\s*\)", re.IGNORECASE)
_META_REFRESH_RE = re.compile(r"url\s*=\s*['\"]?([^'\"\s;>]+)", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class WebsiteLogoCandidate:
    """Candidate logo discovered on an official club website."""

    url: str
    kind: str
    score: float
    reason: str
    extra: str = ""


def _strip_accents(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", value) if not unicodedata.combining(c))


def normalize_club_website(raw: str | None) -> str | None:
    """Normalize a club website URL, returning None for empty, malformed, or social-only URLs."""
    text = (raw or "").strip()
    if not text or " " in text:
        return None
    if not text.startswith(("http://", "https://")):
        text = "https://" + text
    parsed = urlparse(text)
    if not parsed.netloc or "." not in parsed.netloc:
        return None
    host = parsed.netloc.lower().split(":")[0].strip(".")
    if any(host == s or host.endswith(f".{s}") for s in _SOCIAL_HOSTS):
        return None
    return parsed._replace(netloc=parsed.netloc.lower()).geturl()


def normalize_website_domain(raw: str | None) -> str | None:
    """Extract normalized apex/host domain (without leading www.) for cross-source matching."""
    text = (raw or "").strip()
    if not text or " " in text:
        return None
    if not text.startswith(("http://", "https://")):
        text = "https://" + text
    host = urlparse(text).netloc.lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    if not host or "." not in host or any(s in host for s in _SOCIAL_HOSTS):
        return None
    return host


def _is_bad_candidate(url: str, alt: str) -> bool:
    if not url or url.startswith("data:"):
        return True
    low = f"{url} {alt}".lower()
    return any(pattern in low for pattern in _BAD_URL_PATTERNS)


def _attr_text(tag: Tag) -> str:
    cls = tag.get("class")
    cls_str = " ".join(str(c) for c in cls) if isinstance(cls, list) else str(cls or "")
    return f"{cls_str} {tag.get('id') or ''}".lower()


def _club_identity_tokens(club_name: str, club_city: str | None = None) -> tuple[set[str], set[str]]:
    """Build distinctive club/city tokens and acronym variants for filename matching."""
    raw_words = re.sub(r"[^A-Z0-9]+", " ", _strip_accents(club_name).upper()).split()
    tokens = {w for w in raw_words if len(w) >= 3 and w not in _GENERIC_CLUB_WORDS}
    if club_city:
        city_words = re.sub(r"[^A-Z0-9]+", " ", _strip_accents(club_city).upper()).split()
        tokens.update(w for w in city_words if len(w) >= 3 and w not in {"SUR", "LES", "DES", "AUX"})

    acronyms: set[str] = set()
    sig_words = [w for w in raw_words if w not in {"DE", "DU", "DES", "LA", "LE", "LES", "SUR", "EN"}]
    if len(sig_words) >= 2:
        init = "".join(w[0] for w in sig_words)
        if len(init) >= 3:
            acronyms.add(init)
        if len(sig_words[0]) <= 3 and len(sig_words) >= 3:
            acronyms.add(sig_words[0] + "".join(w[0] for w in sig_words[1:]))
    for w in raw_words:
        if 3 <= len(w) <= 7 and w not in _GENERIC_CLUB_WORDS and len(raw_words) <= 2:
            acronyms.add(w)
    return tokens, acronyms


def _tokenize_filename(stem: str) -> list[str]:
    ascii_stem = _strip_accents(stem)
    # Split camelCase before upper-casing: LogoPLAVB -> Logo PLAVB
    camel = re.sub(r"([a-z])([A-Z])", r"\1 \2", ascii_stem)
    camel = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", camel)
    return [t for t in re.sub(r"[^A-Z0-9]+", " ", camel.upper()).split() if t]


def _analyze_filename_and_path(
    full_url: str,
    club_words: set[str],
    club_acronyms: set[str],
) -> tuple[int, list[str]]:
    """Score URL filename & path segments (excluding host) for logo likelihood."""
    parsed = urlparse(full_url)
    path = unquote(parsed.path or "")
    segments = [s for s in path.split("/") if s]
    filename = segments[-1] if segments else ""
    if "." in filename:
        stem, ext = filename.rsplit(".", 1)
        ext = ext.lower()
    else:
        stem, ext = filename, ""

    tokens = _tokenize_filename(stem)
    token_set = set(tokens)
    stem_compact = re.sub(r"[^A-Z0-9]", "", _strip_accents(stem).upper())
    path_tokens = set(_tokenize_filename(" ".join(segments[:-1])))

    delta = 0
    reasons: list[str] = []

    if _CAMERA_FILENAME_RE.match(stem):
        return -55, ["photo camera filename"]

    if any(bad in token_set for bad in _BAD_FILENAME_WORDS):
        return -50, ["non-logo filename"]

    # Check dimension patterns encoded in filename or resize path (e.g. 1200x630 banner vs 16x16 icon)
    for m in _DIM_IN_URL_RE.finditer(path):
        w, h = int(m.group(1)), int(m.group(2))
        if w > 0 and h > 0:
            ratio = w / h
            if ratio > 3.2 or ratio < 0.31:
                delta -= 35
                reasons.append(f"banner dims {w}x{h} in url")
                break
            if max(w, h) <= 24:
                delta -= 25
                reasons.append(f"tiny dims {w}x{h} in url")
                break

    has_logo_kw = bool(token_set & _LOGO_FILENAME_WORDS) or "LOGO" in stem_compact or "BLASON" in stem_compact
    if has_logo_kw:
        delta += 24
        reasons.append("logo keyword in filename")
    elif "LOGO" in path_tokens or "LOGOS" in path_tokens or "BRAND" in path_tokens:
        delta += 10
        reasons.append("logo folder in path")

    club_hit = any(w in token_set or (len(w) >= 4 and w in stem_compact) for w in club_words)
    acronym_hit = any(a in token_set or a == stem_compact or (len(a) >= 4 and a in stem_compact) for a in club_acronyms)
    if club_hit or acronym_hit:
        delta += 18 if has_logo_kw else 12
        reasons.append("club token in filename")

    if ext == "svg" and (has_logo_kw or club_hit or acronym_hit):
        delta += 10
        reasons.append("svg logo")
    elif ext in ("png", "webp") and (has_logo_kw or club_hit or acronym_hit):
        delta += 6
    elif ext in ("jpg", "jpeg") and not has_logo_kw and not club_hit and _UUID_ONLY_RE.match(stem):
        delta -= 10

    return delta, reasons


def _parse_srcset_best(raw_srcset: str) -> str:
    """Pick the highest-resolution non-data URL from a responsive ``srcset`` attribute."""
    best_url = ""
    best_weight = -1.0
    for part in raw_srcset.split(","):
        pieces = part.strip().split()
        if not pieces:
            continue
        candidate = pieces[0].strip()
        if not candidate or candidate.startswith("data:"):
            continue
        weight = 1.0
        if len(pieces) >= 2:
            desc = pieces[1].strip().lower()
            if desc.endswith("w") and desc[:-1].isdigit():
                weight = float(int(desc[:-1]))
            elif desc.endswith("x"):
                try:
                    weight = float(desc[:-1]) * 500.0
                except ValueError:
                    weight = 1.0
        if weight > best_weight:
            best_weight = weight
            best_url = candidate
    return best_url


def _pick_img_src(img: Tag) -> str:
    """Resolve the best real image URL for an ``<img>`` tag (including lazy attributes and ``<picture>``)."""
    for attr in ("data-src", "data-lazy-src", "data-original", "data-url", "data-fallback-src"):
        val = str(img.get(attr) or "").strip()
        if val and not val.startswith("data:"):
            return val

    for attr in ("data-srcset", "srcset"):
        raw_ss = str(img.get(attr) or "").strip()
        if raw_ss:
            picked = _parse_srcset_best(raw_ss)
            if picked:
                return picked

    parent = img.parent
    if isinstance(parent, Tag) and parent.name == "picture":
        for source in parent.find_all("source"):
            for attr in ("data-srcset", "srcset"):
                raw_ss = str(source.get(attr) or "").strip()
                if raw_ss:
                    picked = _parse_srcset_best(raw_ss)
                    if picked:
                        return picked

    src = str(img.get("src") or "").strip()
    if src and not src.startswith("data:"):
        return src
    return ""


def _parse_int_attr(val: Any) -> int | None:
    if val is None:
        return None
    m = re.match(r"^\s*(\d+)", str(val))
    return int(m.group(1)) if m else None


def _extract_json_ld_logos(soup: BeautifulSoup, base_url: str) -> list[str]:
    """Extract explicit ``logo`` URLs declared in Schema.org JSON-LD blocks."""
    urls: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for item in cast(list[Any], node):
                walk(item)
            return
        if not isinstance(node, dict):
            return
        mapping = cast(dict[str, Any], node)
        logo: Any = mapping.get("logo")
        if isinstance(logo, str) and logo.strip():
            urls.append(urljoin(base_url, logo.strip()))
        elif isinstance(logo, dict):
            logo_dict = cast(dict[str, Any], logo)
            for key in ("url", "contentUrl"):
                u: Any = logo_dict.get(key)
                if isinstance(u, str) and u.strip():
                    urls.append(urljoin(base_url, u.strip()))
                    break
        for val in mapping.values():
            if isinstance(val, (dict, list)):
                walk(val)

    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.IGNORECASE)}):
        raw = script.string or script.get_text() or ""
        if not raw.strip():
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        walk(data)
    return urls


def extract_website_logo_candidates(
    html_text: str,
    base_url: str,
    club_name: str,
    club_city: str | None = None,
) -> list[WebsiteLogoCandidate]:
    """Parse HTML from a club's official website and rank likely logo image URLs."""
    soup = BeautifulSoup(html_text, "lxml")
    club_words, club_acronyms = _club_identity_tokens(club_name, club_city)

    raw_candidates: list[WebsiteLogoCandidate] = []

    # 1. Explicit Schema.org JSON-LD organization/club logo
    for ld_url in _extract_json_ld_logos(soup, base_url):
        if _is_bad_candidate(ld_url, ""):
            continue
        fn_delta, fn_reasons = _analyze_filename_and_path(ld_url, club_words, club_acronyms)
        score = min(0.95, max(0.55, (86 + max(-20, min(10, fn_delta))) / 100.0))
        raw_candidates.append(
            WebsiteLogoCandidate(
                url=ld_url,
                kind="json_ld_logo",
                score=round(score, 3),
                reason=", ".join(["json-ld logo", *fn_reasons]),
            )
        )

    # 2. <img> elements (including lazy attributes, srcset, <picture>, and filename signals)
    for img in soup.find_all("img"):
        src = _pick_img_src(img)
        if not src:
            continue
        full = urljoin(base_url, src)
        alt = str(img.get("alt") or "")
        if _is_bad_candidate(full, alt):
            continue

        w_attr = _parse_int_attr(img.get("width"))
        h_attr = _parse_int_attr(img.get("height"))
        if (w_attr is not None and w_attr <= 4) or (h_attr is not None and h_attr <= 4):
            continue

        attrs = " ".join([_attr_text(img), alt.lower(), str(img.get("title") or "").lower()])
        parent_attrs = " ".join(_attr_text(p) for p in list(img.parents)[:4])

        raw_score = 0
        kind = "img"
        reason_parts: list[str] = []

        if "static-clubeo.com" in full and "/logo__" in full:
            raw_score = 96 if ("/250/" in full or "/500/" in full) else 89
            kind = "clubeo_logo"
            reason_parts.append("clubeo official club logo")
        elif (
            "sportsregions.fr/media/uploaded/sites/" in full
            and "/association/" in full
            and "logo" in f"{attrs} {full.lower()}"
        ):
            raw_score = 95
            kind = "sportsregions_logo"
            reason_parts.append("sportsregions association logo")
        elif "/upload/images/clubs/logo-" in full or "/upload/theme/kal-theme-logo" in full:
            raw_score = 91
            kind = "kalisport_logo"
            reason_parts.append("kalisport club logo")
        elif ".asptt.com/files/" in full and (
            "logo" in full.lower() or "header" in parent_attrs or "brand" in parent_attrs
        ):
            raw_score = 89
            kind = "asptt_logo"
            reason_parts.append("asptt club logo")
        else:
            if "custom-logo" in attrs:
                raw_score += 65
                kind = "wp_custom_logo"
                reason_parts.append("wordpress custom-logo")
            elif any(k in attrs for k in ("logo", "blason", "crest", "embleme", "ecusson", "badge")):
                raw_score += 50
                reason_parts.append("img logo attr")

            if any(k in parent_attrs for k in ("logo", "brand", "site-branding", "navbar-brand", "header-logo")):
                raw_score += 25
                reason_parts.append("brand container")
            elif any(k in parent_attrs for k in ("header", "navbar", "nav", "topbar")):
                raw_score += 10
                reason_parts.append("header")

            if any(
                bad in f"{attrs} {parent_attrs}"
                for bad in (
                    "sponsor",
                    "partenaire",
                    "partner",
                    "footer",
                    "actualite",
                    "/news/",
                    "pub-",
                    "banner",
                    "carousel",
                    "slider",
                )
            ):
                raw_score -= 55

            alt_up = _strip_accents(alt).upper()
            if any(w in alt_up for w in club_words) or any(a in alt_up for a in club_acronyms):
                raw_score += 14
                reason_parts.append("club token in alt")

            fn_delta, fn_reasons = _analyze_filename_and_path(full, club_words, club_acronyms)
            raw_score += fn_delta
            reason_parts.extend(fn_reasons)

            if w_attr and h_attr and h_attr > 0:
                ratio = w_attr / h_attr
                if ratio > 3.8 or ratio < 0.26:
                    raw_score -= 30
                    reason_parts.append(f"banner attr {w_attr}x{h_attr}")

        if raw_score >= 45:
            conf = min(0.95, max(0.55, raw_score / 100.0))
            raw_candidates.append(
                WebsiteLogoCandidate(
                    url=full,
                    kind=kind,
                    score=round(conf, 3),
                    reason=", ".join(dict.fromkeys(reason_parts)) or kind,
                    extra=alt[:80],
                )
            )

    # 3. Inline CSS background-image on logo/brand elements
    for el in soup.find_all(style=True):
        el_attrs = _attr_text(el)
        if not any(k in el_attrs for k in ("logo", "brand", "crest", "blason", "site-title")):
            continue
        style_str = str(el.get("style") or "")
        m = _BG_URL_RE.search(style_str)
        if not m:
            continue
        full = urljoin(base_url, m.group(1).strip())
        if _is_bad_candidate(full, ""):
            continue
        fn_delta, fn_reasons = _analyze_filename_and_path(full, club_words, club_acronyms)
        raw_score = 72 + fn_delta
        if raw_score >= 45:
            conf = min(0.92, max(0.55, raw_score / 100.0))
            raw_candidates.append(
                WebsiteLogoCandidate(
                    url=full,
                    kind="css_bg_logo",
                    score=round(conf, 3),
                    reason=", ".join(["css background logo", *fn_reasons]),
                )
            )

    # 4. <link> icons (apple-touch-icon, SVG/PNG icons, favicons)
    for link in soup.find_all("link"):
        rel_val = link.get("rel")
        rels = " ".join(str(r) for r in rel_val).lower() if isinstance(rel_val, list) else str(rel_val or "").lower()
        href = str(link.get("href") or "").strip()
        if not href:
            continue
        full = urljoin(base_url, href)
        if _is_bad_candidate(full, ""):
            continue
        sizes = str(link.get("sizes") or "")
        fn_delta, fn_reasons = _analyze_filename_and_path(full, club_words, club_acronyms)
        if "apple-touch-icon" in rels:
            score = min(0.84, max(0.68, (76 + max(-8, min(8, fn_delta // 2))) / 100.0))
            raw_candidates.append(
                WebsiteLogoCandidate(
                    url=full,
                    kind="apple-touch-icon",
                    score=round(score, 3),
                    reason=", ".join(["apple-touch-icon", *fn_reasons]),
                    extra=sizes,
                )
            )
        elif "icon" in rels:
            is_hires = any(s in sizes for s in ("512", "256", "192", "180", "152", "144", "128", "96"))
            clean_path = full.lower().split("?")[0]
            is_svg = clean_path.endswith(".svg") or "any" in sizes.lower()
            is_png = clean_path.endswith((".png", ".webp"))
            base = 0.76 if (is_hires or is_svg) else (0.66 if is_png else 0.56)
            if fn_delta > 0:
                base = min(0.84, base + 0.04)
            raw_candidates.append(
                WebsiteLogoCandidate(
                    url=full,
                    kind="favicon",
                    score=round(base, 3),
                    reason=f"favicon {sizes}".strip(),
                    extra=sizes,
                )
            )

    # 5. OpenGraph / Twitter / MS Tile meta tags
    meta_specs = (
        ("property", "og:image:secure_url", "og:image"),
        ("property", "og:image", "og:image"),
        ("name", "twitter:image:src", "twitter:image"),
        ("name", "twitter:image", "twitter:image"),
        ("name", "msapplication-TileImage", "ms_tile"),
    )
    for attr_key, attr_val, kind in meta_specs:
        meta = soup.find("meta", attrs={attr_key: attr_val}) or soup.find("meta", attrs={"name": attr_val})
        content = str(meta.get("content") or "").strip() if meta else ""
        if not content:
            continue
        full = urljoin(base_url, content)
        if _is_bad_candidate(full, ""):
            continue
        fn_delta, fn_reasons = _analyze_filename_and_path(full, club_words, club_acronyms)
        clean_path = full.lower().split("?")[0]
        is_logo_like = fn_delta > 0 or "logo" in clean_path or clean_path.endswith((".png", ".svg", ".webp"))
        base = 0.78 if kind == "ms_tile" else (0.78 if is_logo_like else 0.60)
        if fn_delta >= 20:
            base = max(base, 0.84)
        elif fn_delta <= -30:
            base = max(0.45, base - 0.18)
        fallback_reason = f"{kind} ({'logo/png' if is_logo_like else 'generic image'})"
        raw_candidates.append(
            WebsiteLogoCandidate(
                url=full,
                kind=kind,
                score=round(base, 3),
                reason=", ".join([kind, *fn_reasons]) if fn_reasons else fallback_reason,
            )
        )

    raw_candidates.sort(key=lambda c: -c.score)
    seen: set[str] = set()
    deduped: list[WebsiteLogoCandidate] = []
    for cand in raw_candidates:
        if cand.url not in seen:
            seen.add(cand.url)
            deduped.append(cand)
    return deduped[:8]


def _is_hosted_subdomain(host: str) -> bool:
    return any(host.endswith("." + root) or host == root for root in _HOSTED_SUBDOMAIN_ROOTS)


def candidate_fallback_urls(url: str) -> list[str]:
    """Generate ordered URL fallbacks covering www-toggling, https/http, and root domain."""
    urls: list[str] = [url]
    parsed = urlparse(url)
    host = parsed.netloc

    alt_hosts = [host]
    if host.startswith("www."):
        alt_hosts.append(host[4:])
    elif not _is_hosted_subdomain(host) and host.count(".") == 1:
        alt_hosts.append(f"www.{host}")

    schemes = [parsed.scheme, "http" if parsed.scheme == "https" else "https"]
    for scheme in schemes:
        for h in alt_hosts:
            urls.append(parsed._replace(scheme=scheme, netloc=h).geturl())

    # If the club URL has a specific subpath (e.g. /index.php/volley), also fall back to site root
    if parsed.path and parsed.path not in ("", "/"):
        for scheme in schemes:
            for h in alt_hosts:
                urls.append(f"{scheme}://{h}/")

    return list(dict.fromkeys(urls))


def _detect_html_redirect(html_text: str, current_url: str) -> str | None:
    """Detect simple ``<meta http-equiv="refresh">`` or ``<frameset><frame src=...>`` redirects."""
    soup = BeautifulSoup(html_text[:8192], "lxml")
    meta = soup.find("meta", attrs={"http-equiv": re.compile(r"^refresh$", re.IGNORECASE)})
    if meta:
        content = str(meta.get("content") or "")
        m = _META_REFRESH_RE.search(content)
        if m:
            target = m.group(1).strip()
            if target:
                return urljoin(current_url, target)
    frameset = soup.find("frameset")
    if frameset:
        frame = frameset.find("frame")
        if frame and frame.get("src"):
            return urljoin(current_url, str(frame.get("src")).strip())
    return None


def _looks_like_html(resp: httpx.Response) -> bool:
    ctype = resp.headers.get("content-type", "").lower()
    if "text/html" in ctype or "application/xhtml" in ctype:
        return True
    if not ctype or "text/plain" in ctype:
        head = resp.text[:512].lstrip().lower()
        return head.startswith(("<!doctype html", "<html", "<head", "<meta", "<frameset"))
    return False


async def fetch_website_logos(
    raw_url: str | None,
    club_name: str,
    client: httpx.AsyncClient,
    *,
    club_city: str | None = None,
) -> tuple[str | None, list[WebsiteLogoCandidate]]:
    """Fetch a club website (with www/SSL/root/meta-refresh fallbacks) and return logo candidates."""
    normalized = normalize_club_website(raw_url)
    if not normalized:
        return None, []

    for candidate_url in candidate_fallback_urls(normalized):
        try:
            resp = await client.get(candidate_url)
            if resp.status_code in (429, 503):
                await asyncio.sleep(0.8)
                resp = await client.get(candidate_url)
        except httpx.HTTPError:
            continue
        if resp.status_code >= 400 or not _looks_like_html(resp):
            continue

        text = resp.text
        final_url = str(resp.url)
        if "/aes.js" in text and "slowAES" in text:
            return final_url, []

        # Follow 1 hop of meta-refresh / frameset redirect (common on free.fr & legacy domains)
        redir = _detect_html_redirect(text, final_url)
        if redir and redir != final_url:
            try:
                redir_resp = await client.get(redir)
                if redir_resp.status_code < 400 and _looks_like_html(redir_resp):
                    text = redir_resp.text
                    final_url = str(redir_resp.url)
            except httpx.HTTPError:
                pass

        return final_url, extract_website_logo_candidates(text, final_url, club_name, club_city=club_city)

    return None, []
