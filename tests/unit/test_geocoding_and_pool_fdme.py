"""Unit tests for BAN geocoding, 3-char blank FDME pool metadata, and gender/category rules."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import httpx
import pymupdf
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from spyke.application.geocoding import GeocodingService
from spyke.application.imports.ingestion import IngestionDataset, SpykeIngestionService
from spyke.application.imports.pool_fdme import PoolFdmeImporter
from spyke.domain.enums import Category, Echelon, Gender, GeocodingPrecision
from spyke.domain.rules.competition_info import determine_category, determine_gender
from spyke.infrastructure.database.base import Base
from spyke.infrastructure.database.models.models import AddressModel, DatabaseFacetStateModel, PoolModel, VenueModel
from spyke.infrastructure.database.session import init_database, reset_database
from spyke.infrastructure.ffvb.client import FfvbClient
from spyke.infrastructure.ffvb.dto import ClubRecord, CompetitionRecord, EntityRecord, PoolHeaderRecord, PouleRecord
from spyke.infrastructure.ffvb.parsers.fdme import FdmeParser
from spyke.infrastructure.geocoding.ban import BanGeocoder, GeocodingQuery
from spyke.infrastructure.storage.reference_cache import ReferenceCacheStore
from spyke.infrastructure.storage.service import ArchiveService


def _build_synthetic_pool_fdme_pdf(*, comp_name: str, cat_gender: str, pool_code: str) -> bytes:
    """Construct a minimal FPDF-style single-page PDF matching FFVB FDME header coordinates."""
    stream_lines = [
        b"BT /F1 8 Tf 14.2 531.1 Td (Ligue PAYS DE LA LOIRE) Tj ET",
        f"BT /F1 9 Tf 116.2 558.3 Td ({comp_name}) Tj ET".encode("cp1252"),
        f"BT /F1 8 Tf 745.9 558.9 Td (Match: {pool_code} - Jour:) Tj ET".encode("cp1252"),
        b"BT /F1 8 Tf 116.2 551.0 Td (Ville:) Tj ET",
        b"BT /F1 8 Tf 116.2 542.5 Td (Salle:) Tj ET",
        f"BT /F1 8 Tf 416.2 542.5 Td ({cat_gender}) Tj ET".encode("cp1252"),
    ]
    stream_bytes = b"\n".join(stream_lines)
    doc = pymupdf.open()
    page = doc.new_page(width=841.89, height=595.28)
    raw_doc = cast(Any, doc)
    xref = int(raw_doc.get_new_xref())
    raw_doc.update_object(xref, f"<< /Length {len(stream_bytes)} >>")
    raw_doc.update_stream(xref, stream_bytes)
    raw_doc.xref_set_key(cast(Any, page).xref, "Contents", f"{xref} 0 R")
    data = cast(bytes, raw_doc.tobytes())
    doc.close()
    return data


def test_gender_and_category_heuristics_fix_lipl_m13_and_suffix_bugs() -> None:
    # M3F is Poule F of M13 Mixte — trailing 'F' must NOT make it FEMININ!
    assert determine_gender("CHAMPIONNAT REGIONAL M13", "M3F CHAMPIONNAT M13 - POULE BRONZE", "M3F") == Gender.MIXTE
    assert determine_gender("CHAMPIONNAT REGIONAL M13", "M3F", "M3F", raw_gender="MIXTE") == Gender.MIXTE
    assert determine_gender("PRE NATIONALE FEMININE", "PNF", "PNF") == Gender.FEMININ
    assert determine_gender("REGIONALE 1 MASCULINE", "R1M", "R1M") == Gender.MASCULIN

    # Attached suffix codes like M11F / M13M / M18M
    assert determine_category("PHASE REGIONALE CDF M11F", "Tour 01", "11F") == Category.M11
    assert determine_category("INTERDEPARTEMENTAUX MASCULINS", "13M INTERDEP M13M", "13M") == Category.M13
    assert determine_category("FINALES REGIONALES JEUNES M15", "FJP", "FJP", raw_category="M15+M13") == Category.M15
    # Guard against FFVB defaulting TID M12 to SENIOR on FDME
    assert (
        determine_category("TOURNOI INTERDEPARTEMENTAL", "BFL TID M12 FEMININES", "BFL", raw_category="SENIOR")
        == Category.M13
    )


def test_parse_pool_header_bytes_extracts_category_and_gender() -> None:
    pdf_bytes = _build_synthetic_pool_fdme_pdf(
        comp_name="M3F - CHAMPIONNAT M13 - 2ème phase - POULE BRONZE",
        cat_gender="M13 | MIXTE",
        pool_code="M3F",
    )
    parsed = FdmeParser().parse_pool_header_bytes(
        pdf_bytes,
        season_code="2026/2027",
        entity_code="LIPL",
        pool_code="M3F",
    )
    assert parsed is not None
    assert parsed.category == "M13"
    assert parsed.gender == "MIXTE"
    assert parsed.competition_name == "M3F - CHAMPIONNAT M13 - 2ème phase - POULE BRONZE"

    # Unconfigured placeholder '-' returns None
    blank_bytes = _build_synthetic_pool_fdme_pdf(comp_name="-", cat_gender="| MIXTE", pool_code="11M")
    assert FdmeParser().parse_pool_header_bytes(
        blank_bytes,
        season_code="2025/2026",
        entity_code="LIPL",
        pool_code="11M",
    ) is None


def test_ingestion_applies_pool_headers_from_3char_fdme() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    dataset = IngestionDataset(
        entities=[EntityRecord(code_ffvb="LIPL", name="PAYS DE LA LOIRE", entity_type=Echelon.REGIONAL)],
        competitions=[
            CompetitionRecord(
                name="CHAMPIONNAT REGIONAL M13",
                entity_code="LIPL",
                season_start=2026,
                pools=[PouleRecord(name="M3F CHAMPIONNAT M13 - POULE BRONZE", code="M3F")],
            ),
            CompetitionRecord(
                name="PHASE REGIONALE CDF M11F",
                entity_code="LIPL",
                season_start=2026,
                pools=[PouleRecord(name="Tour 01", code="11F", division="11F", tour="01")],
            ),
        ],
        pool_headers={
            ("2026/2027", "LIPL", "M3F"): PoolHeaderRecord(
                season_code="2026/2027",
                entity_code="LIPL",
                pool_code="M3F",
                competition_name="M3F - CHAMPIONNAT M13 - POULE BRONZE",
                category="M13",
                gender="MIXTE",
            ),
            ("2026/2027", "LIPL", "11F"): PoolHeaderRecord(
                season_code="2026/2027",
                entity_code="LIPL",
                pool_code="11F",
                competition_name="11F - PHASE REGIONALE CDF M11F",
                category="M11",
                gender="FEMININE",
            ),
        },
    )
    with Session(engine) as session:
        SpykeIngestionService(session).ingest(dataset, import_type="test")
        m3f = session.scalar(select(PoolModel).where(PoolModel.code == "M3F"))
        f11 = session.scalar(select(PoolModel).where(PoolModel.code == "11F"))
        assert m3f is not None and m3f.gender == Gender.MIXTE and m3f.category == Category.M13
        assert f11 is not None and f11.gender == Gender.FEMININ and f11.category == Category.M11


def test_pool_fdme_importer_builds_deduplicated_tasks(tmp_path: Path) -> None:
    archive = ArchiveService(archive_dir=tmp_path / "archive", db_url=f"sqlite:///{tmp_path / 'archive.db'}")
    client = FfvbClient(archive=archive)
    try:
        importer = PoolFdmeImporter(session=None, client=client)  # type: ignore[arg-type]
        tasks = importer.build_tasks(
            [
                CompetitionRecord(
                    name="M13",
                    entity_code="LIPL",
                    season_start=2026,
                    pools=[PouleRecord(name="M3F", code="M3F"), PouleRecord(name="M3F", code="M3F")],
                )
            ],
            [],
            endpoint="/resu/ffvolley_fdme.php",
        )
        assert len(tasks) == 1
        assert tasks[0].query_params == {"saison": "2026/2027", "codent": "LIPL", "codmatch": "M3F"}
    finally:
        client.close()


def test_ban_geocoder_and_geocoding_service_end_to_end() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/search/csv/"):
            body = request.content.decode("utf-8", errors="replace")
            rows = [
                "id,q,postcode,longitude,latitude,result_score,result_label,result_type,result_postcode,result_city,result_citycode,result_status"
            ]
            for line in body.splitlines()[1:]:
                parts = line.split(",")
                rid = parts[0]
                if "44 RUE ROMAIN ROLLAND" in line:
                    rows.append(
                        f"{rid},q,44100,-1.61077,47.207252,0.97,44 Rue Romain Rolland Nantes,"
                        "housenumber,44100,Nantes,44109,ok"
                    )
                elif "NORT SUR ERDRE" in line:
                    rows.append(
                        f"{rid},q,44390,-1.498,47.439,0.91,Nort-sur-Erdre 44390,"
                        "municipality,44390,Nort-sur-Erdre,44110,ok"
                    )
                elif "LAUGIER SAINT FONS" in line and len(parts) == 2:
                    # Only succeeds when strict postcode filter (wrong CP 69290) is relaxed in Tier 1b
                    rows.append(
                        f"{rid},q,,4.861,45.708,0.89,82 Rue Charles Laugier Saint-Fons,"
                        "housenumber,69190,Saint-Fons,69199,ok"
                    )
                elif "MELUN" in line and len(parts) == 2:
                    # Only succeeds when CEDEX postcode (77007) is relaxed in Tier 2b
                    rows.append(
                        f"{rid},q,,2.660,48.539,0.87,Melun 77000,municipality,77000,Melun,77288,ok"
                    )
                elif "JEAN ROUSSEAU" in line or "ANGERS" in line:
                    rows.append(
                        f"{rid},q,,-0.551,47.478,0.88,Angers 49000,municipality,49000,Angers,49007,ok"
                    )
            return httpx.Response(200, text="\n".join(rows) + "\n")
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(base_url="https://api-adresse.data.gouv.fr", transport=transport)
    ban = BanGeocoder(client=http_client)

    # Reject wrong-department candidate
    assert ban.search_batch([]) == {}
    wrong_dept = GeocodingQuery(key="1", query="44 RUE ROMAIN ROLLAND", postcode="44100", expected_department="69")
    assert ban.search_batch([wrong_dept]) == {}

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        addr1 = AddressModel(
            street="44 RUE ROMAIN ROLLAND",
            postal_code="44100",
            city="NANTES",
            department="44",
        )
        addr2 = AddressModel(
            complement="MAIRIE DE NORT SUR ERDRE",
            postal_code="44390",
            city="NORT SUR ERDRE",
            department="44",
        )
        addr3 = AddressModel(
            street="82 RUE CHARLES LAUGIER",
            postal_code="69290",
            city="SAINT FONS",
            department="69",
        )
        addr4 = AddressModel(
            complement="MAIRIE DE MELUN",
            postal_code="77007",
            city="MELUN",
            cedex="CEDEX",
            department="77",
        )
        session.add_all([addr1, addr2, addr3, addr4])
        session.flush()
        v1 = VenueModel(
            name="GYMNASE ROLLAND",
            normalized_name="GYMNASE ROLLAND",
            address_id=addr1.id,
            city="NANTES",
            normalized_city="NANTES",
            postal_code="44100",
        )
        v2 = VenueModel(
            name="JEAN ROUSSEAU",
            normalized_name="JEAN ROUSSEAU",
            city="ANGERS",
            normalized_city="ANGERS",
        )
        session.add_all([v1, v2])
        session.commit()

        report = GeocodingService(session, ban_geocoder=ban).geocode(target="all")
        assert report.addresses_geocoded == 4
        assert report.venues_synced_from_address == 1
        assert report.venues_geocoded_directly == 1

        session.refresh(addr1)
        session.refresh(addr3)
        session.refresh(addr4)
        session.refresh(v1)
        session.refresh(v2)
        assert addr1.latitude == 47.207252 and addr1.longitude == -1.61077
        assert addr1.insee_code == "44109"
        assert addr1.geocoder_precision == GeocodingPrecision.HOUSENUMBER.value
        assert addr3.latitude == 45.708 and addr3.longitude == 4.861
        assert addr3.insee_code == "69199"
        assert addr4.latitude == 48.539 and addr4.longitude == 2.660
        assert addr4.insee_code == "77288"
        assert v1.latitude == 47.207252 and v1.longitude == -1.61077
        assert v2.latitude == 47.478 and v2.postal_code == "49000"


def test_geocoding_auxiliary_cache_survives_reset_and_retry_failed(tmp_path: Path) -> None:
    """Geocoding results (OK & NOT_FOUND) persist in auxiliary cache across full DB resets and avoid redundant HTTP."""
    db_file = tmp_path / "main.db"
    cache_file = tmp_path / "aux" / "reference_cache.db"
    engine = create_engine(f"sqlite:///{db_file}")
    init_database(engine)
    cache_store = ReferenceCacheStore(cache_file)

    fail_resolved_on_second_run = False
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        if request.url.path.endswith("/search/csv/"):
            calls += 1
            body = request.content.decode("utf-8", errors="replace")
            rows = [
                "id,q,postcode,longitude,latitude,result_score,result_label,result_type,result_postcode,result_city,result_citycode,result_status"
            ]
            for line in body.splitlines()[1:]:
                parts = line.split(",")
                rid = parts[0]
                if "44 RUE ROMAIN ROLLAND" in line:
                    rows.append(
                        f"{rid},q,44100,-1.61077,47.207252,0.97,44 Rue Romain Rolland Nantes,"
                        "housenumber,44100,Nantes,44109,ok"
                    )
                elif fail_resolved_on_second_run and "RUE MYSTERE" in line:
                    rows.append(
                        f"{rid},q,44000,-1.55362,47.21837,0.92,1 Rue Mystère Nantes,"
                        "street,44000,Nantes,44109,ok"
                    )
            return httpx.Response(200, text="\n".join(rows) + "\n")
        return httpx.Response(404)

    http_client = httpx.Client(base_url="https://api-adresse.data.gouv.fr", transport=httpx.MockTransport(handler))
    ban = BanGeocoder(client=http_client)
    try:
        with Session(engine) as session:
            a_ok = AddressModel(street="44 RUE ROMAIN ROLLAND", postal_code="44100", city="NANTES", department="44")
            a_miss = AddressModel(street="99 RUE MYSTERE", postal_code="44000", city="NANTES", department="44")
            session.add_all([a_ok, a_miss])
            session.flush()
            v_ok = VenueModel(
                name="GYMNASE CACHE",
                normalized_name="GYMNASE CACHE",
                city="NANTES",
                normalized_city="NANTES",
                postal_code="44100",
                address_id=a_ok.id,
            )
            session.add(v_ok)
            session.commit()

            rep1 = GeocodingService(session, ban_geocoder=ban, cache_store=cache_store).geocode(target="all")
            session.commit()
            assert rep1.addresses_geocoded == 1
            assert rep1.addresses_failed == 1
            assert rep1.venues_synced_from_address == 1
            st_geo = session.scalar(select(DatabaseFacetStateModel).where(DatabaseFacetStateModel.facet == "geocoding"))
            assert st_geo is not None
            assert st_geo.details["addresses_geocoded"] == 1
            assert cache_store.stats()["geocode_ok"] >= 1
            assert cache_store.stats()["geocode_failed"] >= 1

        # Wipe main DB completely and re-ingest a club with the exact same address
        reset_database(engine)
        calls_before_reset = calls
        fail_resolved_on_second_run = True

        with Session(engine) as session:
            ds = IngestionDataset(
                clubs=[
                    ClubRecord(
                        code_ffvb="0440001",
                        name="NANTES VOLLEY",
                        headquarters_address=["44 RUE ROMAIN ROLLAND", "44100 NANTES"],
                    )
                ]
            )
            SpykeIngestionService(session, cache_store=cache_store, data_dir=tmp_path).ingest(ds, skip_statistics=True)
            a_miss2 = AddressModel(street="99 RUE MYSTERE", postal_code="44000", city="NANTES", department="44")
            session.add(a_miss2)
            session.commit()

            ingested_addr = session.scalar(select(AddressModel).where(AddressModel.street == "44 RUE ROMAIN ROLLAND"))
            assert ingested_addr is not None
            assert ingested_addr.latitude == 47.207252
            assert ingested_addr.longitude == -1.61077

            # Second geocoding without retry_failed skips cached NOT_FOUND -> zero extra HTTP calls!
            rep2 = GeocodingService(session, ban_geocoder=ban, cache_store=cache_store).geocode(target="all")
            assert rep2.addresses_restored_from_cache == 0
            assert rep2.addresses_skipped_cached_fail == 1
            assert calls == calls_before_reset

            # With retry_failed=True, previously failed address is retried and updated
            rep3 = GeocodingService(session, ban_geocoder=ban, cache_store=cache_store).geocode(
                target="all", retry_failed=True
            )
            assert rep3.addresses_geocoded == 1
            assert calls > calls_before_reset
    finally:
        http_client.close()
        engine.dispose()
