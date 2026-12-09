from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from spyke.application.imports.adressier import AdressierImporter
from spyke.application.imports.clubs import ClubsImporter
from spyke.application.imports.competitions import CompetitionImporter
from spyke.application.imports.entities import EntitiesImporter
from spyke.domain.entities.organisation import Season
from spyke.domain.enums import ArchiveMode, Echelon
from spyke.infrastructure.ffvb.bulk_documents import BulkDocumentDownloader, DocumentBatchConfig
from spyke.infrastructure.ffvb.client import FfvbClient
from spyke.infrastructure.ffvb.dto import CompetitionRecord, EntityRecord, PouleRecord
from spyke.infrastructure.sources.http import SourceHttpClient
from spyke.infrastructure.storage.service import ArchiveService


def _club_html(code: str, name: str) -> bytes:
    return f"""
    <html><body><table>
      <tr><td class="titreblanc_gd">{code} {name}</td></tr>
      <tr><td>Fiche du Club</td></tr>
      <tr><td>
        <table>
          <tr><td class="lienblanc_pt">Siège Social</td></tr>
          <tr><td class="lienquestion">1 Rue Volley</td></tr>
        </table>
        <table>
          <tr><td class="lienblanc_pt">Coordonnées</td></tr>
          <tr><td>Email</td><td><a href="mailto:contact@club.fr">contact@club.fr</a></td></tr>
        </table>
        <table>
          <tr><td class="lienblanc_pt">Correspondant.e</td></tr>
          <tr><td class="lienquestion">Jean Dupont</td></tr>
        </table>
      </td></tr>
      <tr><td>Ligue Régionale</td><td class="liensuite4_gd" align="center">09</td></tr>
      <tr><td>Comité Départemental</td><td class="liensuite4_gd" align="center">069</td></tr>
    </table></body></html>
    """.encode()


def _entity_dir_html(club_codes: list[str], parent_code: str = "009") -> bytes:
    club_rows = "".join(f'<tr><td class="lienquestion" align="center">{c}</td></tr>' for c in club_codes)
    return f"""
    <html><body>
      <table>
        <tr><td>Fiche de la Ligue</td></tr>
        <tr><td>
          <table><tr><td class="lienblanc_pt">Divers</td></tr><tr><td>Président</td><td>Alice</td></tr></table>
        </td></tr>
      </table>
      <table>
        <tr><td>Liste des Comités Départementaux</td></tr>
        <tr><td class="liensuite4_gd" align="center">{parent_code}</td></tr>
      </table>
      <table>
        <tr><td>Liste des Clubs</td></tr>
        {club_rows}
      </table>
    </body></html>
    """.encode()


def _competitions_html(comp_name: str, poule_code: str) -> bytes:
    return f"""
    <html><body><table>
      <tr><td class="lienblanc" align="left">Compétitions</td></tr>
      <tr><td class="liengris" align="left">{comp_name}</td></tr>
      <tr><td class="rubrique1" align="left">
        <a href="vbspo_calendrier.php?poule={poule_code}&tour=01&division=PMA">Poule A</a>
      </td></tr>
    </table></body></html>
    """.encode()


def _addressier_csv(club_code: str, club_name: str) -> bytes:
    header = (
        "Entite;Poule;NClub;NomClub;Ligue;Pos;Couleurs;Pdt;Entr;Adj;Corresp;"
        "Adr1;Adr2;Adr3;Ville;Tel;Port;Mail;S1Nom;S1Adr1;S1Adr2;S1Adr3;S1Ville;S1Tel;S1Sol;S1Cap;S1Trsp\n"
    )
    row = (
        f"LIRA;PMA;{club_code};{club_name};LIRA;1;Bleu;Pdt;Coach Jean;Adj;Corresp;"
        "Rue 1;;;Lyon;0400000000;;c@club.fr;Palais;10 Av;;;Lyon;;;;\n"
    )
    return (header + row).encode("windows-1252")


