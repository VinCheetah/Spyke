"""Unit tests for multi-source club logo matching, extraction, image processing, dedicated studio API, and CLI."""

from __future__ import annotations

import base64
import io
import struct
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool
from typer.testing import CliRunner

from spyke.application.imports.ingestion import IngestionDataset, SpykeIngestionService
from spyke.application.logos import ClubLogoService, ClubMatchInput, VolleyboxClubMatcher
from spyke.cli.app import app as cli_app
from spyke.domain.enums import Echelon
from spyke.infrastructure.database.base import Base
from spyke.infrastructure.database.models.models import ClubModel, DatabaseLayerStateModel, EntityModel
from spyke.infrastructure.database.session import DatabaseSession, init_database, reset_database
from spyke.infrastructure.ffvb.dto import ClubRecord
from spyke.infrastructure.logos.image_utils import (
    inspect_image_bytes,
    process_logo_image,
    save_club_logo_file,
)
from spyke.infrastructure.logos.volleybox import VolleyboxClubDetail, VolleyboxClubEntry
from spyke.infrastructure.logos.website_extractor import (
    WebsiteLogoCandidate,
    candidate_fallback_urls,
    extract_website_logo_candidates,
    normalize_club_website,
    normalize_website_domain,
)
from spyke.infrastructure.storage.reference_cache import ReferenceCacheStore
from spyke.web.app import create_app
from spyke.web.logos_app import create_logos_app


def _make_png(width: int = 128, height: int = 128) -> bytes:
    """Build a minimal valid PNG header with IHDR chunk for synthetic metadata tests."""
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    ihdr_len = struct.pack(">I", len(ihdr_data))
    ihdr_crc = struct.pack(">I", 0)
    return b"\x89PNG\r\n\x1a\n" + ihdr_len + b"IHDR" + ihdr_data + ihdr_crc + b"\x00\x00\x00\x00IEND\xaeB`\x82"


