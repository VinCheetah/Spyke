"""Exact FPDF 1.81 user-space layout specification for FFVB FDME match sheets.

All coordinates are in PDF bottom-left origin user-space points on an A4
landscape page (841.89 x 595.28 pt), matching the coordinates emitted directly
by FFVB's ``ffvolley_fdme.php`` FPDF 1.81 generator.
"""

from __future__ import annotations

from dataclasses import dataclass

PAGE_WIDTH: float = 841.89
PAGE_HEIGHT: float = 595.28

# Raw XObject compressed-stream MD5 digests for the 4 images embedded in FFVB FDMEs.
IMAGE_HASH_ROLES: dict[str, str] = {
    "cbfdb2ce4a29642fdadb6e075552e242": "LOGO",
    "dcf841d95c844347114c8a272c47dd2b": "ICON_A",
    "dd4f829fb24b597621e6c0ab6c2a2e5b": "ICON_B",
    "34907e5aa9dc9eb3c150003fa1cdfb56": "CIRCLE",
}

# Purely decorative template byte strings emitted in every FFVB FDME stream.
# Structural section anchors (LIBEROS, OFFICIELS, SIGNATURES, RESULTATS, etc.)
# are intentionally NOT in this set so extractors can use them as sequential
# boundaries even when rosters overflow vertically.
STATIC_DECORATIVE_BYTES: frozenset[bytes] = frozenset(
    {
        b"Ordre de Service",
        b"Formation de D\xe9part",
        b"Rempla\xe7ants",
        b"Joueur N\xb0",
        b"Score",
        b"Tours au service",
        b"S",
        b"T",
        b"I",
        b"II",
        b"III",
        b"IV",
        b"V",
        b"VI",
        b"DEMANDE NON FONDEE",
        b"EQU.A",
        b"EQU.B",
        b"A/B",
        b"Set",
        b"NOM Pr\xe9nom",
        b"Ligue",
        b"Licence",
        b"Signature",
        b"Capitaines",
        b"Equipe A",
        b"Equipe B",
        b"Dur\xe9e par Set",
        b"Capitaine",
        b"Entraineur",
    }
)

# Position column stride in FPDF points (7 mm = 19.8425 pt) across all set panels.
POSITION_COL_WIDTH: float = 19.8425

# Bounding boxes (x0, x1, y0, y1) of the static 1..25 / 1..15 vertical score ladders
# and 1..8 service-turn legends. Only pure-digit tokens strictly inside these
# boxes are skipped, guaranteeing zero collision with rosters, results, or scores.
STATIC_LADDER_BOXES: tuple[tuple[float, float, float, float], ...] = (
    # "Tours au service" legend 1..8 (left margin of Set 1 and Set 3 only; Set 5 starts at x=31.18)
    (77.0, 105.0, 430.0, 462.0),
    (77.0, 105.0, 336.0, 369.0),
    # Set 1 & Set 2 ladders (1..25)
    (246.5, 267.5, 440.0, 505.0),
    (402.5, 423.5, 440.0, 505.0),
    (581.0, 602.0, 440.0, 505.0),
    (737.0, 758.0, 440.0, 505.0),
    # Set 3 & Set 4 ladders (1..25)
    (246.5, 267.5, 346.0, 412.0),
    (402.5, 423.5, 346.0, 412.0),
    (581.0, 602.0, 346.0, 412.0),
    (737.0, 758.0, 346.0, 412.0),
    # Set 5 ladders (1..15)
    (148.5, 154.0, 268.0, 320.0),
    (283.5, 297.5, 268.0, 320.0),
    (450.5, 459.0, 268.0, 320.0),
)

# Roster column X coordinates.
ROSTER_X_SPLIT: float = 700.0
ROSTER_LEFT_CAPTAIN_X: float = 576.85
ROSTER_RIGHT_CAPTAIN_X: float = 704.41
ROSTER_LEFT_JERSEY_MAX_X: float = 586.0
ROSTER_LEFT_NAME_MAX_X: float = 675.0
ROSTER_RIGHT_JERSEY_MAX_X: float = 714.0
ROSTER_RIGHT_NAME_MAX_X: float = 803.0


