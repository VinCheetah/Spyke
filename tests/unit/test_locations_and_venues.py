"""Unit tests for normalized French address categorization, venue deduplication, and hierarchical resolution."""

from __future__ import annotations

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from spyke.application.cleaning import (
    is_placeholder_venue_name,
    normalize_city_key,
    normalize_venue_key,
    parse_french_address,
    venue_core_key,
)
from spyke.application.cleaning.verification import audit_database_quality
from spyke.application.imports.ingestion import IngestionDataset, SpykeIngestionService
from spyke.application.resolution.venues import VenueCatalog, VenueResolver
from spyke.domain.entities.organisation import Season
from spyke.domain.enums import AddressCategory, Echelon
from spyke.infrastructure.database.base import Base
from spyke.infrastructure.database.models.models import MatchModel, TeamSeasonModel, VenueModel
from spyke.infrastructure.ffvb.dto import (
    ClubRecord,
    CompetitionRecord,
    EntityRecord,
    FdmeRecord,
    MatchRecord,
    PouleRecord,
    TeamRecord,
    VenueRecord,
)


def test_parse_french_address_handles_ffvb_anomalies_and_categorization() -> None:
    # 1. Building-only address (Mairie) -> NOT classified as street
    mairie = parse_french_address(["MAIRIE DE NORT SUR ERDRE", "44390 NORT SUR ERDRE"])
    assert mairie is not None
    assert mairie.category == AddressCategory.BUILDING_CITY
    assert mairie.street is None
    assert mairie.complement == "MAIRIE DE NORT SUR ERDRE"
    assert mairie.postal_code == "44390"
    assert mairie.city == "NORT SUR ERDRE"

    # 2. CEDEX + recipient + street
    cedex = parse_french_address(["HOPITAL ST JACQUES", "SECTION VOLLEY", "85 RUE ST JACQUES", "44093 NANTES CEDEX 1"])
    assert cedex is not None
    assert cedex.category == AddressCategory.COMPLETE
    assert cedex.street == "85 RUE ST JACQUES"
    assert cedex.city == "NANTES"
    assert cedex.cedex == "CEDEX 1"
    assert cedex.is_cedex is True
    assert cedex.geocoding_query == "85 RUE ST JACQUES NANTES"

    # 3. ESPLANADE street priority + inline BP extraction
    esplanade = parse_french_address(
        [
            "COMITE DE L'HERAULT DE VOLLEY BALL",
            "MAISON DES SPORTS MANDELA - ZAC PIERRESVIVES",
            "ESPLANADE DE L'EGALITE - BP 7250",
            "34086 MONTPELLIER CEDEX 4",
        ]
    )
    assert esplanade is not None
    assert esplanade.category == AddressCategory.COMPLETE
    assert esplanade.street == "ESPLANADE DE L'EGALITE"
    assert esplanade.po_box == "BP 7250"
    assert esplanade.city == "MONTPELLIER"
    assert esplanade.department == "34"

    # 4. 4-digit postal code with leading-zero department hint
    ain = parse_french_address(["COURS DE LA PORTELLE"], city_line="1120 MONTLUEL", department_hint="01")
    assert ain is not None
    assert ain.postal_code == "01120"
    assert ain.city == "MONTLUEL"
    assert ain.department == "01"

    # 5. Broken 4-digit postal code not starting with 0 -> clean city, keep dept hint, do not invent CP
    st_mars = parse_french_address(
        ["MAIRIE DE ST MARS DU DESERT", "1 PLACE ANDRE MALRAUX", "4850 SAINT-MARS-DU-DESERT"],
        department_hint="44",
    )
    assert st_mars is not None
    assert st_mars.postal_code is None
    assert st_mars.city == "SAINT-MARS-DU-DESERT"
    assert st_mars.department == "44"

    # 6. Reversed city/CP, duplicated CP, PO box only, duplicated street lines
    reversed_cp = parse_french_address(["14 AVENUE DE LA MER", "VIAS 34450"])
    assert reversed_cp is not None
    assert reversed_cp.postal_code == "34450"
    assert reversed_cp.city == "VIAS"

    dup_cp = parse_french_address(["PLACE JANE BEUSNEL", "35760 35760 - MONTGERMONT"])
    assert dup_cp is not None
    assert dup_cp.postal_code == "35760"
    assert dup_cp.city == "MONTGERMONT"

    po_only = parse_french_address(["BP 60408", "35004 RENNES CEDEX"])
    assert po_only is not None
    assert po_only.category == AddressCategory.PO_BOX_CITY
    assert po_only.po_box == "BP 60408"
    assert po_only.street is None

    spaced_po = parse_french_address(["FAUTAUA", "BP 53 068", "98713 PIRAE"])
    assert spaced_po is not None
    assert spaced_po.po_box == "BP 53 068"
    assert spaced_po.postal_code == "98713"
    assert spaced_po.city == "PIRAE"

    spaced_po_only = parse_french_address(["BP 53 068", "98713 PIRAE"])
    assert spaced_po_only is not None
    assert spaced_po_only.category == AddressCategory.PO_BOX_CITY
    assert spaced_po_only.po_box == "BP 53 068"
    assert spaced_po_only.street is None

    # Mailing "C/O" must NOT be mistaken for a "CO" PO box
    care_of = parse_french_address(["C/ O BERTI GILLES", "10 RUE DES FLEURS", "69001 LYON"])
    assert care_of is not None
    assert care_of.po_box is None
    assert care_of.street == "10 RUE DES FLEURS"

    dup_lines = parse_french_address(
        ["6 AVENUE DOCTEUR DESFRANÇOIS", "6 AVENUE DOCTEUR DESFRANÇOIS"],
        city_line="73000 CHAMBERY",
    )
    assert dup_lines is not None
    assert dup_lines.raw_address == "6 AVENUE DOCTEUR DESFRANÇOIS, 73000 CHAMBERY"


