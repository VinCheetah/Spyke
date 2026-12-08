"""High-precision matcher linking FFVB clubs in Spyke to Volleybox club entries."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher

from spyke.infrastructure.logos.volleybox import VolleyboxClubDetail, VolleyboxClubEntry
from spyke.infrastructure.logos.website_extractor import normalize_website_domain

_STOPWORDS = frozenset(
    {
        "VOLLEY",
        "BALL",
        "VOLLEYBALL",
        "VB",
        "CLUB",
        "VC",
        "VBC",
        "V",
        "B",
        "AS",
        "ASS",
        "ASSOCIATION",
        "SPORTIVE",
        "SPORTIF",
        "SPORTS",
        "SP",
        "SPORT",
        "US",
        "UNION",
        "ES",
        "ENTENTE",
        "ENT",
        "CS",
        "AC",
        "SC",
        "SMASH",
        "OLYMPIQUE",
        "OLYMPIC",
        "STADE",
        "ETOILE",
        "AV",
        "AVENIR",
        "AMICALE",
        "AMICAL",
        "FOYER",
        "LA",
        "LE",
        "LES",
        "DE",
        "DU",
        "DES",
        "D",
        "L",
        "MJC",
        "FJEP",
        "AL",
        "CO",
        "CA",
        "FC",
        "RC",
        "EC",
        "OC",
        "SL",
        "JA",
        "SA",
        "EA",
        "UA",
        "JS",
        "GS",
        "U21",
        "U20",
        "U19",
        "U18",
        "U17",
        "U15",
        "U13",
        "CFC",
        "PRO",
        "ELITE",
        "II",
        "III",
        "2",
        "3",
        "FRANCE",
        "METROPOLE",
        "AGGLOMERATION",
        "COMMUNAUTE",
        "DISTRICT",
        "PAYS",
        "CANTON",
        "VAL",
        "SUD",
        "NORD",
        "EST",
        "OUEST",
        "SAINT",
        "ST",
        "SAINTE",
        "STE",
        "SUR",
        "EN",
        "SOUS",
        "AUX",
        "AU",
        "PATRONAGE",
        "LAIQUE",
        "PAT",
        "LAIQ",
        "JEUNESSE",
        "RACING",
        "MUNICIPAL",
        "ATHLETIC",
        "ATHLETIQUE",
    }
)

_CITY_STOPWORDS = frozenset({"LA", "LE", "LES", "DE", "DU", "DES", "SUR", "EN", "SOUS", "SAINT", "SAINTE", "L", "D"})

_QUALIFIERS: dict[str, frozenset[str]] = {
    "BEACH": frozenset({"BEACH", "PLAGE"}),
    "ASSIS": frozenset({"ASSIS", "HANDISPORT"}),
    "SOURDS": frozenset({"SOURDS", "SILENCE"}),
    "LOISIR": frozenset({"LOISIR", "LOISIRS", "DETENTE"}),
    "ASPTT": frozenset({"ASPTT"}),
    "CHEMINOTS": frozenset({"CHEMINOTS", "CHEMINOT", "SNCF"}),
    "GAZELEC": frozenset({"GAZELEC", "EDF", "GDF"}),
    "UNIVERSITAIRE": frozenset(
        {"UNIVERSITAIRE", "UNIVERSITE", "ETUDIANT", "ETUDIANTS", "PUC", "BEC", "LUC", "VUC", "NUC", "TUC", "MUC", "RUC"}
    ),
    "MILITAIRE": frozenset({"CSA", "CSAD", "ARMEE", "GARNISON"}),
    "POLE": frozenset({"POLE", "ESPOIRS", "ESPOIR", "IFVB"}),
}

_DEMONYM_SUFFIXES = (
    "IENNES",
    "IENNE",
    "IENS",
    "IEN",
    "AISES",
    "AISE",
    "OISES",
    "OISE",
    "AINES",
    "AINE",
    "AIS",
    "OIS",
    "AIN",
)
_IDF_DEPTS = frozenset({"75", "92", "93", "94"})


def _strip_accents(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", value) if not unicodedata.combining(c))


def strip_team_suffix(value: str) -> str:
    text = value.strip()
    while True:
        updated = re.sub(r"\s+(?:U\d{2}|M\d{2}|F\d{2}|CFC|II|III|2|3|B)$", "", text, flags=re.IGNORECASE).strip()
        if updated == text:
            return text
        text = updated


def norm_club_text(value: str) -> str:
    text = _strip_accents(value or "").upper()
    text = re.sub(r"\b(?:U|M|F)\d{2}\b", " ", text)
    text = re.sub(r"\bCFC\b", " ", text)
    text = re.sub(r"\bV\s+B(?:\s+C)?\b", lambda m: m.group(0).replace(" ", ""), text)
    text = re.sub(r"[^A-Z0-9]+", " ", text).strip()
    return text


def norm_city_text(value: str) -> str:
    text = _strip_accents(value or "").upper()
    text = re.sub(r"\b\d{2,5}\b", " ", text)
    text = re.sub(r"\bCEDEX\b", " ", text)
    text = re.sub(r"\bST\b", "SAINT", text)
    text = re.sub(r"\bSTE\b", "SAINTE", text)
    text = re.sub(r"[^A-Z0-9]+", " ", text).strip()
    return text


def _extract_dept(value: str) -> str | None:
    match = re.search(r"\b(\d{2,3})\b", value or "")
    return match.group(1).zfill(2) if match else None


def _stem_token(token: str) -> str:
    for suffix in _DEMONYM_SUFFIXES:
        if len(token) > len(suffix) + 3 and token.endswith(suffix):
            return token[: -len(suffix)]
    return token


def core_tokens(value: str) -> set[str]:
    tokens = set(norm_club_text(value).split())
    return {t for t in tokens if t not in _STOPWORDS and len(t) >= 2}


def stemmed_tokens(tokens: set[str]) -> set[str]:
    return {_stem_token(t) for t in tokens}


def _token_overlap_score(tokens_a: set[str], tokens_b: set[str]) -> float:
    if not tokens_a or not tokens_b:
        return 0.0
    exact_inter = len(tokens_a & tokens_b)
    if exact_inter:
        jacc = exact_inter / len(tokens_a | tokens_b)
        contain = exact_inter / min(len(tokens_a), len(tokens_b))
        return 0.65 * jacc + 0.35 * contain

    stems_a = stemmed_tokens(tokens_a)
    stems_b = stemmed_tokens(tokens_b)
    stem_inter = len(stems_a & stems_b)
    if stem_inter:
        jacc = stem_inter / len(stems_a | stems_b)
        contain = stem_inter / min(len(stems_a), len(stems_b))
        return 0.85 * (0.65 * jacc + 0.35 * contain)

    # Prefix fallback for French demonyms like AMBARESIENNE vs AMBARES
    prefix_hits = 0
    for ta in tokens_a:
        for tb in tokens_b:
            short, long = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
            if len(short) >= 4 and (
                long.startswith(short[: max(4, len(short) - 1)]) or SequenceMatcher(None, ta, tb).ratio() >= 0.78
            ):
                prefix_hits += 1
                break
    if prefix_hits:
        return 0.75 * (prefix_hits / min(len(tokens_a), len(tokens_b)))
    return 0.0


def _get_qualifiers(value: str) -> set[str]:
    tokens = set(norm_club_text(value).split())
    return {q for q, words in _QUALIFIERS.items() if tokens & words}


_PREFIX_CODES = frozenset(
    {"AC", "AS", "US", "ES", "CS", "SC", "FC", "RC", "OC", "EC", "JA", "VB", "VC", "VBC", "PUC", "GFC"}
)


def _get_initials_variants(value: str) -> set[str]:
    tokens = [t for t in norm_club_text(value).split() if t not in _CITY_STOPWORDS]
    if not tokens:
        return set()
    variants = {"".join(t[0] for t in tokens)}
    if tokens[0] in _PREFIX_CODES and len(tokens) >= 2:
        variants.add(tokens[0] + "".join(t[0] for t in tokens[1:]))
    return variants


@dataclass(frozen=True, slots=True)
class ClubMatchInput:
    """Normalized database club fields used for logo matching."""

    club_id: int
    code_ffvb: str
    name: str
    city: str | None
    department: str | None
    website: str | None
    team_names: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class VolleyboxMatchCandidate:
    """Scored Volleybox candidate for one FFVB club."""

    entry: VolleyboxClubEntry
    confidence: float
    reason: str
    matched_via_website: bool = False
    matched_via_team_only: bool = False


@dataclass(frozen=True, slots=True)
class _IndexedGroup:
    rep: VolleyboxClubEntry
    v_norm: str
    v_slug_norm: str
    v_city: str
    v_dept: str | None
    v_core: set[str]
    v_slug_core: set[str]
    v_quals: set[str]
    v_initials: set[str]
    v_city_tokens: set[str]
    is_reserve_or_youth: bool
    all_urls: tuple[str, ...]


class VolleyboxClubMatcher:
    """Fast inverted-index matcher between FFVB clubs and Volleybox France entries."""

    def __init__(
        self,
        entries: list[VolleyboxClubEntry],
        details_by_url: dict[str, VolleyboxClubDetail] | None = None,
    ) -> None:
        self.details_by_url = details_by_url or {}
        real_entries = [e for e in entries if e.has_real_logo]

        grouped: dict[tuple[str, str], list[VolleyboxClubEntry]] = defaultdict(list)
        for entry in real_entries:
            base = strip_team_suffix(entry.name)
            key = (norm_club_text(base), norm_city_text(entry.city))
            grouped[key].append(entry)

        self._groups: list[_IndexedGroup] = []
        self._token_index: dict[str, list[int]] = defaultdict(list)
        self._domain_index: dict[str, list[int]] = defaultdict(list)

        for (v_norm, v_city), items in grouped.items():
            items_sorted = sorted(
                items,
                key=lambda x: (
                    bool(re.search(r"\b(U\d{2}|CFC|2|3|II)\b", x.name, re.IGNORECASE)),
                    x.gender != "M",
                    len(x.name),
                ),
            )
            rep = items_sorted[0]
            depts = {d for x in items if (d := _extract_dept(x.city))}
            v_dept = next(iter(depts)) if len(depts) == 1 else None
            v_core = core_tokens(rep.name)
            v_slug_norm = norm_club_text(rep.url_slug.replace("-", " "))
            v_slug_core = core_tokens(v_slug_norm)
            v_city_tokens = set(v_city.split()) - _CITY_STOPWORDS

            idx = len(self._groups)
            group = _IndexedGroup(
                rep=rep,
                v_norm=v_norm,
                v_slug_norm=v_slug_norm,
                v_city=v_city,
                v_dept=v_dept,
                v_core=v_core,
                v_slug_core=v_slug_core,
                v_quals=_get_qualifiers(rep.name),
                v_initials=_get_initials_variants(rep.name),
                v_city_tokens=v_city_tokens,
                is_reserve_or_youth=bool(re.search(r"\b(U\d{2}|CFC|2|3|II)\b", rep.name, re.IGNORECASE)),
                all_urls=tuple(dict.fromkeys(x.url for x in items)),
            )
            self._groups.append(group)

            index_tokens = v_core | v_slug_core | v_city_tokens | stemmed_tokens(v_core)
            for tok in index_tokens:
                self._token_index[tok].append(idx)

            for u in group.all_urls:
                detail = self.details_by_url.get(u)
                if detail and detail.website:
                    dom = normalize_website_domain(detail.website)
                    if dom:
                        self._domain_index[dom].append(idx)

    @property
    def group_count(self) -> int:
        return len(self._groups)

    def _score_one_name(
        self,
        c_norm: str,
        c_core: set[str],
        c_inits: set[str],
        c_city: str,
        c_city_tokens: set[str],
        g: _IndexedGroup,
        *,
        allow_city_in_name: bool = True,
    ) -> tuple[float, float, float, float, bool]:
        city_match = 0.0
        if c_city and g.v_city:
            if c_city == g.v_city:
                city_match = 1.0
            elif c_city in g.v_city or g.v_city in c_city:
                city_match = 0.85
            elif (c_city_tokens and (c_city_tokens & g.v_city_tokens)) or (
                SequenceMatcher(None, c_city, g.v_city).ratio() >= 0.85
            ):
                city_match = 0.75

        if allow_city_in_name and g.v_city_tokens and g.v_city_tokens.issubset(set(c_norm.split())):
            city_match = max(city_match, 0.85)

        if not c_norm or not g.v_norm:
            return 0.0, 0.0, 0.0, city_match, False

        if c_norm == g.v_norm or c_norm == g.v_slug_norm:
            return 1.0, 1.0, 1.0, city_match, False

        acronym_hit = False
        c_compact = c_norm.replace(" ", "")
        v_compact = g.v_norm.replace(" ", "")
        best_core_sim = 0.0
        if (len(c_compact) >= 3 and c_compact in g.v_initials) or (len(v_compact) >= 3 and v_compact in c_inits):
            acronym_hit = True
            best_core_sim = 0.90

        name_sim = max(
            SequenceMatcher(None, c_norm, g.v_norm).ratio(),
            SequenceMatcher(None, c_norm, g.v_slug_norm).ratio(),
        )
        best_core_sim = max(
            best_core_sim,
            _token_overlap_score(c_core, g.v_core),
            _token_overlap_score(c_core, g.v_slug_core),
        )

        # Also check Volleybox detail alternative names when cached
        for u in g.all_urls:
            detail = self.details_by_url.get(u)
            if not detail:
                continue
            for alt in detail.alternative_names:
                alt_norm = norm_club_text(alt)
                if alt_norm == c_norm:
                    return 1.0, 1.0, 1.0, city_match, False
                name_sim = max(name_sim, SequenceMatcher(None, c_norm, alt_norm).ratio())
                best_core_sim = max(best_core_sim, _token_overlap_score(c_core, core_tokens(alt)))

        score = 0.40 * name_sim + 0.35 * best_core_sim + 0.25 * city_match
        if city_match >= 0.85 and best_core_sim >= 0.85:
            score = max(score, 0.90)
        if acronym_hit and city_match >= 0.85:
            score = max(score, 0.92)
        return score, name_sim, best_core_sim, city_match, acronym_hit

    def _score_group(self, club: ClubMatchInput, g: _IndexedGroup) -> VolleyboxMatchCandidate | None:
        # 1. Website domain exact cross-check
        c_dom = normalize_website_domain(club.website)
        website_domain_match = False
        website_domain_conflict = False
        if c_dom:
            for u in g.all_urls:
                detail = self.details_by_url.get(u)
                if detail and detail.website:
                    v_dom = normalize_website_domain(detail.website)
                    if v_dom:
                        if v_dom == c_dom:
                            website_domain_match = True
                        else:
                            website_domain_conflict = True

        if website_domain_match:
            return VolleyboxMatchCandidate(
                entry=g.rep,
                confidence=1.0,
                reason=f"exact website domain ({c_dom})",
                matched_via_website=True,
            )

        # 2. Department check (allow Paris-region cluster 75/92/93/94)
        if club.department and g.v_dept:
            c_dept = club.department.zfill(2)
            if c_dept != g.v_dept and not (c_dept in _IDF_DEPTS and g.v_dept in _IDF_DEPTS):
                return None

        # 3. Protected qualifiers penalty
        cl_quals = _get_qualifiers(club.name)
        qual_penalty = 0.0
        if cl_quals != g.v_quals:
            diff = cl_quals ^ g.v_quals
            if diff & {"BEACH", "ASSIS", "SOURDS", "POLE"}:
                # Special handling: Volleybox sometimes mislabels "Volley Ball" as "Volley Beach" (e.g. Stade Poitevin)
                if (
                    diff == {"BEACH"}
                    and ("VOLLEY BEACH" in g.v_norm)
                    and _token_overlap_score(core_tokens(club.name), g.v_slug_core) >= 0.85
                ):
                    qual_penalty = 0.14
                else:
                    qual_penalty = 0.50
            elif diff & {"LOISIR", "ASPTT", "CHEMINOTS", "GAZELEC", "MILITAIRE"}:
                qual_penalty = 0.25

        c_city = norm_city_text(club.city or "")
        c_city_tokens = set(c_city.split()) - _CITY_STOPWORDS
        c_norm = norm_club_text(club.name)
        c_core = core_tokens(club.name)
        c_inits = _get_initials_variants(club.name)

        best_s, ns, cs, cm, acr = self._score_one_name(c_norm, c_core, c_inits, c_city, c_city_tokens, g)
        if ns == 1.0 and cm >= 0.85:
            best_s = 0.99
        elif ns == 1.0 and not (c_city and g.v_city):
            best_s = 0.85

        via_team_only = False
        for tn in club.team_names:
            tn_clean = strip_team_suffix(re.sub(r"\s+\d+$", "", tn.strip()))
            t_norm = norm_club_text(tn_clean)
            if not t_norm or t_norm == c_norm:
                continue
            t_core = core_tokens(tn_clean)
            t_inits = _get_initials_variants(tn_clean)
            ts, tns, tcs, tcm, tacr = self._score_one_name(
                t_norm,
                t_core,
                t_inits,
                c_city,
                c_city_tokens,
                g,
                allow_city_in_name=False,
            )
            if tns == 1.0 and tcm >= 0.85:
                ts = 0.94
            # Guard against mis-assigned team names (e.g. entente or anomalous club code)
            name_overlap = _token_overlap_score(t_core, c_core)
            if name_overlap == 0.0 and tcm < 0.85:
                ts = min(ts, 0.58)
            elif name_overlap == 0.0:
                ts = min(ts, 0.84)
            if ts > best_s:
                best_s, ns, cs, cm, acr = ts, tns, tcs, tcm, tacr
                via_team_only = name_overlap == 0.0

        if g.is_reserve_or_youth:
            best_s = max(0.0, best_s - 0.01)

        if website_domain_conflict and best_s < 0.95:
            best_s = max(0.0, best_s - 0.15)

        best_s = max(0.0, best_s - qual_penalty)
        if best_s < 0.55:
            return None

        reason_parts = [f"n={ns:.2f}", f"c={cs:.2f}", f"city={cm:.2f}"]
        if via_team_only:
            reason_parts.append("via_team")
        if acr:
            reason_parts.append("acronym")
        if qual_penalty:
            reason_parts.append(f"qual=-{qual_penalty:.2f}")
        if website_domain_conflict:
            reason_parts.append("web_diff")

        return VolleyboxMatchCandidate(
            entry=g.rep,
            confidence=round(best_s, 3),
            reason=" ".join(reason_parts),
            matched_via_team_only=via_team_only,
        )

    def _same_club_group(self, a: VolleyboxMatchCandidate, b: VolleyboxMatchCandidate) -> bool:
        if a.entry.logo_url == b.entry.logo_url:
            return True
        ca = core_tokens(a.entry.name)
        cb = core_tokens(b.entry.name)
        na = norm_club_text(strip_team_suffix(a.entry.name))
        nb = norm_club_text(strip_team_suffix(b.entry.name))
        if na == nb:
            return True
        if ca and ca == cb:
            city_a = set(norm_city_text(a.entry.city).split()) - _CITY_STOPWORDS
            city_b = set(norm_city_text(b.entry.city).split()) - _CITY_STOPWORDS
            if not city_a or not city_b or (city_a & city_b):
                return True
        return False

    def match_club(self, club: ClubMatchInput, *, top_k: int = 4) -> tuple[str, list[VolleyboxMatchCandidate]]:
        """Return (status_hint, top_k_candidates) where status_hint is AUTO | REVIEW | MISSING."""
        cand_idxs: set[int] = set()
        c_dom = normalize_website_domain(club.website)
        if c_dom:
            cand_idxs.update(self._domain_index.get(c_dom, ()))

        all_tokens: set[str] = set()
        for t in core_tokens(club.name):
            all_tokens.add(t)
            all_tokens.add(_stem_token(t))
        for tn in club.team_names:
            for t in core_tokens(tn):
                all_tokens.add(t)
                all_tokens.add(_stem_token(t))
        c_city = norm_city_text(club.city or "")
        for t in set(c_city.split()) - _CITY_STOPWORDS:
            all_tokens.add(t)

        for tok in all_tokens:
            cand_idxs.update(self._token_index.get(tok, ()))

        scored: list[VolleyboxMatchCandidate] = []
        for idx in cand_idxs:
            cand = self._score_group(club, self._groups[idx])
            if cand is not None:
                scored.append(cand)

        scored.sort(key=lambda x: -x.confidence)
        # Deduplicate aliases of the same Volleybox club while preserving order
        deduped: list[VolleyboxMatchCandidate] = []
        for cand in scored:
            if any(self._same_club_group(cand, kept) for kept in deduped):
                continue
            deduped.append(cand)
            if len(deduped) >= top_k:
                break

        if not deduped:
            return "MISSING", []

        top = deduped[0]
        if top.matched_via_website:
            return "AUTO", deduped

        second_conf = deduped[1].confidence if len(deduped) > 1 else 0.0
        margin = top.confidence - second_conf
        if top.confidence >= 0.88 and margin >= 0.06 and not top.matched_via_team_only:
            return "AUTO", deduped
        if top.confidence >= 0.65:
            return "REVIEW", deduped
        return "MISSING", []
