"""Ultra-fast deterministic FPDF stream parser for FFVB FDME match sheet PDFs."""

from __future__ import annotations

from pathlib import Path

import pymupdf

from spyke.domain.entities.organisation import Season
from spyke.infrastructure.ffvb.dto import FdmeRecord, PoolHeaderRecord
from spyke.infrastructure.ffvb.parsers.base import HttpDocumentParser
from spyke.infrastructure.ffvb.parsers.fdme.extractors import (
    ResultsData,
    extract_header,
    extract_referees,
    extract_results,
    extract_rosters,
    extract_sets,
    extract_stream_tokens,
)
from spyke.infrastructure.sources.http import HttpDocument


def _compute_played_and_forfeit(
    res: ResultsData,
    sets_a: int | None,
    sets_b: int | None,
    sets_count: int,
) -> tuple[bool, bool]:
    """Determine whether the match was played and whether it ended by forfeit."""
    total_sets = (sets_a or 0) + (sets_b or 0)
    has_non_zero_score = total_sets > 0
    if not has_non_zero_score and sets_count == 0:
        return False, False

    played = has_non_zero_score or sets_count > 0
    is_forfeit = False
    if played:
        if sets_count == 0 and has_non_zero_score:
            is_forfeit = True
        elif res.sets_summary:
            all_shutout = all(
                (s.duration_minutes or 0) == 0
                and ((s.points_a == 25 and s.points_b == 0) or (s.points_a == 0 and s.points_b == 25))
                for s in res.sets_summary.values()
            )
            is_forfeit = all_shutout

    return played, is_forfeit


