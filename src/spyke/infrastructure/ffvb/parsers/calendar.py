import csv
import html
import io
import logging
import re

from spyke.domain.entities.organisation import Season
from spyke.domain.enums import RoleReferee
from spyke.infrastructure.ffvb.dto import MatchRecord, RefereeRecord
from spyke.infrastructure.ffvb.parsers.base import HttpDocumentParser
from spyke.infrastructure.sources.http import HttpDocument

logger = logging.getLogger(__name__)

COL_ENTITE = 0  # Entité
COL_JOURNEE = 1  # Jo
COL_MATCH = 2  # Match (code match, ex: "2FA002", "EMA051")
COL_DATE = 3  # Date (YYYY-MM-DD)
COL_HEURE = 4  # Heure (HH:MM)
COL_EQA_NO = 5  # EQA_no (N° club A, ex: "0132380")
COL_EQA_NOM = 6  # EQA_nom (Équipe A)
COL_EQB_NO = 7  # EQB_no (N° club B)
COL_EQB_NOM = 8  # EQB_nom (Équipe B)
COL_SET = 9  # Set  (" 3/1", " 0/3", " 3/P", "")
COL_SCORE = 10  # Score ("25-18,16-25,25-20" — scores détaillés par set)
COL_TOTAL = 11  # Total ("75-53" — total points)
COL_SALLE = 12  # Salle
COL_ARB1_LIC = 13  # Arb1_Lic
COL_ARB1_NOM = 14  # Arb1_Nom
COL_ARB1_LR = 15  # Arb1_LR (ligue régionale)
COL_ARB1_CD = 16  # Arb1_CD (comité départemental)
COL_ARB2_LIC = 17  # Arb2_Lic
COL_ARB2_NOM = 18  # Arb2_Nom
COL_ARB2_LR = 19  # Arb2_LR
COL_ARB2_CD = 20  # Arb2_CD
COL_JDL1_LIC = 21  # Jdl1_Lic
COL_JDL1_NOM = 22  # Jdl1_Nom
COL_JDL2_LIC = 23  # Jdl2_Lic
COL_JDL2_NOM = 24  # Jdl2_Nom
COL_JDL3_LIC = 25  # Jdl3_Lic
COL_JDL3_NOM = 26  # Jdl3_Nom
COL_JDL4_LIC = 27  # Jdl4_Lic
COL_JDL4_NOM = 28  # Jdl4_Nom
COL_MRQ1_LIC = 29  # Mrq1_Lic
COL_MRQ1_NOM = 30  # Mrq1_Nom
COL_MRQ2_LIC = 31  # Mrq2_Lic
COL_MRQ2_NOM = 32  # Mrq2_Nom
COL_SUP_LIC = 33  # Sup_Lic
COL_SUP_NOM = 34  # Sup_Nom
COL_SLNV_LIC = 35  # Slnv_Lic
COL_SLNV_NOM = 36  # Slnv_Nom
COL_VID_LIC = 37  # Vid_Lic
COL_VID_NOM = 38  # Vid_Nom
# Colonne 39 : vide (trailing ;)

MIN_COLUMNS = 13  # Minimum requis pour un export valide (jusqu'à Salle)
EXPECTED_COLUMNS = 40
_HEAD_LEN = 5  # Entité, Jo, Match, Date, Heure
_TAIL_LEN = 27  # Arb1_Lic (col 13) .. trailing empty (col 39)
_CLUB_CODE_RE = re.compile(r"^\d{7}$")
_SET_RESULT_RE = re.compile(r"^\s*[0-9PF]+\s*/\s*[0-9PF]+\s*$")

# Timeout plus long pour l'export CSV (le serveur peut mettre > 45s)
EXPORT_TIMEOUT = 90


def _join_nonempty(parts: list[str]) -> str:
    return "; ".join(p.strip() for p in parts if p and p.strip())