def test_venue_and_city_normalization_and_placeholders() -> None:
    assert is_placeholder_venue_name("GYMNASE A DETERMINER") is True
    assert is_placeholder_venue_name("PAS DE SALLE DE REPLI") is True
    assert is_placeholder_venue_name("AUCUN") is True
    assert is_placeholder_venue_name("GYMNASE NOÉMIE HAMARD") is False

    assert normalize_city_key("69190 ST FONS") == "SAINT FONS"
    assert normalize_city_key("SAINT-FONS") == "SAINT FONS"
    assert normalize_city_key("44093 NANTES CEDEX 1") == "NANTES"
    assert normalize_city_key("85200 FONTENAY-LE-COMTE (85200)") == "FONTENAY LE COMTE"

    assert normalize_venue_key("ST EXUPÉRY") == "SAINT EXUPERY"
    assert venue_core_key("GYMNASE D'HEINLEX") == "HEINLEX"
    assert venue_core_key("COMPLEXE SPORTIF HEINLEX") == "HEINLEX"
    assert venue_core_key("ALICE MILLIAT (EX BON LAIT)") == "ALICE MILLIAT"
    # Generic names must NOT be stripped down to empty/ambiguous tokens
    assert venue_core_key("SALLE DES SPORTS") == "SALLE DES SPORTS"


def test_venue_catalog_deduplicates_variants_across_sources() -> None:
    catalog = VenueCatalog()
    k1 = catalog.add_observation(
        "ST EXUPÉRY",
        raw_lines=["534 AVENUE SAINT EXUPERY"],
        raw_city="69400 VILLEFRANCHE/SAÔNE",
    )
    k2 = catalog.add_observation("SAINT EXUPERY", raw_city="VILLEFRANCHE-SUR-SAONE")
    assert k1 is not None and k1 == k2
    assert len(catalog.drafts) == 1

    k3 = catalog.add_observation("C. SPORTIF JEAN BONNETAIN", raw_city="42190 SAINT NIZIER SOUS CHARLIEU")
    k4 = catalog.add_observation("COMPLEXE SPORTIF JEAN BONNETAI", raw_city="SAINT NIZIER SOUS CHARLIEU")
    assert k3 is not None and k3 == k4

    k5 = catalog.add_observation("BHS", raw_lines=["RUE DU STADE"], raw_city="85600 BOUFFERE")
    k6 = catalog.add_observation("BHS", raw_lines=["RUE DU STADE"], raw_city="85600 MONTAIGU")
    assert k5 is not None and k5 == k6


def test_venue_resolver_uses_home_away_and_pool_context() -> None:
    resolver = VenueResolver(
        [
            (1, "PALAIS DES SPORTS", "BOURGOIN JALLIEU"),
            (2, "PALAIS DES SPORTS", "SAINT-FONS"),
            (3, "SALLE DES SPORTS", "MONTANAY"),
            (4, "SALLE DES SPORTS", "FAMARS"),
            (5, "GYMNASE D'HEINLEX", "SAINT NAZAIRE"),
        ]
    )
    # Home team 10 (club 100) plays at Bourgoin (1); pool 99 also has club 300 at Montanay (3)
    resolver.register_team_venue(venue_id=1, team_season_id=10, club_id=100, pool_id=99)
    resolver.register_team_venue(venue_id=2, team_season_id=20, club_id=200, pool_id=98)
    resolver.register_team_venue(venue_id=3, team_season_id=30, club_id=300, pool_id=99)
    resolver.register_team_venue(venue_id=5, team_season_id=40, club_id=400, pool_id=97)

    # Team resolution with postal code in city_name ('38300 BOURGOIN JALLIEU')
    assert resolver.resolve_with_city("PALAIS DES SPORTS", "38300 BOURGOIN JALLIEU") == 1

    # Home disambiguates
    assert resolver.resolve_for_match("PALAIS DES SPORTS", None, home_team_id=10, away_team_id=20, pool_id=99) == 1
    # Away disambiguates when home has no match
    assert resolver.resolve_for_match("PALAIS DES SPORTS", None, home_team_id=30, away_team_id=20, pool_id=98) == 2
    # Pool participant disambiguates plateau host venue (neither home 10 nor away 20 owns Montanay 3)
    assert resolver.resolve_for_match("SALLE DES SPORTS", None, home_team_id=10, away_team_id=20, pool_id=99) == 3
    # Core-name disambiguation scoped to home team ('COMPLEXE SPORTIF HEINLEX' -> 'GYMNASE D'HEINLEX')
    assert resolver.resolve_for_match("COMPLEXE SPORTIF HEINLEX", None, home_team_id=40, pool_id=97) == 5


