"""French geographic reference data, coordinate resolution, and club color parsing."""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from typing import Any, cast


@dataclass(frozen=True, slots=True)
class DepartmentInfo:
    """Metadata and reference centroid for a French department."""

    code: str
    name: str
    region: str
    lat: float
    lng: float


# Reference centroids (prefecture / geographic center) for all French departments + overseas + abroad
FRENCH_DEPARTMENTS: dict[str, DepartmentInfo] = {
    "01": DepartmentInfo("01", "Ain", "Auvergne-Rhône-Alpes", 46.2056, 5.2289),
    "02": DepartmentInfo("02", "Aisne", "Hauts-de-France", 49.5641, 3.6203),
    "03": DepartmentInfo("03", "Allier", "Auvergne-Rhône-Alpes", 46.5653, 3.3344),
    "04": DepartmentInfo("04", "Alpes-de-Haute-Provence", "Provence-Alpes-Côte d'Azur", 44.0925, 6.2361),
    "05": DepartmentInfo("05", "Hautes-Alpes", "Provence-Alpes-Côte d'Azur", 44.5594, 6.0797),
    "06": DepartmentInfo("06", "Alpes-Maritimes", "Provence-Alpes-Côte d'Azur", 43.7102, 7.2620),
    "07": DepartmentInfo("07", "Ardèche", "Auvergne-Rhône-Alpes", 44.7353, 4.5989),
    "08": DepartmentInfo("08", "Ardennes", "Grand Est", 49.7621, 4.7261),
    "09": DepartmentInfo("09", "Ariège", "Occitanie", 42.9639, 1.6053),
    "10": DepartmentInfo("10", "Aube", "Grand Est", 48.2973, 4.0744),
    "11": DepartmentInfo("11", "Aude", "Occitanie", 43.2130, 2.3491),
    "12": DepartmentInfo("12", "Aveyron", "Occitanie", 44.3494, 2.5750),
    "13": DepartmentInfo("13", "Bouches-du-Rhône", "Provence-Alpes-Côte d'Azur", 43.2965, 5.3698),
    "14": DepartmentInfo("14", "Calvados", "Normandie", 49.1829, -0.3707),
    "15": DepartmentInfo("15", "Cantal", "Auvergne-Rhône-Alpes", 44.9258, 2.4444),
    "16": DepartmentInfo("16", "Charente", "Nouvelle-Aquitaine", 45.6484, 0.1562),
    "17": DepartmentInfo("17", "Charente-Maritime", "Nouvelle-Aquitaine", 46.1603, -1.1511),
    "18": DepartmentInfo("18", "Cher", "Centre-Val de Loire", 47.0810, 2.3988),
    "19": DepartmentInfo("19", "Corrèze", "Nouvelle-Aquitaine", 45.2657, 1.7717),
    "2A": DepartmentInfo("2A", "Corse-du-Sud", "Corse", 41.9192, 8.7386),
    "2B": DepartmentInfo("2B", "Haute-Corse", "Corse", 42.6973, 9.4509),
    "21": DepartmentInfo("21", "Côte-d'Or", "Bourgogne-Franche-Comté", 47.3220, 5.0415),
    "22": DepartmentInfo("22", "Côtes-d'Armor", "Bretagne", 48.5142, -2.7658),
    "23": DepartmentInfo("23", "Creuse", "Nouvelle-Aquitaine", 46.1706, 1.8714),
    "24": DepartmentInfo("24", "Dordogne", "Nouvelle-Aquitaine", 45.1845, 0.7218),
    "25": DepartmentInfo("25", "Doubs", "Bourgogne-Franche-Comté", 47.2378, 6.0241),
    "26": DepartmentInfo("26", "Drôme", "Auvergne-Rhône-Alpes", 44.9334, 4.8924),
    "27": DepartmentInfo("27", "Eure", "Normandie", 49.0241, 1.1508),
    "28": DepartmentInfo("28", "Eure-et-Loir", "Centre-Val de Loire", 48.4439, 1.4890),
    "29": DepartmentInfo("29", "Finistère", "Bretagne", 47.9975, -4.0979),
    "30": DepartmentInfo("30", "Gard", "Occitanie", 43.8367, 4.3601),
    "31": DepartmentInfo("31", "Haute-Garonne", "Occitanie", 43.6047, 1.4442),
    "32": DepartmentInfo("32", "Gers", "Occitanie", 43.6464, 0.5867),
    "33": DepartmentInfo("33", "Gironde", "Nouvelle-Aquitaine", 44.8378, -0.5792),
    "34": DepartmentInfo("34", "Hérault", "Occitanie", 43.6108, 3.8767),
    "35": DepartmentInfo("35", "Ille-et-Vilaine", "Bretagne", 48.1173, -1.6778),
    "36": DepartmentInfo("36", "Indre", "Centre-Val de Loire", 46.8114, 1.6868),
    "37": DepartmentInfo("37", "Indre-et-Loire", "Centre-Val de Loire", 47.3941, 0.6848),
    "38": DepartmentInfo("38", "Isère", "Auvergne-Rhône-Alpes", 45.1885, 5.7245),
    "39": DepartmentInfo("39", "Jura", "Bourgogne-Franche-Comté", 46.6721, 5.5542),
    "40": DepartmentInfo("40", "Landes", "Nouvelle-Aquitaine", 43.8927, -0.5006),
    "41": DepartmentInfo("41", "Loir-et-Cher", "Centre-Val de Loire", 47.5861, 1.3359),
    "42": DepartmentInfo("42", "Loire", "Auvergne-Rhône-Alpes", 45.4397, 4.3872),
    "43": DepartmentInfo("43", "Haute-Loire", "Auvergne-Rhône-Alpes", 45.0428, 3.8829),
    "44": DepartmentInfo("44", "Loire-Atlantique", "Pays de la Loire", 47.2184, -1.5536),
    "45": DepartmentInfo("45", "Loiret", "Centre-Val de Loire", 47.9029, 1.9093),
    "46": DepartmentInfo("46", "Lot", "Occitanie", 44.4475, 1.4419),
    "47": DepartmentInfo("47", "Lot-et-Garonne", "Nouvelle-Aquitaine", 44.2031, 0.6164),
    "48": DepartmentInfo("48", "Lozère", "Occitanie", 44.5186, 3.5019),
    "49": DepartmentInfo("49", "Maine-et-Loire", "Pays de la Loire", 47.4784, -0.5632),
    "50": DepartmentInfo("50", "Manche", "Normandie", 49.1159, -1.0906),
    "51": DepartmentInfo("51", "Marne", "Grand Est", 48.9565, 4.3631),
    "52": DepartmentInfo("52", "Haute-Marne", "Grand Est", 48.1117, 5.1389),
    "53": DepartmentInfo("53", "Mayenne", "Pays de la Loire", 48.0785, -0.7670),
    "54": DepartmentInfo("54", "Meurthe-et-Moselle", "Grand Est", 48.6921, 6.1844),
    "55": DepartmentInfo("55", "Meuse", "Grand Est", 48.7734, 5.1620),
    "56": DepartmentInfo("56", "Morbihan", "Bretagne", 47.6582, -2.7608),
    "57": DepartmentInfo("57", "Moselle", "Grand Est", 49.1193, 6.1757),
    "58": DepartmentInfo("58", "Nièvre", "Bourgogne-Franche-Comté", 46.9909, 3.1628),
    "59": DepartmentInfo("59", "Nord", "Hauts-de-France", 50.6292, 3.0573),
    "60": DepartmentInfo("60", "Oise", "Hauts-de-France", 49.4295, 2.0807),
    "61": DepartmentInfo("61", "Orne", "Normandie", 48.4329, 0.0913),
    "62": DepartmentInfo("62", "Pas-de-Calais", "Hauts-de-France", 50.2910, 2.7775),
    "63": DepartmentInfo("63", "Puy-de-Dôme", "Auvergne-Rhône-Alpes", 45.7772, 3.0870),
    "64": DepartmentInfo("64", "Pyrénées-Atlantiques", "Nouvelle-Aquitaine", 43.2951, -0.3708),
    "65": DepartmentInfo("65", "Hautes-Pyrénées", "Occitanie", 43.2329, 0.0781),
    "66": DepartmentInfo("66", "Pyrénées-Orientales", "Occitanie", 42.6887, 2.8948),
    "67": DepartmentInfo("67", "Bas-Rhin", "Grand Est", 48.5734, 7.7521),
    "68": DepartmentInfo("68", "Haut-Rhin", "Grand Est", 48.0794, 7.3585),
    "69": DepartmentInfo("69", "Rhône", "Auvergne-Rhône-Alpes", 45.7640, 4.8357),
    "70": DepartmentInfo("70", "Haute-Saône", "Bourgogne-Franche-Comté", 47.6197, 6.1544),
    "71": DepartmentInfo("71", "Saône-et-Loire", "Bourgogne-Franche-Comté", 46.3069, 4.8287),
    "72": DepartmentInfo("72", "Sarthe", "Pays de la Loire", 48.0061, 0.1996),
    "73": DepartmentInfo("73", "Savoie", "Auvergne-Rhône-Alpes", 45.5646, 5.9178),
    "74": DepartmentInfo("74", "Haute-Savoie", "Auvergne-Rhône-Alpes", 45.8992, 6.1294),
    "75": DepartmentInfo("75", "Paris", "Île-de-France", 48.8566, 2.3522),
    "76": DepartmentInfo("76", "Seine-Maritime", "Normandie", 49.4432, 1.0999),
    "77": DepartmentInfo("77", "Seine-et-Marne", "Île-de-France", 48.5396, 2.6526),
    "78": DepartmentInfo("78", "Yvelines", "Île-de-France", 48.8049, 2.1204),
    "79": DepartmentInfo("79", "Deux-Sèvres", "Nouvelle-Aquitaine", 46.3237, -0.4649),
    "80": DepartmentInfo("80", "Somme", "Hauts-de-France", 49.8941, 2.2958),
    "81": DepartmentInfo("81", "Tarn", "Occitanie", 43.9289, 2.1480),
    "82": DepartmentInfo("82", "Tarn-et-Garonne", "Occitanie", 44.0221, 1.3530),
    "83": DepartmentInfo("83", "Var", "Provence-Alpes-Côte d'Azur", 43.1242, 5.9280),
    "84": DepartmentInfo("84", "Vaucluse", "Provence-Alpes-Côte d'Azur", 43.9493, 4.8055),
    "85": DepartmentInfo("85", "Vendée", "Pays de la Loire", 46.6705, -1.4264),
    "86": DepartmentInfo("86", "Vienne", "Nouvelle-Aquitaine", 46.5802, 0.3404),
    "87": DepartmentInfo("87", "Haute-Vienne", "Nouvelle-Aquitaine", 45.8336, 1.2611),
    "88": DepartmentInfo("88", "Vosges", "Grand Est", 48.1724, 6.4494),
    "89": DepartmentInfo("89", "Yonne", "Bourgogne-Franche-Comté", 47.7982, 3.5738),
    "90": DepartmentInfo("90", "Territoire de Belfort", "Bourgogne-Franche-Comté", 47.6380, 6.8628),
    "91": DepartmentInfo("91", "Essonne", "Île-de-France", 48.6298, 2.4417),
    "92": DepartmentInfo("92", "Hauts-de-Seine", "Île-de-France", 48.8919, 2.2067),
    "93": DepartmentInfo("93", "Seine-Saint-Denis", "Île-de-France", 48.9099, 2.4508),
    "94": DepartmentInfo("94", "Val-de-Marne", "Île-de-France", 48.7867, 2.4550),
    "95": DepartmentInfo("95", "Val-d'Oise", "Île-de-France", 49.0389, 2.0781),
    "971": DepartmentInfo("971", "Guadeloupe", "Outre-Mer", 16.2650, -61.5510),
    "972": DepartmentInfo("972", "Martinique", "Outre-Mer", 14.6415, -61.0242),
    "973": DepartmentInfo("973", "Guyane", "Outre-Mer", 4.9372, -52.3260),
    "974": DepartmentInfo("974", "La Réunion", "Outre-Mer", -20.8789, 55.4481),
    "975": DepartmentInfo("975", "Saint-Pierre-et-Miquelon", "Outre-Mer", 46.7778, -56.1778),
    "976": DepartmentInfo("976", "Mayotte", "Outre-Mer", -12.7806, 45.2278),
    "977": DepartmentInfo("977", "Saint-Barthélemy", "Outre-Mer", 17.9000, -62.8333),
    "978": DepartmentInfo("978", "Saint-Martin", "Outre-Mer", 18.0708, -63.0501),
    "980": DepartmentInfo("980", "Monaco", "Provence-Alpes-Côte d'Azur", 43.7384, 7.4246),
    "986": DepartmentInfo("986", "Wallis-et-Futuna", "Outre-Mer", -13.2816, -176.1745),
    "987": DepartmentInfo("987", "Polynésie française", "Outre-Mer", -17.5350, -149.5696),
    "988": DepartmentInfo("988", "Nouvelle-Calédonie", "Outre-Mer", -22.2758, 166.4580),
    "99": DepartmentInfo("99", "Étranger / Monaco", "Hors Métropole", 43.7384, 7.4246),
}