def _is_officials_tail(tail: list[str]) -> bool:
    """Return True when the trailing 27 columns match the Arb1..Vid layout."""
    if len(tail) != _TAIL_LEN:
        return False
    arb1_lic = tail[0].strip()
    arb2_lic = tail[4].strip()
    return (arb1_lic in ("", "0") or arb1_lic.isdigit()) and (arb2_lic in ("", "0") or arb2_lic.isdigit())


def _realign_overlong_row(row: list[str]) -> list[str] | None:
    """Realign a CSV row with >40 fields caused by unescaped ';' in team or venue names."""
    if len(row) <= EXPECTED_COLUMNS:
        return row
    head = row[:_HEAD_LEN]
    tail = row[-_TAIL_LEN:]
    if not _is_officials_tail(tail):
        return None

    mid = row[_HEAD_LEN:-_TAIL_LEN]
    if len(mid) < 8:
        return None

    eqa_no = mid[0]
    eqb_idx: int | None = None
    for idx in range(2, len(mid) - 4):
        if _CLUB_CODE_RE.match(mid[idx].strip()):
            eqb_idx = idx
            break

    if eqb_idx is not None:
        eqa_nom = _join_nonempty(mid[1:eqb_idx])
        eqb_no = mid[eqb_idx]
        after_eqb = mid[eqb_idx + 1 :]
    else:
        eqa_nom = mid[1]
        eqb_no = mid[2]
        after_eqb = mid[3:]

    if len(after_eqb) < 5:
        return None

    set_idx: int | None = None
    for idx in range(1, len(after_eqb) - 3):
        if _SET_RESULT_RE.match(after_eqb[idx]):
            set_idx = idx
            break

    if set_idx is not None:
        eqb_nom = _join_nonempty(after_eqb[:set_idx])
        set_col = after_eqb[set_idx]
        score_col = after_eqb[set_idx + 1]
        total_col = after_eqb[set_idx + 2]
        salle = _join_nonempty(after_eqb[set_idx + 3 :])
    else:
        eqb_nom = _join_nonempty(after_eqb[:-4])
        set_col = after_eqb[-4]
        score_col = after_eqb[-3]
        total_col = after_eqb[-2]
        salle = after_eqb[-1]

    return head + [eqa_no, eqa_nom, eqb_no, eqb_nom, set_col, score_col, total_col, salle] + tail