def _make_real_png(
    width: int = 160,
    height: int = 160,
    *,
    bg: tuple[int, int, int, int] = (255, 255, 255, 255),
) -> bytes:
    """Build a real decodable PNG crest with an enclosed white circle inside a blue ring."""
    im = Image.new("RGBA", (width, height), bg)
    draw = ImageDraw.Draw(im)
    pad = max(12, min(width, height) // 8)
    draw.ellipse((pad, pad, width - pad, height - pad), fill=(20, 60, 180, 255))
    inner = pad + max(12, min(width, height) // 5)
    if inner * 2 < min(width, height):
        draw.ellipse((inner, inner, width - inner, height - inner), fill=(255, 255, 255, 255))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _make_sqlite_engine() -> Engine:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn: Any, _rec: Any) -> None:
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    Base.metadata.create_all(engine)
    return engine


def test_inspect_image_bytes_formats_and_guards() -> None:
    png = _make_png(120, 120)
    meta = inspect_image_bytes(png, "image/png")
    assert meta is not None
    assert meta.mime == "image/png"
    assert meta.ext == "png"
    assert (meta.width, meta.height) == (120, 120)

    # Reject tiny 1x1 tracking pixel
    assert inspect_image_bytes(_make_png(1, 1), "image/png") is None
    # Reject HTML disguised as image
    assert inspect_image_bytes(b"<!DOCTYPE html><html><body>404</body></html>", "image/png") is None
    # Accept SVG with actual graphics
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><circle cx="50" cy="50" r="40"/></svg>'
    svg_meta = inspect_image_bytes(svg, "image/svg+xml")
    assert svg_meta is not None
    assert svg_meta.ext == "svg"
    assert (svg_meta.width, svg_meta.height) == (100, 100)

    # Accept AVIF (e.g. Wix static.wixstatic.com) and process to transparent PNG
    avif_buf = io.BytesIO()
    Image.open(io.BytesIO(_make_real_png(180, 180))).save(avif_buf, format="AVIF")
    avif_raw = avif_buf.getvalue()
    avif_meta = inspect_image_bytes(avif_raw, "image/avif")
    assert avif_meta is not None
    assert avif_meta.mime == "image/avif"
    assert avif_meta.ext == "avif"
    assert (avif_meta.width, avif_meta.height) == (180, 180)
    proc_avif, proc_avif_meta = process_logo_image(avif_raw, avif_meta)
    assert proc_avif_meta.ext == "png"
    assert proc_avif_meta.has_alpha is True
    assert len(proc_avif) > 0


def test_process_logo_image_resize_trim_and_bg_removal() -> None:
    # 1. Oversized 1600x800 PNG on solid white box -> background removed, trimmed, aspect preserved <= 512px
    big_raw = _make_real_png(1600, 800, bg=(255, 255, 255, 255))
    big_meta = inspect_image_bytes(big_raw, "image/png")
    assert big_meta is not None
    proc_bytes, proc_meta = process_logo_image(big_raw, big_meta, remove_bg=True, max_dim=512)
    assert proc_meta.has_alpha is True
    assert proc_meta.width is not None and proc_meta.height is not None
    assert max(proc_meta.width, proc_meta.height) <= 512
    # Check outer corners are transparent while enclosed center white circle stays opaque!
    with Image.open(io.BytesIO(proc_bytes)) as out_im:
        w, h = out_im.size
        assert out_im.getpixel((0, 0))[3] == 0  # type: ignore[index]
        assert out_im.getpixel((w // 2, h // 2))[3] == 255  # type: ignore[index]

    # 2. Removing bg disabled keeps opaque white corners
    raw_no_bg, meta_no_bg = process_logo_image(big_raw, big_meta, remove_bg=False, max_dim=512)
    assert meta_no_bg.has_alpha is False
    assert meta_no_bg.width == 512 and meta_no_bg.height == 256
    with Image.open(io.BytesIO(raw_no_bg)) as out_im:
        assert out_im.size == (512, 256)

    # 3. Full-bleed gradient/varied border image is NOT erased
    grad = Image.new("RGB", (200, 200))
    for y in range(200):
        for x in range(200):
            grad.putpixel((x, y), ((x * 255) // 200, (y * 255) // 200, 120))
    grad_buf = io.BytesIO()
    grad.save(grad_buf, format="PNG")
    grad_raw = grad_buf.getvalue()
    grad_meta = inspect_image_bytes(grad_raw, "image/png")
    assert grad_meta is not None
    _, grad_proc_meta = process_logo_image(grad_raw, grad_meta, remove_bg=True)
    assert grad_proc_meta.has_alpha is False


def test_website_extractor_platforms_filename_and_fallbacks() -> None:
    assert normalize_club_website("https://FACEBOOK: monclub") is None
    assert normalize_club_website("https://www.facebook.com/club") is None
    assert normalize_club_website("ctvb.fr") == "https://ctvb.fr"
    assert normalize_website_domain("https://www.Sens-Volley.com/accueil") == "sens-volley.com"

    fallbacks = candidate_fallback_urls("https://ctvb.fr/section/volley")
    assert "https://www.ctvb.fr/section/volley" in fallbacks
    assert "http://ctvb.fr/section/volley" in fallbacks
    assert "https://ctvb.fr/" in fallbacks

    clubeo_html = """
    <html>
      <head>
        <link rel="apple-touch-icon" href="https://s2.static-clubeo.com/clubeo-apple-icon-57x57__ss8us4.png" />
      </head>
      <body>
        <img src="https://s1.static-clubeo.com/100/uploads/meximieux/logo__abc.png" alt="Logo du club" />
        <img src="https://s2.static-clubeo.com/250/uploads/meximieux/logo__abc.png" alt="logo du club MEXIMIEUX" />
      </body>
    </html>
    """
    cands = extract_website_logo_candidates(clubeo_html, "https://meximieux.clubeo.com/", "VOLLEY CLUB MEXIMIEUX")
    assert len(cands) == 2
    assert cands[0].kind == "clubeo_logo"
    assert "/250/" in cands[0].url
    assert cands[0].score >= 0.90
    assert all("clubeo-apple-icon" not in c.url for c in cands)

    sr_html = """
    <html><body>
      <header class="navbar-brand">
        <img src="/media/uploaded/sites/20314/association/6a4d31_LogoPLAVB.png" alt="Logo" />
      </header>
      <img src="/images/common/badge-playstore-fr.svg" alt="Play Store" class="logo" />
    </body></html>
    """
    sr_cands = extract_website_logo_candidates(sr_html, "https://plavb.sportsregions.fr/", "PLAVB")
    assert len(sr_cands) == 1
    assert sr_cands[0].kind == "sportsregions_logo"
    assert "badge-playstore" not in sr_cands[0].url

    # Filename-based detection + srcset + JSON-LD + negative photo/sponsor filtering
    modern_html = """
    <html>
      <head>
        <script type="application/ld+json">
          {"@context":"https://schema.org","@type":"SportsOrganization","name":"VBC Sens","logo":"https://sens-volley.fr/assets/blason-vbc-sens.svg"}
        </script>
      </head>
      <body>
        <header>
          <a class="navbar-brand">
            <img src="data:image/svg+xml;base64,PHN2Zz48L3N2Zz4="
                 data-srcset="/uploads/logo-sens-120.png 120w, /uploads/logo-sens-500.png 500w"
                 alt="Sens" />
          </a>
        </header>
        <img src="/uploads/DSC_1234.jpg" class="logo" alt="Photo equipe" />
        <img src="/uploads/logo-mairie-sens.png" class="logo" alt="Partenaire" />
      </body>
    </html>
    """
    modern_cands = extract_website_logo_candidates(
        modern_html, "https://sens-volley.fr/", "VOLLEY BALL CLUB SENS", club_city="SENS"
    )
    urls = [c.url for c in modern_cands]
    assert "https://sens-volley.fr/uploads/logo-sens-500.png" in urls
    assert "https://sens-volley.fr/assets/blason-vbc-sens.svg" in urls
    assert all("DSC_1234" not in u for u in urls)
    assert all("logo-mairie" not in u for u in urls)


def test_volleybox_matcher_precision_and_ambiguity() -> None:
    entries = [
        VolleyboxClubEntry(
            "M", "1331", "AS Cannes", "Cannes", "https://volleybox.net/as-cannes-t1331", "https://vb/cannes.png"
        ),
        VolleyboxClubEntry(
            "M",
            "1332",
            "AS Cannes U21",
            "Cannes 06",
            "https://volleybox.net/as-cannes-u21-t1332",
            "https://vb/cannes_u21.png",
        ),
        VolleyboxClubEntry(
            "M",
            "1672",
            "Nantes Rezé Métropole Volley",
            "Rezé",
            "https://volleybox.net/nantes-reze-t1672",
            "https://vb/nrmv.png",
        ),
        VolleyboxClubEntry(
            "M",
            "2001",
            "AC Boulogne-Billancourt",
            "Boulogne-Billancourt 92",
            "https://volleybox.net/acbb-t2001",
            "https://vb/acbb.png",
        ),
        VolleyboxClubEntry(
            "M",
            "2002",
            "AS Ambarès",
            "Ambarès-et-Lagrave",
            "https://volleybox.net/as-ambares-t2002",
            "https://vb/ambares.png",
        ),
        VolleyboxClubEntry(
            "M",
            "1858",
            "Stade Poitevin Volley Beach",
            "Poitiers",
            "https://volleybox.net/alterna-stade-poitevin-t1858",
            "https://vb/poitiers.png",
        ),
        VolleyboxClubEntry(
            "M",
            "3001",
            "AS Sartrouville Volley 2 U15",
            "Sartrouville",
            "https://volleybox.net/sartrouville-t3001",
            "https://vb/sartrouville.png",
        ),
        VolleyboxClubEntry(
            "M",
            "4001",
            "Club Fantôme",
            "Lyon",
            "https://volleybox.net/fantome-t4001",
            "https://volleybox.net/media/upload/teams/default_team_M_image.png",
        ),
    ]
    details = {
        "https://volleybox.net/alterna-stade-poitevin-t1858": VolleyboxClubDetail(
            url="https://volleybox.net/alterna-stade-poitevin-t1858",
            website="https://www.alternaspvb.fr/",
            alternative_names=("Alterna Stade Poitevin",),
        )
    }
    matcher = VolleyboxClubMatcher(entries, details_by_url=details)

    st, cands = matcher.match_club(ClubMatchInput(1, "0060001", "AS CANNES VOLLEY-BALL", "CANNES", "06", None))
    assert st == "AUTO"
    assert cands[0].entry.vb_id == "1331"

    st_acbb, cands_acbb = matcher.match_club(ClubMatchInput(2, "0920001", "ACBB", "BOULOGNE BILLANCOURT", "92", None))
    assert st_acbb == "AUTO"
    assert cands_acbb[0].entry.vb_id == "2001"

    st_amb, cands_amb = matcher.match_club(
        ClubMatchInput(3, "0330001", "ASS SPORT AMBARESIENNE", "AMBARES", "33", None)
    )
    assert st_amb == "AUTO"
    assert cands_amb[0].entry.vb_id == "2002"

    st_beach, _ = matcher.match_club(ClubMatchInput(4, "0440001", "BEACH VOLLEY NANTES REZE", "REZE", "44", None))
    assert st_beach == "MISSING"

    st_sart, _ = matcher.match_club(
        ClubMatchInput(
            5, "0310035", "L'ESPRIT VOLLEY POUR TOUS", "VILLEMUR SUR TARN", "31", None, ("AS. SP DE SARTROUVILLE 1",)
        )
    )
    assert st_sart == "MISSING"

    st_poit, cands_poit = matcher.match_club(
        ClubMatchInput(
            6, "0860001", "ALTERNA STADE POITEVIN VOLLEY BALL", "POITIERS", "86", "https://www.alternaspvb.fr/"
        )
    )
    assert st_poit == "AUTO"
    assert cands_poit[0].confidence == 1.0
    assert cands_poit[0].matched_via_website is True


def test_dedicated_logos_studio_api_separation_levels_and_cli(tmp_path: Path) -> None:
    engine = _make_sqlite_engine()
    try:
        png_bytes = _make_real_png(180, 180)
        with DatabaseSession(engine) as session:
            ligue_paca = EntityModel(code_ffvb="LICA", name="PROVENCE-ALPES-COTE D'AZUR", echelon=Echelon.REGIONAL)
            ligue_idf = EntityModel(code_ffvb="LIIDF", name="ILE-DE-FRANCE", echelon=Echelon.REGIONAL)
            session.add_all([ligue_paca, ligue_idf])
            session.flush()

            c1 = ClubModel(
                code_ffvb="0061234",
                name="AS CANNES",
                city="CANNES",
                department="06",
                league_id=ligue_paca.id,
                colors=["BLEU", "BLANC"],
                logo_status="REVIEW",
                logo_source="volleybox",
                logo_confidence=0.79,
                logo_match_reason="n=0.80 c=0.80 city=1.00",
                logo_url="https://example.org/cannes.png",
                logo_external_name="AS Cannes",
                logo_width=180,
                logo_height=180,
                logo_mime="image/png",
                logo_candidates=[
                    {
                        "source": "volleybox",
                        "url": "https://example.org/cannes.png",
                        "external_id": "1331",
                        "external_name": "AS Cannes",
                        "external_city": "Cannes",
                        "confidence": 0.79,
                        "reason": "n=0.80 c=0.80 city=1.00",
                        "kind": "volleybox",
                    },
                    {
                        "source": "website",
                        "url": "https://example.org/alt.png",
                        "external_id": None,
                        "external_name": None,
                        "external_city": None,
                        "confidence": 0.75,
                        "reason": "clubeo_logo",
                        "kind": "clubeo_logo",
                    },
                ],
            )
            c1.logo_path = save_club_logo_file(
                c1.code_ffvb,
                png_bytes,
                inspect_image_bytes(png_bytes, "image/png"),  # type: ignore[arg-type]
                data_dir=tmp_path,
            )
            c2 = ClubModel(
                code_ffvb="0751234",
                name="PARIS VOLLEY",
                city="PARIS",
                department="75",
                league_id=ligue_idf.id,
                logo_status="AUTO",
                logo_source="volleybox",
                logo_confidence=0.96,
                logo_url="https://example.org/paris.png",
                logo_width=160,
                logo_height=160,
                logo_mime="image/png",
            )
            c2.logo_path = save_club_logo_file(
                c2.code_ffvb,
                png_bytes,
                inspect_image_bytes(png_bytes, "image/png"),  # type: ignore[arg-type]
                data_dir=tmp_path,
            )
            session.add_all([c1, c2])
            session.commit()
            club1_id, club2_id = c1.id, c2.id

        # 1. Main app MUST NOT expose logo verification routes or links
        main_app = create_app(engine=engine, data_dir=tmp_path)
        main_client: Any = TestClient(main_app)
        assert main_client.get("/api/logos/review").status_code == 404
        home_html = main_client.get("/").text
        assert 'href="/logos"' not in home_html

        # Public club detail hides REVIEW logo until verified/improvable
        detail_before = main_client.get(f"/api/clubs/{club1_id}").json()
        assert detail_before["club"]["logo_url"] is None
        assert detail_before["club"]["logo_status"] == "REVIEW"

        # 2. Dedicated Logos Studio app serves standalone UI + verification APIs
        studio_app = create_logos_app(engine=engine, data_dir=tmp_path)
        studio_client: Any = TestClient(studio_app)
        assert studio_client.get("/").status_code == 200
        assert "Spyke Logos Studio" in studio_client.get("/").text

        # Filter & sort by league / department
        rev_all = studio_client.get("/api/logos/review", params={"status": "ALL", "sort_by": "league"}).json()
        assert rev_all["summary"]["total_clubs"] == 2
        assert len(rev_all["facets"]["leagues"]) == 2
        assert len(rev_all["facets"]["departments"]) == 2
        assert rev_all["items"][0]["id"] == club2_id  # ILE-DE-FRANCE before PROVENCE-ALPES-COTE D'AZUR

        rev_paca = studio_client.get(
            "/api/logos/review",
            params={"status": "ALL", "league_id": str(ligue_paca.id)},
        ).json()
        assert len(rev_paca["items"]) == 1
        assert rev_paca["items"][0]["id"] == club1_id

        # Promote REVIEW -> IMPROVABLE (accepted, improvable) exposes logo publicly!
        imp_resp = studio_client.post(
            f"/api/logos/{club1_id}/verify",
            json={"status": "IMPROVABLE", "note": "Basse résolution"},
        )
        assert imp_resp.status_code == 200
        assert imp_resp.json()["logo_status"] == "IMPROVABLE"
        assert imp_resp.json()["logo_match_reason"] == "Basse résolution"

        detail_improvable = main_client.get(f"/api/clubs/{club1_id}").json()
        assert detail_improvable["club"]["logo_url"].startswith(f"/api/clubs/{club1_id}/logo")

        # Verify pre-validated AUTO club (club2) as VERIFIED
        ver2_resp = studio_client.post(f"/api/logos/{club2_id}/verify")
        assert ver2_resp.status_code == 200
        assert ver2_resp.json()["logo_status"] == "VERIFIED"

        # Upload image directly (base64) + safe background removal
        b64_png = base64.b64encode(_make_real_png(220, 220)).decode("ascii")
        up_resp = studio_client.post(
            f"/api/logos/{club1_id}/upload",
            json={"filename": "crest.png", "data_base64": f"data:image/png;base64,{b64_png}", "status": "VERIFIED"},
        )
        assert up_resp.status_code == 200
        assert up_resp.json()["logo_status"] == "VERIFIED"
        assert up_resp.json()["has_alpha"] is True

        # Select candidate #2 downloads, processes, & sets IMPROVABLE
        alt_png = _make_real_png(240, 240)
        alt_meta = inspect_image_bytes(alt_png, "image/png")
        with patch("spyke.application.logos.service.download_image_sync", return_value=(alt_png, alt_meta)):
            sel_resp = studio_client.post(
                f"/api/logos/{club1_id}/select",
                json={"candidate_index": 1, "status": "IMPROVABLE"},
            )
        assert sel_resp.status_code == 200
        assert sel_resp.json()["logo_source"] == "website"
        assert sel_resp.json()["logo_status"] == "IMPROVABLE"

        # Sync must preserve IMPROVABLE and VERIFIED unless force_verified=True
        with DatabaseSession(engine) as session:
            svc = ClubLogoService(session, data_dir=tmp_path, archive_dir=tmp_path)
            with patch.object(svc.vb_client, "load_french_clubs", return_value=[]):
                report = svc.sync(source="volleybox", dry_run=True)
            assert report.skipped_locked == 2

        # Reject clears active logo and sets REJECTED
        rej_resp = studio_client.post(f"/api/logos/{club1_id}/reject")
        assert rej_resp.status_code == 200
        assert rej_resp.json()["logo_status"] == "REJECTED"
        assert rej_resp.json()["active_logo_url"] is None
        assert main_client.get(f"/api/clubs/{club1_id}/logo").status_code == 404

        # CLI status & optimize check
        runner = CliRunner()
        with (
            patch("spyke.cli.commands.logos_cmd.get_engine", return_value=engine),
            patch("spyke.infrastructure.logos.image_utils.settings.data_dir", tmp_path),
            patch("spyke.application.logos.service.settings.data_dir", tmp_path),
        ):
            res = runner.invoke(cli_app, ["logos", "status", "--json"])
            assert res.exit_code == 0
            assert '"REJECTED": 1' in res.output
            assert '"VERIFIED": 1' in res.output

            opt_res = runner.invoke(cli_app, ["logos", "optimize", "--json"])
            assert opt_res.exit_code == 0
            assert '"processed": 1' in opt_res.output
    finally:
        engine.dispose()


def test_club_auxiliary_cache_survives_reset_and_website_probe_cache(tmp_path: Path) -> None:
    """Verified/Improvable club logos survive DB reset + re-ingestion, and website probes hit cache."""
    db_file = tmp_path / "clubs_main.db"
    cache_file = tmp_path / "aux" / "reference_cache.db"
    engine = create_engine(f"sqlite:///{db_file}")
    init_database(engine)
    cache_store = ReferenceCacheStore(cache_file)
    png_bytes = _make_real_png(160, 160)

    try:
        with DatabaseSession(engine) as session:
            c1 = ClubModel(
                code_ffvb="0069999",
                name="AS CACHE VOLLEY",
                city="CANNES",
                department="06",
                website="https://cache-volley.fr",
                logo_status="AUTO",
                logo_source="volleybox",
                logo_confidence=0.95,
                logo_url="https://example.org/cache.png",
                logo_width=160,
                logo_height=160,
                logo_mime="image/png",
            )
            c1.logo_path = save_club_logo_file(
                c1.code_ffvb,
                png_bytes,
                inspect_image_bytes(png_bytes, "image/png"),  # type: ignore[arg-type]
                data_dir=tmp_path,
            )
            session.add(c1)
            session.commit()

            svc = ClubLogoService(session, data_dir=tmp_path, archive_dir=tmp_path, cache_store=cache_store)
            svc.verify_club(c1.id, status="IMPROVABLE", note="Qualité moyenne")
            assert cache_store.stats()["clubs_total"] == 1

        # Completely reset database and re-ingest the same club
        reset_database(engine)

        with DatabaseSession(engine) as session:
            SpykeIngestionService(session, cache_store=cache_store, data_dir=tmp_path).ingest(
                IngestionDataset(clubs=[ClubRecord(code_ffvb="0069999", name="AS CACHE VOLLEY")]),
                skip_statistics=True,
            )
            c2 = ClubModel(
                code_ffvb="0759999",
                name="PARIS WEB VOLLEY",
                city="PARIS",
                department="75",
                website="https://paris-web-volley.fr",
            )
            session.add(c2)
            session.commit()

            restored = session.query(ClubModel).filter(ClubModel.code_ffvb == "0069999").one()
            assert restored.logo_status == "IMPROVABLE"
            assert restored.logo_path is not None

            probe_calls = 0

            async def _fake_probe(
                website: str | None, club_name: str, client: Any, *, club_city: str | None = None
            ) -> tuple[str | None, list[WebsiteLogoCandidate]]:
                nonlocal probe_calls
                probe_calls += 1
                return (
                    "https://paris-web-volley.fr/",
                    [
                        WebsiteLogoCandidate(
                            url="https://paris-web-volley.fr/logo.png",
                            score=0.93,
                            kind="og:image",
                            reason="fake",
                        )
                    ],
                )

            async def _fake_download(client: Any, url: str) -> tuple[bytes, Any] | None:
                return (png_bytes, inspect_image_bytes(png_bytes, "image/png"))

            svc2 = ClubLogoService(session, data_dir=tmp_path, archive_dir=tmp_path, cache_store=cache_store)
            with (
                patch.object(svc2.vb_client, "load_french_clubs", return_value=[]),
                patch("spyke.application.logos.service.fetch_website_logos", side_effect=_fake_probe),
                patch("spyke.application.logos.service.async_download_image", side_effect=_fake_download),
            ):
                rep1 = svc2.sync(source="website")
                assert rep1.skipped_locked == 1
                assert probe_calls == 1
                assert cache_store.stats()["website_probes"] == 1

                # Re-sync after forcing website missing status must hit website_probe_cache (zero HTTP probes)
                c2_ref = session.query(ClubModel).filter(ClubModel.code_ffvb == "0759999").one()
                c2_ref.logo_status = "MISSING"
                c2_ref.logo_candidates = []
                session.commit()

                rep2 = svc2.sync(source="website")
                assert probe_calls == 1
                assert rep2.website_cache_hits == 1
                st_logo = session.query(DatabaseLayerStateModel).filter(DatabaseLayerStateModel.layer == "logos").one()
                assert st_logo.status == "READY"
    finally:
        engine.dispose()