OVERSEAS_DEPT_CODES: frozenset[str] = frozenset(
    {"971", "972", "973", "974", "975", "976", "977", "978", "986", "987", "988"}
)

OVERSEAS_TERRITORIES: list[dict[str, Any]] = [
    {"code": "971", "name": "Guadeloupe", "lat": 16.25, "lng": -61.55, "zoom": 9.3},
    {"code": "972", "name": "Martinique", "lat": 14.64, "lng": -61.02, "zoom": 9.8},
    {"code": "973", "name": "Guyane", "lat": 4.10, "lng": -53.10, "zoom": 6.6},
    {"code": "974", "name": "La Réunion", "lat": -21.12, "lng": 55.53, "zoom": 9.4},
    {"code": "976", "name": "Mayotte", "lat": -12.82, "lng": 45.16, "zoom": 10.3},
    {"code": "978", "name": "Saint-Martin", "lat": 18.07, "lng": -63.05, "zoom": 11.2},
    {"code": "977", "name": "Saint-Barthélemy", "lat": 17.90, "lng": -62.83, "zoom": 11.8},
    {"code": "975", "name": "Saint-Pierre-et-Miquelon", "lat": 46.88, "lng": -56.25, "zoom": 10.0},
    {"code": "986", "name": "Wallis-et-Futuna", "lat": -13.28, "lng": -176.18, "zoom": 10.2},
    {"code": "987", "name": "Polynésie française", "lat": -17.65, "lng": -149.45, "zoom": 8.4},
    {"code": "988", "name": "Nouvelle-Calédonie", "lat": -21.30, "lng": 165.60, "zoom": 6.8},
]