@dataclass(frozen=True, slots=True)
class SetPanelGeometry:
    """FPDF user-space coordinates for one team panel inside a set block."""

    panel_x0: float
    grid_x0: float
    grid_x1: float
    header_x0: float
    header_x1: float
    timeout_x0: float
    timeout_x1: float
    icon_x: float
    icon_y: float
    header_y: float
    formation_y: float
    sub_player_y: float
    sub_circle_y: float
    sub_score1_y: float
    sub_score2_y: float
    srv_rows_y: tuple[float, float, float, float]
    timeout_rows_y: tuple[float, float]


def _make_standard_panel(panel_x0: float, y_shift: float, is_left_panel: bool) -> SetPanelGeometry:
    """Build exact geometry for a Set 1-4 left or right panel."""
    if is_left_panel:
        timeout_x0 = panel_x0 + 115.5
        timeout_x1 = panel_x0 + 152.5
        header_x1 = panel_x0 + 153.0
    else:
        timeout_x0 = panel_x0 + 115.5
        timeout_x1 = panel_x0 + 153.0
        header_x1 = panel_x0 + 153.0
    return SetPanelGeometry(
        panel_x0=panel_x0,
        grid_x0=panel_x0 - 4.0,
        grid_x1=panel_x0 + 116.5,
        header_x0=panel_x0 - 1.0,
        header_x1=header_x1,
        timeout_x0=timeout_x0,
        timeout_x1=timeout_x1,
        icon_x=panel_x0,
        icon_y=510.24 - y_shift,
        header_y=512.69 - y_shift,
        formation_y=492.85 - y_shift,
        sub_player_y=484.35 - y_shift,
        sub_circle_y=481.89 - y_shift,
        sub_score1_y=475.84 - y_shift,
        sub_score2_y=467.34 - y_shift,
        srv_rows_y=(
            458.83 - y_shift,
            450.33 - y_shift,
            441.83 - y_shift,
            433.32 - y_shift,
        ),
        timeout_rows_y=(
            441.83 - y_shift,
            433.32 - y_shift,
        ),
    )


def _make_set5_panel(panel_x0: float, timeout_x0: float, timeout_x1: float, header_x1: float) -> SetPanelGeometry:
    """Build exact geometry for one of the 3 panels of Set 5."""
    return SetPanelGeometry(
        panel_x0=panel_x0,
        grid_x0=panel_x0 - 4.0,
        grid_x1=panel_x0 + 116.5,
        header_x0=panel_x0 - 1.0,
        header_x1=header_x1,
        timeout_x0=timeout_x0,
        timeout_x1=timeout_x1,
        icon_x=panel_x0,
        icon_y=323.15,
        header_y=325.61,
        formation_y=305.76,
        sub_player_y=297.26,
        sub_circle_y=294.81,
        sub_score1_y=288.76,
        sub_score2_y=280.25,
        srv_rows_y=(271.75, 263.24, 254.74, 246.24),
        timeout_rows_y=(254.74, 246.24),
    )


# Exact panel geometries for Sets 1 to 4 (2 panels each) and Set 5 (3 panels).
SET_PANELS: dict[int, tuple[SetPanelGeometry, ...]] = {
    1: (
        _make_standard_panel(130.39, 0.0, is_left_panel=True),
        _make_standard_panel(286.30, 0.0, is_left_panel=False),
    ),
    2: (
        _make_standard_panel(464.88, 0.0, is_left_panel=True),
        _make_standard_panel(620.79, 0.0, is_left_panel=False),
    ),
    3: (
        _make_standard_panel(130.39, 93.54, is_left_panel=True),
        _make_standard_panel(286.30, 93.54, is_left_panel=False),
    ),
    4: (
        _make_standard_panel(464.88, 93.54, is_left_panel=True),
        _make_standard_panel(620.79, 93.54, is_left_panel=False),
    ),
    5: (
        _make_set5_panel(31.18, timeout_x0=146.5, timeout_x1=166.0, header_x1=166.0),
        _make_set5_panel(167.24, timeout_x0=283.0, timeout_x1=321.0, header_x1=321.0),
        _make_set5_panel(334.49, timeout_x0=450.0, timeout_x1=488.0, header_x1=488.0),
    ),
}