def test_entities_clubs_competitions_and_adressier_bulk_pipeline(tmp_path: Path) -> None:
    http_calls: list[tuple[str, str]] = []
    addr_failures_left = 1

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal addr_failures_left
        path = request.url.path
        if path.endswith("rech_aff_club.php"):
            form = parse_qs(request.content.decode())
            if id_club := form.get("id_club", [""])[0]:
                http_calls.append(("club", id_club))
                return httpx.Response(
                    200,
                    content=_club_html(id_club, f"CLUB {id_club}"),
                    headers={"content-type": "text/html"},
                    request=request,
                )
            if ligue := form.get("ws_new_ligue", [""])[0]:
                http_calls.append(("entity", ligue))
                return httpx.Response(
                    200,
                    content=_entity_dir_html(["0690001", "0690002"]),
                    headers={"content-type": "text/html"},
                    request=request,
                )
        if path.endswith("vbspo_home.php"):
            codent = request.url.params["codent"]
            http_calls.append(("competitions", codent))
            return httpx.Response(
                200,
                content=_competitions_html(f"Régionale 1 {codent}", "PMA"),
                headers={"content-type": "text/html"},
                request=request,
            )
        if path.endswith("adressier_pdf.php"):
            form = parse_qs(request.content.decode())
            codent = form.get("codent", [""])[0]
            http_calls.append(("adressier", codent))
            if addr_failures_left > 0:
                addr_failures_left -= 1
                return httpx.Response(200, content=b"<html><body>Fatal error</body></html>", request=request)
            assert form.get("adr_poule[]") == ["PMA"]
            return httpx.Response(
                200,
                content=_addressier_csv("0690001", "AS LYON"),
                headers={"content-type": "text/csv"},
                request=request,
            )
        return httpx.Response(404, request=request)

    transport = httpx.MockTransport(handler)
    engine = create_engine("sqlite:///:memory:")

    with (
        Session(engine) as session,
        ArchiveService(tmp_path) as archive,
        FfvbClient(
            http=SourceHttpClient(base_url="https://www.ffvbbeach.org/ffvbapp"),
            archive=archive,
            archive_mode=ArchiveMode.USE,
        ) as client,
    ):

        def make_dl(retries: int = 1) -> BulkDocumentDownloader:
            return BulkDocumentDownloader(
                DocumentBatchConfig(
                    base_url=client.http.base_url,
                    archive_mode=ArchiveMode.USE,
                    engine_name="httpx",
                    max_concurrency=4,
                    min_concurrency=1,
                    retries=retries,
                ),
                archive,
                transport=transport,
            )

        # 1. Entities enrichment
        entities = [
            EntityRecord(code_ffvb="LIRA", name="AUVERGNE-RHONE-ALPES", entity_type=Echelon.REGIONAL, num_ffvb="09")
        ]
        entities_importer = EntitiesImporter(session=session, client=client)
        entities_importer.enrich_entities(entities, downloader=make_dl())
        assert entities[0].clubs_code == ["0690001", "0690002"]
        assert entities[0].president == "Alice"

        # 2. Clubs bulk import + O(1) cached second run
        clubs_importer = ClubsImporter(session=session, client=client)
        clubs = clubs_importer.get_clubs(client, entities, downloader=make_dl())
        assert {c.code_ffvb for c in clubs} == {"0690001", "0690002"}

        http_calls.clear()
        clubs_cached = clubs_importer.get_clubs(client, entities, downloader=make_dl())
        assert len(clubs_cached) == 2
        assert http_calls == []

        # 3. Competitions bulk import
        comp_importer = CompetitionImporter(session=session, client=client)
        comps: list[CompetitionRecord] = comp_importer.get_competitions(
            entities,
            [Season(2025)],
            downloader=make_dl(),
        )
        assert len(comps) == 1
        assert comps[0].pools == [PouleRecord(name="Poule A", code="PMA", tour="01", division="PMA")]

        # 4. Adressiers bulk import (with HTML error retry)
        addr_importer = AdressierImporter(session=session, client=client)
        teams = addr_importer.get_adressiers(entities, comps, [Season(2025)], downloader=make_dl(retries=2))
        assert len(teams) == 1
        assert teams[0].club_code == "0690001"
        assert teams[0].coach == "Coach Jean"
        assert teams[0].venues is not None and teams[0].venues[0].name == "Palais"