LEAGUE_CODE_TO_REGION: dict[str, str] = {
    "LIAQ": "Nouvelle-Aquitaine",
    "LINA": "Nouvelle-Aquitaine",
    "LIPC": "Nouvelle-Aquitaine",
    "LIBOUR": "Bourgogne-Franche-Comté",
    "LIBFC": "Bourgogne-Franche-Comté",
    "LIBR": "Bretagne",
    "LIAB": "Bretagne",
    "LICA": "Provence-Alpes-Côte d'Azur",
    "LIPR": "Provence-Alpes-Côte d'Azur",
    "LICE": "Centre-Val de Loire",
    "LICVL": "Centre-Val de Loire",
    "LICO": "Corse",
    "LIFL": "Hauts-de-France",
    "LIIDF": "Île-de-France",
    "LILBNV": "Normandie",
    "LINO": "Normandie",
    "LILO": "Grand Est",
    "LIGE": "Grand Est",
    "LILR": "Occitanie",
    "LIMI": "Occitanie",
    "LIPL": "Pays de la Loire",
    "LIRA": "Auvergne-Rhône-Alpes",
    "LIGU": "Outre-Mer",
    "LIGY": "Outre-Mer",
    "LIIDN": "Outre-Mer",
    "LIMA": "Outre-Mer",
    "LIMART": "Outre-Mer",
    "LIMY": "Outre-Mer",
    "LINC": "Outre-Mer",
    "LIRE": "Outre-Mer",
    "LISPM": "Outre-Mer",
    "LITAH": "Outre-Mer",
    "LIWAFU": "Outre-Mer",
}