class CalendarParser(HttpDocumentParser[MatchRecord]):
    """Parse club listings and individual club pages from the FFVB directory."""

    def parse(self, document: HttpDocument, entity_code: str, season: Season) -> list[MatchRecord]:
        try:
            content = document.body.decode("latin-1")
        except (UnicodeDecodeError, AttributeError):
            try:
                content = document.body.decode("utf-8")
            except Exception:
                logger.error("Impossible de décoder l'export pour %s", entity_code)
                return []

        if not content.strip():
            logger.warning("Export vide pour %s (saison %s)", entity_code, season)
            return []

        # Unescape HTML entities (ex: &#039; for apostrophe) to prevent semicolons
        # from breaking the CSV delimiter ';'
        content = html.unescape(content)

        # Parse raw ';'-delimited export without quotechar handling so unescaped '"'
        # inside venue or team names never swallows subsequent lines.
        reader = csv.reader(io.StringIO(content), delimiter=";", quoting=csv.QUOTE_NONE)
        matches: list[MatchRecord] = []
        header_len = EXPECTED_COLUMNS
        for row_idx, raw_row in enumerate(reader):
            # Ignorer la première ligne (en-têtes)
            if row_idx == 0:
                header_len = len(raw_row) or EXPECTED_COLUMNS
                continue
            if not raw_row or (len(raw_row) == 1 and not raw_row[0].strip()):
                continue

            row = raw_row
            if len(row) < MIN_COLUMNS:
                logger.warning(
                    "Ligne %d pour %s (saison %s) ignorée: trop peu de colonnes (%d < %d): %s",
                    row_idx + 1,
                    entity_code,
                    season,
                    len(row),
                    MIN_COLUMNS,
                    row,
                )
                continue

            if len(row) > EXPECTED_COLUMNS:
                realigned = _realign_overlong_row(row)
                if realigned is not None:
                    logger.warning(
                        "Ligne %d pour %s (saison %s) réalignée (%d -> %d colonnes)",
                        row_idx + 1,
                        entity_code,
                        season,
                        len(row),
                        len(realigned),
                    )
                    row = realigned
                else:
                    logger.warning(
                        "Ligne %d pour %s (saison %s) a %d colonnes (attendu %d), tronquée aux champs de base: %s",
                        row_idx + 1,
                        entity_code,
                        season,
                        len(row),
                        EXPECTED_COLUMNS,
                        row,
                    )
            elif len(row) != EXPECTED_COLUMNS and len(row) != header_len:
                logger.warning(
                    "Ligne %d pour %s (saison %s) a un nombre inattendu de colonnes (%d au lieu de %d): %s",
                    row_idx + 1,
                    entity_code,
                    season,
                    len(row),
                    EXPECTED_COLUMNS,
                    row,
                )

            code_match = self._clean_str(row[COL_MATCH])
            if not code_match:
                logger.warning(
                    "Ligne %d pour %s (saison %s) a un code de match manquant: %s",
                    row_idx + 1,
                    entity_code,
                    season,
                    row,
                )
                continue

            # Équipes
            equipe_a_nom = self._clean_str(row[COL_EQA_NOM])
            equipe_b_nom = self._clean_str(row[COL_EQB_NOM])

            club_a_code = self._clean_str(row[COL_EQA_NO])
            club_b_code = self._clean_str(row[COL_EQB_NO])

            # Score sets depuis la colonne Set (" 3/1", " P/3", etc.)
            set_result: tuple[str, str] | None = None
            if (
                len(row) > COL_SET
                and (set_str := self._clean_str(row[COL_SET]))
                and len(parts := set_str.split("/")) == 2
                and (sa := self._clean_str(parts[0]))
                and (sb := self._clean_str(parts[1]))
            ):
                set_result = (sa, sb)

            # Scores détaillés par set depuis la colonne Score ("25-18,16-25,25-20")
            sets: list[tuple[int, int]] | None = None
            if len(row) > COL_SCORE and (score_str := self._clean_str(row[COL_SCORE])):
                for part in score_str.split(","):
                    scores = part.split("-")
                    if (
                        len(scores) == 2
                        and (sa := self._clean_str(scores[0]))
                        and (sb := self._clean_str(scores[1]))
                        and sa.isdigit()
                        and sb.isdigit()
                    ):
                        sets = sets or []
                        sets.append((int(sa), int(sb)))

            # Total points ("50-23")
            total_points: tuple[int, int] | None = None
            if len(row) > COL_TOTAL and (tot_str := self._clean_str(row[COL_TOTAL])):
                tot_parts = tot_str.split("-")
                if (
                    len(tot_parts) == 2
                    and (ta := self._clean_str(tot_parts[0]))
                    and (tb := self._clean_str(tot_parts[1]))
                    and ta.isdigit()
                    and tb.isdigit()
                ):
                    total_points = (int(ta), int(tb))

            # Date et heure
            date_match: str | None = None
            if len(row) > COL_DATE and row[COL_DATE] and re.match(r"^\d{4}-\d{2}-\d{2}$", row[COL_DATE]):
                date_match = row[COL_DATE]
            heure: str | None = None
            if len(row) > COL_HEURE and row[COL_HEURE] and re.match(r"^\d{2}:\d{2}$", row[COL_HEURE]):
                heure = row[COL_HEURE]
            salle: str | None = None
            if len(row) > COL_SALLE and row[COL_SALLE]:
                salle = self._clean_str(row[COL_SALLE])
            journee: str | None = None
            if len(row) > COL_JOURNEE and row[COL_JOURNEE]:
                journee = self._clean_str(row[COL_JOURNEE])

            # Arbitres
            referees: list[RefereeRecord] = []
            for lic_col, nom_col, lr_col, cd_col, role in [
                (COL_ARB1_LIC, COL_ARB1_NOM, COL_ARB1_LR, COL_ARB1_CD, RoleReferee.PREMIER),
                (COL_ARB2_LIC, COL_ARB2_NOM, COL_ARB2_LR, COL_ARB2_CD, RoleReferee.SECOND),
            ]:
                if nom_col < len(row):
                    arb_nom = self._clean_str(row[nom_col])
                    arb_lic = self._clean_str(row[lic_col]) if lic_col < len(row) else None
                    # Filtrer les licences/noms "0" (placeholder FFVB pour vide)
                    if arb_lic == "0":
                        arb_lic = None
                    if arb_nom == "0":
                        arb_nom = None
                    if arb_nom or arb_lic:
                        referees.append(
                            RefereeRecord(
                                licence=arb_lic or "",
                                name=arb_nom or "",
                                entity=self._clean_str(row[lr_col]) if lr_col < len(row) else None,
                                department=self._clean_str(row[cd_col]) if cd_col < len(row) else None,
                                role=role,
                            )
                        )

            # Juges de ligne (paires licence/nom : colonnes 21-28)
            juges_ligne: list[RefereeRecord] = []
            for jl_lic_col, jl_nom_col in (
                (COL_JDL1_LIC, COL_JDL1_NOM),
                (COL_JDL2_LIC, COL_JDL2_NOM),
                (COL_JDL3_LIC, COL_JDL3_NOM),
                (COL_JDL4_LIC, COL_JDL4_NOM),
            ):
                if jl_nom_col < len(row):
                    jl_nom = self._clean_str(row[jl_nom_col])
                    jl_lic = self._clean_str(row[jl_lic_col]) if jl_lic_col < len(row) else None
                    if jl_lic == "0":
                        jl_lic = None
                    if jl_nom == "0":
                        jl_nom = None
                    if jl_nom or jl_lic:
                        juges_ligne.append(
                            RefereeRecord(
                                licence=jl_lic,
                                name=jl_nom or "",
                                role=RoleReferee.JUGE_LIGNE,
                            )
                        )

            # Marqueurs (paires licence/nom : colonnes 29-32)
            marqueurs: list[RefereeRecord] = []
            for mrq_nom_col, mrq_lic_col, role in (
                (COL_MRQ1_NOM, COL_MRQ1_LIC, RoleReferee.MARQUEUR),
                (COL_MRQ2_NOM, COL_MRQ2_LIC, RoleReferee.MARQUEUR_ASSISTANT),
            ):
                if mrq_nom_col < len(row):
                    mrq = self._clean_str(row[mrq_nom_col])
                    mrq_lic = self._clean_str(row[mrq_lic_col]) if mrq_lic_col < len(row) else None
                    if mrq_lic == "0":
                        mrq_lic = None
                    if mrq == "0":
                        mrq = None
                    if mrq or mrq_lic:
                        marqueurs.append(
                            RefereeRecord(
                                licence=mrq_lic,
                                name=mrq or "",
                                role=role,
                            )
                        )

            # Entité source réelle de la ligne si renseignée (ex: AALNV dans export ABCCS)
            entity = self._clean_str(row[COL_ENTITE]) if len(row) > COL_ENTITE else entity_code
            if entity and entity != entity_code:
                logger.warning(
                    "Ligne %d pour %s (saison %s) a une entité source différente: %s",
                    row_idx + 1,
                    entity_code,
                    season,
                    entity,
                )

            match_info = MatchRecord(
                code=code_match,
                entity=entity or entity_code,
                season=season,
                a_team=equipe_a_nom,
                b_team=equipe_b_nom,
                a_club_code=club_a_code,
                b_club_code=club_b_code,
                date=date_match,
                time=heure,
                score=set_result,
                venue=salle,
                sets=sets or None,
                total_points=total_points,
                referees=referees or None,
                marqueurs=marqueurs or None,
                line_judges=juges_ligne or None,
                journee=journee,
            )

            matches.append(match_info)
        return matches