def test_ingestion_eliminates_cityless_duplicate_venues_and_resolves_plateau() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    s26 = Season(2026)
    dataset = IngestionDataset(
        entities=[
            EntityRecord(code_ffvb="LIRA", name="AUVERGNE-RHÔNE-ALPES", entity_type=Echelon.REGIONAL, num_ffvb="33")
        ],
        clubs=[
            ClubRecord(code_ffvb="0690044", name="VOLLEY VAL DE SAONE", league_code="33"),
            ClubRecord(code_ffvb="0699603", name="ASUL LYON VB", league_code="33"),
            ClubRecord(code_ffvb="0384638", name="CS BOURGOIN", league_code="33"),
        ],
        competitions=[
            CompetitionRecord(
                name="M13",
                entity_code="LIRA",
                season_start=2026,
                pools=[PouleRecord(name="BFA POULE A", code="BFA")],
            )
        ],
        teams=[
            TeamRecord(
                club_code="0690044",
                name="VV SAONE",
                entity_code="LIRA",
                poule_code="BFA",
                venues=[VenueRecord(name="SALLE DES SPORTS", address=["671 ROUTE DES ECHETS"], city="69250 MONTANAY")],
            ),
            TeamRecord(
                club_code="0699603",
                name="ASUL LYON",
                entity_code="LIRA",
                poule_code="BFA",
                venues=[VenueRecord(name="ALICE MILLIAT", address=["8 PLACE DU TRAITE DE ROME"], city="69007 LYON")],
            ),
        ],
        matches=[
            # Plateau match hosted at VV SAONE's gym, between ASUL and BOURGOIN (3rd participant in pool owns venue!)
            MatchRecord(
                code="BFAA001",
                entity="LIRA",
                season=s26,
                a_team="ASUL LYON",
                b_team="CS BOURGOIN",
                a_club_code="0699603",
                b_club_code="0384638",
                venue="SALLE DES SPORTS",
            ),
            # Match with city-less FDME + placeholder calendar venue match
            MatchRecord(
                code="BFAA002",
                entity="LIRA",
                season=s26,
                a_team="VV SAONE",
                b_team="ASUL LYON",
                a_club_code="0690044",
                b_club_code="0699603",
                venue="ALICE MILLIAT",
            ),
            MatchRecord(
                code="BFAA003",
                entity="LIRA",
                season=s26,
                a_team="VV SAONE",
                b_team="CS BOURGOIN",
                a_club_code="0690044",
                b_club_code="0384638",
                venue="GYMNASE A DETERMINER",
            ),
        ],
        fdmes={
            # City missing in FDME must NOT create a duplicate city-less ALICE MILLIAT row
            ("2026/2027", "LIRA", "BFAA002"): FdmeRecord(
                code="BFAA002",
                entity="LIRA",
                season=s26,
                venue="ALICE MILLIAT",
                city=None,
            )
        },
    )

    with Session(engine) as session:
        SpykeIngestionService(session).ingest(dataset, import_type="test")

        # Exactly 2 venues (no fake city-less ALICE MILLIAT, no placeholder GYMNASE A DETERMINER)
        assert session.scalar(select(func.count(VenueModel.id))) == 2

        ts_asul = session.scalar(select(TeamSeasonModel).where(TeamSeasonModel.normalized_name == "ASUL LYON"))
        assert ts_asul is not None and ts_asul.home_venue is not None
        assert ts_asul.home_venue.city == "LYON"

        m1 = session.scalar(select(MatchModel).where(MatchModel.code == "BFAA001"))
        m2 = session.scalar(select(MatchModel).where(MatchModel.code == "BFAA002"))
        m3 = session.scalar(select(MatchModel).where(MatchModel.code == "BFAA003"))
        assert m1 is not None and m1.venue is not None and m1.venue.city == "MONTANAY"
        assert m2 is not None and m2.venue is not None and m2.venue.city == "LYON"
        assert m3 is not None and m3.venue_id is None

        audit = audit_database_quality(session)
        assert audit.venues_city_less == 0
        assert audit.venues_placeholder_count == 0
        assert audit.matches_with_city_qualified_venue == 2