def normalize_department_code(dept: str | None) -> str | None:
    """Normalize a French department code (e.g. '4' -> '04', '2a' -> '2A')."""
    if not dept:
        return None
    cleaned = dept.strip().upper()
    if len(cleaned) == 1 and cleaned.isdigit():
        return f"0{cleaned}"
    return cleaned


def is_overseas_department(dept: str | None) -> bool:
    """Return True if the normalized department code is in French Outre-Mer (DROM/COM)."""
    norm = normalize_department_code(dept)
    return bool(norm and norm in OVERSEAS_DEPT_CODES)


def resolve_club_department(
    department: str | None,
    *,
    code_ffvb: str | None = None,
    city: str | None = None,
    postal_code: str | None = None,
) -> str | None:
    """Resolve accurate department code for a club, correcting truncated 97/98 and NC 980 codes."""
    norm = normalize_department_code(department)
    city_up = (city or "").strip().upper()

    if postal_code:
        pc = postal_code.strip()
        if pc[:3] in OVERSEAS_DEPT_CODES:
            return pc[:3]
        if pc.startswith("980") and "MONACO" in city_up:
            return "980"

    if code_ffvb:
        cf = code_ffvb.strip()
        if cf[:3] in OVERSEAS_DEPT_CODES:
            return cf[:3]
        if cf.startswith("980"):
            return "988"

    if norm in {"97", "98"}:
        return "988" if norm == "98" else norm
    if norm == "980" and "MONACO" not in city_up:
        return "988"
    return norm