class FdmeParser(HttpDocumentParser[FdmeRecord]):
    """Deterministic high-speed parser for FFVB FDME single-page PDFs."""

    def clean(self, record: FdmeRecord) -> FdmeRecord:
        """Return the normalized FDME record (fields are normalized during extraction)."""
        return record

    def parse(self, document: HttpDocument) -> list[FdmeRecord]:
        """Parse an HTTP PDF document and return a single-element list of FdmeRecord."""
        return [self.parse_record(document)]

    def parse_record(self, document: HttpDocument) -> FdmeRecord:
        """Parse an HTTP PDF document into a complete FdmeRecord."""
        return self.parse_bytes(document.body)

    def parse_file(
        self,
        path: Path | str,
        *,
        entity: str | None = None,
        season: Season | None = None,
    ) -> FdmeRecord:
        """Parse an on-disk FDME PDF file into a complete FdmeRecord."""
        doc = pymupdf.open(str(path))
        try:
            return self.parse_document(doc, entity=entity, season=season)
        finally:
            doc.close()

    def parse_bytes(
        self,
        data: bytes,
        *,
        entity: str | None = None,
        season: Season | None = None,
    ) -> FdmeRecord:
        """Parse an in-memory FDME PDF byte buffer into a complete FdmeRecord."""
        doc = pymupdf.open(stream=data, filetype="pdf")
        try:
            return self.parse_document(doc, entity=entity, season=season)
        finally:
            doc.close()

    def parse_document(
        self,
        doc: pymupdf.Document,
        *,
        entity: str | None = None,
        season: Season | None = None,
    ) -> FdmeRecord:
        """Parse an already-opened PyMuPDF Document into a complete FdmeRecord."""
        if len(doc) != 1:
            raise ValueError(f"Expected a single-page FDME PDF document, got {len(doc)} pages")

        page = doc[0]
        from spyke.infrastructure.lnv.escoresheet import LnvEscoresheetParser, is_lnv_escoresheet_page

        if is_lnv_escoresheet_page(page):
            return LnvEscoresheetParser().parse_page(page, entity=entity, season=season)

        tokens = extract_stream_tokens(doc, page)

        hdr = extract_header(tokens)
        team_left, team_right = extract_rosters(tokens, hdr)
        referees = extract_referees(tokens)
        res = extract_results(tokens)
        sets_list = extract_sets(tokens, hdr, res)

        # Resolve Team A / B aggregate stats onto Left (Home) and Right (Away) teams.
        if hdr.left_is_team_a:
            team_left.total_timeouts = res.total_timeouts_a
            team_left.total_replacements = res.total_replacements_a
            team_left.sets_won = res.sets_a
            team_left.total_points = res.total_points_a

            team_right.total_timeouts = res.total_timeouts_b
            team_right.total_replacements = res.total_replacements_b
            team_right.sets_won = res.sets_b
            team_right.total_points = res.total_points_b
        else:
            team_left.total_timeouts = res.total_timeouts_b
            team_left.total_replacements = res.total_replacements_b
            team_left.sets_won = res.sets_b
            team_left.total_points = res.total_points_b

            team_right.total_timeouts = res.total_timeouts_a
            team_right.total_replacements = res.total_replacements_a
            team_right.sets_won = res.sets_a
            team_right.total_points = res.total_points_a

        sets_a = res.sets_a
        sets_b = res.sets_b
        if sets_a is None and sets_b is None and sets_list:
            sets_a = sum(
                1
                for s in sets_list
                for td in (s.left_team_data, s.right_team_data)
                if td is not None and td.is_A_team and td.won
            )
            sets_b = sum(
                1
                for s in sets_list
                for td in (s.left_team_data, s.right_team_data)
                if td is not None and not td.is_A_team and td.won
            )

        home_sets = sets_a if hdr.left_is_team_a else sets_b
        away_sets = sets_b if hdr.left_is_team_a else sets_a

        played, is_forfeit = _compute_played_and_forfeit(res, sets_a, sets_b, len(sets_list))
        score_final: str | None = None
        if played and home_sets is not None and away_sets is not None:
            score_final = f"{home_sets}/{away_sets}"
        elif res.winner_score_str and res.winner_score_str != "0/0":
            score_final = res.winner_score_str

        winner = res.winner if played else None
        team_data = [team_left, team_right] if (team_left.team_name or team_right.team_name) else []

        return FdmeRecord(
            code=hdr.code,
            entity=entity,
            season=season or hdr.season,
            date=hdr.date,
            raw_date=hdr.raw_date,
            time=hdr.time,
            venue=hdr.venue,
            city=hdr.city,
            journee=hdr.journee,
            gender=hdr.gender,
            category=hdr.category,
            competition_name=hdr.competition_name,
            competition_entity=hdr.competition_entity,
            played=played,
            forfeit=is_forfeit,
            winner=winner,
            score_final=score_final,
            sets_a=sets_a,
            sets_b=sets_b,
            home_sets=home_sets,
            away_sets=away_sets,
            start_time=res.start_time if played else None,
            end_time=res.end_time if played else None,
            duration=res.duration if played else None,
            total_duration_minutes=res.total_duration_minutes if played else None,
            team_data=team_data,
            sets=sets_list,
            referees=referees,
            sanctions=res.sanctions,
            remarks=res.remarks,
        )

    def parse_pool_header_bytes(
        self,
        data: bytes,
        *,
        season_code: str,
        entity_code: str,
        pool_code: str,
    ) -> PoolHeaderRecord | None:
        """Extract only competition name, age category, and gender from a 3-char blank FDME PDF."""
        doc = pymupdf.open(stream=data, filetype="pdf")
        try:
            if len(doc) != 1:
                return None
            tokens = extract_stream_tokens(doc, doc[0])
            hdr = extract_header(tokens)
            comp_name = hdr.competition_name if hdr.competition_name and hdr.competition_name != "-" else None
            if not comp_name and not hdr.category and not hdr.gender:
                return None
            # An unconfigured pool placeholder returns competition_name='-' and category=None
            if comp_name is None and hdr.category is None:
                return None
            return PoolHeaderRecord(
                season_code=season_code,
                entity_code=entity_code,
                pool_code=pool_code,
                competition_name=comp_name,
                category=hdr.category,
                gender=hdr.gender,
                competition_entity=hdr.competition_entity,
            )
        finally:
            doc.close()