def resolve_venue_department(
    addr_department: str | None,
    *,
    postal_code: str | None = None,
    city: str | None = None,
) -> str | None:
    """Resolve accurate department code for a venue, handling 3-digit overseas postal codes."""
    if postal_code:
        pc = postal_code.strip()
        if len(pc) >= 3 and pc[:3] in OVERSEAS_DEPT_CODES:
            return pc[:3]
        if pc.startswith("980"):
            city_up = (city or "").strip().upper()
            return "980" if "MONACO" in city_up else "988"
        if len(pc) >= 2 and pc[:2].isdigit():
            if pc[:2] == "20":
                return "2B" if pc.startswith(("202", "206")) else "2A"
            if pc[:2] not in {"97", "98"}:
                return pc[:2]
    norm = normalize_department_code(addr_department)
    if norm == "98":
        return "988"
    if norm == "980" and "MONACO" not in (city or "").upper():
        return "988"
    return norm


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in kilometers between two WGS84 points."""
    r = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlng / 2) ** 2
    return round(2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a)), 1)


def department_info(dept: str | None) -> DepartmentInfo | None:
    """Return reference metadata for a French department code."""
    norm = normalize_department_code(dept)
    if not norm:
        return None
    return FRENCH_DEPARTMENTS.get(norm)


def resolve_region(dept: str | None, league_code: str | None = None) -> str | None:
    """Resolve French administrative region from department code or FFVB league code."""
    info = department_info(dept)
    if info is not None:
        return info.region
    if league_code:
        return LEAGUE_CODE_TO_REGION.get(league_code.strip().upper())
    return None


def resolve_coordinates(
    *,
    latitude: float | None,
    longitude: float | None,
    department: str | None,
    city: str | None,
    seed_key: str,
) -> tuple[float | None, float | None, str]:
    """Return (lat, lng, precision_mode) with deterministic department-centroid fallback.

    When exact coordinates are unavailable (e.g. before ``spyke geocode run``),
    uses the department centroid with a small deterministic spiral offset seeded
    by ``city`` + ``seed_key`` so markers remain readable and clickable on the map.
    """
    if latitude is not None and longitude is not None:
        return (latitude, longitude, "exact")

    info = department_info(department)
    if info is None:
        return (None, None, "none")

    city_norm = (city or "").strip().upper()
    # Deterministic two-level spiral: city offset + club offset
    city_hash = hashlib.sha256(f"{info.code}:{city_norm}".encode()).digest()
    item_hash = hashlib.sha256(seed_key.encode()).digest()

    city_angle = (int.from_bytes(city_hash[:4], "big") / 2**32) * 2 * math.pi
    city_radius = (int.from_bytes(city_hash[4:8], "big") / 2**32) * 0.22 if city_norm else 0.08
    item_angle = (int.from_bytes(item_hash[:4], "big") / 2**32) * 2 * math.pi
    item_radius = 0.012 + (int.from_bytes(item_hash[4:8], "big") / 2**32) * 0.035

    lat = info.lat + city_radius * math.sin(city_angle) + item_radius * math.sin(item_angle)
    lng_scale = max(0.5, math.cos(math.radians(info.lat)))
    lng = info.lng + (city_radius * math.cos(city_angle) + item_radius * math.cos(item_angle)) / lng_scale
    return (round(lat, 5), round(lng, 5), "department_centroid")


_COLOR_MAP: dict[str, str] = {
    "NOIR": "#1A2233",
    "NOIRE": "#1A2233",
    "BLANC": "#F8FAFC",
    "BLANCHE": "#F8FAFC",
    "BLEU": "#1D4ED8",
    "BLEUE": "#1D4ED8",
    "MARINE": "#0F294A",
    "CIEL": "#38BDF8",
    "TURQUOISE": "#0D9488",
    "ROUGE": "#DC2626",
    "BORDEAUX": "#7F1D1D",
    "GRENAT": "#7F1D1D",
    "JAUNE": "#EAB308",
    "OR": "#D97706",
    "DORE": "#D97706",
    "VERT": "#15803D",
    "VERTE": "#15803D",
    "ORANGE": "#EA580C",
    "VIOLET": "#7C3AED",
    "VIOLETTE": "#7C3AED",
    "MAUVE": "#9333EA",
    "ROSE": "#EC4899",
    "FUCHSIA": "#DB2777",
    "GRIS": "#64748B",
    "GRISE": "#64748B",
    "ARGENT": "#94A3B8",
    "MARRON": "#78350F",
    "BEIGE": "#D6C5A3",
    "CORAIL": "#F97316",
    "AZUR": "#0284C7",
}

_RE_COLOR_SPLIT = re.compile(r"[\s/,-]+")


def parse_club_colors(raw_colors: list[str] | None) -> list[dict[str, str]]:
    """Parse FFVB club color labels into structured ``{label, hex}`` entries."""
    if not raw_colors:
        return []
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in raw_colors:
        for token in _RE_COLOR_SPLIT.split(entry.upper()):
            tok = token.strip()
            if not tok or tok in seen or tok in {"ET", "AND", "SUR"}:
                continue
            hex_code = _COLOR_MAP.get(tok)
            if hex_code:
                seen.add(tok)
                result.append({"label": tok.title(), "hex": hex_code})
    return result[:4]


def to_json_safe(value: Any) -> Any:
    """Recursively ensure values are JSON-serializable."""
    if isinstance(value, dict):
        mapping = cast(dict[Any, Any], value)
        return {str(k): to_json_safe(v) for k, v in mapping.items()}
    if isinstance(value, (list, tuple)):
        seq = cast(list[Any] | tuple[Any, ...], value)
        return [to_json_safe(v) for v in seq]
    return value
