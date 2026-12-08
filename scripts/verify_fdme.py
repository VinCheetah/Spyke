#!/usr/bin/env python3
"""Script interactif de vérification de lecture FDME et de reconstitution chronologique temps réel.

Exemples d'utilisation :
    uv run python scripts/verify_fdme.py
    uv run python scripts/verify_fdme.py SMAA010
    uv run python scripts/verify_fdme.py data/archive/fdme/2026-2027/PTRA69/SMA/SMAA010.pdf
    uv run python scripts/verify_fdme.py --filter 5sets --seed 42
    uv run python scripts/verify_fdme.py SMAA010 --check-only
"""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import threading
import webbrowser
from enum import StrEnum
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Annotated, Any, cast
from urllib.parse import parse_qs, urlparse

import pymupdf
import typer
from rich import box
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from spyke.application.statistics.verification import MatchReplay, VerificationCheck, build_match_replay
from spyke.config import settings
from spyke.infrastructure.ffvb.parsers.fdme import FdmeParser

app = typer.Typer(
    name="verify-fdme",
    help="Vérifier l'extraction complète d'une FDME avec reconstitution chronologique et stats temps réel.",
    add_completion=False,
)
console = Console()


class RandomFilter(StrEnum):
    """Filtres disponibles pour la sélection aléatoire d'une FDME."""

    PLAYED = "played"
    VALID = "valid"
    INVALID = "invalid"
    FIVE_SETS = "5sets"
    SUBS = "subs"
    FOUR_VS_FOUR = "4x4"
    ANY = "any"


def _discover_pdfs(archive_dir: Path) -> list[Path]:
    if not archive_dir.exists():
        return []
    return sorted(archive_dir.rglob("*.pdf"))


def _resolve_target(target: str | None, pdfs: list[Path]) -> Path | None:
    if not target:
        return None
    candidate = Path(target).expanduser()
    if candidate.is_file():
        return candidate.resolve()

    code_upper = target.strip().upper().removesuffix(".PDF")
    for p in pdfs:
        if p.stem.upper() == code_upper:
            return p.resolve()
    return None


def _matches_filter(path: Path, filter_mode: RandomFilter, parser: FdmeParser) -> bool:
    if filter_mode == RandomFilter.ANY:
        return True
    try:
        rec = parser.parse_file(path)
    except Exception:
        return False

    if not rec.played or rec.forfeit or not rec.sets:
        return False
    if filter_mode == RandomFilter.PLAYED:
        return True

    if filter_mode == RandomFilter.SUBS:
        return any(
            (s.left_team_data and s.left_team_data.replacements)
            or (s.right_team_data and s.right_team_data.replacements)
            for s in rec.sets
        )

    replay = build_match_replay(rec)
    an = replay.analysis_summary
    if filter_mode == RandomFilter.VALID:
        return bool(an.get("all_timelines_valid"))
    if filter_mode == RandomFilter.INVALID:
        return not bool(an.get("all_timelines_valid"))
    if filter_mode == RandomFilter.FIVE_SETS:
        return len(rec.sets) >= 5 and bool(an.get("all_timelines_valid"))
    if filter_mode == RandomFilter.FOUR_VS_FOUR:
        raw_sets = cast(list[dict[str, Any]], replay.fdme_summary.get("sets") or [])
        for s in raw_sets:
            left_td = cast(dict[str, Any], s.get("left_team_data") or {})
            form = cast(dict[str, Any], left_td.get("formation") or {})
            if 1 <= len(form) <= 4:
                return True
        return False
    return True


def _pick_random_pdf(
    pdfs: list[Path],
    filter_mode: RandomFilter,
    rng: random.Random,
    parser: FdmeParser,
    max_attempts: int = 250,
) -> Path:
    if not pdfs:
        raise FileNotFoundError("Aucun fichier PDF trouvé dans le répertoire d'archive.")
    if filter_mode == RandomFilter.ANY:
        return rng.choice(pdfs).resolve()

    indices = list(range(len(pdfs)))
    rng.shuffle(indices)
    for idx in indices[:max_attempts]:
        cand = pdfs[idx]
        if _matches_filter(cand, filter_mode, parser):
            return cand.resolve()
    return pdfs[indices[0]].resolve()


def _render_pdf_png(pdf_path: Path, dpi: int = 200) -> bytes:
    doc = pymupdf.open(str(pdf_path))
    try:
        page = doc[0]
        pix = page.get_pixmap(dpi=dpi, alpha=False)  # pyright: ignore[reportUnknownMemberType]
        return bytes(cast(bytes, pix.tobytes("png")))  # pyright: ignore[reportUnknownMemberType]
    finally:
        doc.close()


def _open_external_pdf(pdf_path: Path) -> None:
    if sys.platform == "win32":
        os.startfile(str(pdf_path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(pdf_path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.Popen(["xdg-open", str(pdf_path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _print_terminal_report(pdf_path: Path, replay: MatchReplay) -> None:
    fdme = replay.fdme_summary
    an = replay.analysis_summary
    home_team_d = cast(dict[str, Any], fdme.get("home_team") or {})
    away_team_d = cast(dict[str, Any], fdme.get("away_team") or {})
    home_name = str(home_team_d.get("team_name") or "Domicile")
    away_name = str(away_team_d.get("team_name") or "Extérieur")

    hdr = Table.grid(padding=(0, 2))
    hdr.add_column(style="bold cyan", justify="right")
    hdr.add_column()
    hdr.add_row("Fichier :", str(pdf_path))
    hdr.add_row("Match :", f"{fdme.get('code') or '—'} · {fdme.get('season') or '—'} · {fdme.get('date') or '—'}")
    hdr.add_row("Affiche :", f"{home_name} {an.get('home_sets')} - {an.get('away_sets')} {away_name}")
    hdr.add_row(
        "Timelines :",
        f"{an.get('timeline_valid_sets')}/{an.get('total_sets')} sets valides · {len(replay.events)} événements",
    )
    console.print(Panel(hdr, title="[bold cyan]Vérification FDME[/bold cyan]", box=box.ROUNDED))

    def _print_checks(title: str, checks: list[VerificationCheck]) -> None:
        tbl = Table(title=title, box=box.SIMPLE_HEAVY, expand=True)
        tbl.add_column("Catégorie", style="cyan")
        tbl.add_column("Contrôle")
        tbl.add_column("Statut", justify="center")
        tbl.add_column("Attendu", justify="right")
        tbl.add_column("Observé", justify="right")
        for c in checks:
            badge = (
                "[green]OK[/green]"
                if c.status == "ok"
                else ("[yellow]WARN[/yellow]" if c.status == "warn" else "[bold red]ERREUR[/bold red]")
            )
            tbl.add_row(escape(c.category), escape(c.name), badge, escape(c.expected), escape(c.actual))
        console.print(tbl)

    _print_checks("Contrôles de lecture intégrale FDME", replay.checks)
    _print_checks("Parité reconstitution chronologique vs MatchAnalyzer", replay.parity_checks)

    final_ev = replay.events[-1]
    mh = cast(dict[str, Any], final_ev.match_stats["home"])
    ma = cast(dict[str, Any], final_ev.match_stats["away"])
    stbl = Table(title="Statistiques finales vérifiées", box=box.SIMPLE_HEAVY, expand=True)
    stbl.add_column("Indicateur", style="bold cyan")
    stbl.add_column(escape(home_name), justify="right")
    stbl.add_column(escape(away_name), justify="right")
    stbl.add_row("Points marqués", str(mh["points"]), str(ma["points"]))
    stbl.add_row(
        "Break Points / Services (BP%)",
        f"{mh['break_points']} / {mh['serves_attempted']} ({mh['break_point_pct']}%)",
        f"{ma['break_points']} / {ma['serves_attempted']} ({ma['break_point_pct']}%)",
    )
    stbl.add_row(
        "Side-Out Rally% / FBSO%",
        f"{mh['sideout_rally_pct']}% / {mh['immediate_sideout_pct']}%",
        f"{ma['sideout_rally_pct']}% / {ma['immediate_sideout_pct']}%",
    )
    stbl.add_row(
        "Série max (services)",
        f"{mh['max_service_run']} (BP +{mh.get('max_bp_run', 0)})",
        f"{ma['max_service_run']} (BP +{ma.get('max_bp_run', 0)})",
    )
    stbl.add_row(
        "Temps-morts (eff./pris)",
        f"{mh['timeouts_effective']}/{mh['timeouts_called']}",
        f"{ma['timeouts_effective']}/{ma['timeouts_called']}",
    )
    stbl.add_row(
        "Remplacements (fermés/tot.)",
        f"{mh['substitutions_closed']}/{mh['substitutions_made']}",
        f"{ma['substitutions_closed']}/{ma['substitutions_made']}",
    )
    console.print(stbl)


_HTML_PAGE = r"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Spyke — Vérification FDME &amp; Reconstitution Chronologique</title>
<style>
  :root {
    --bg: #0f172a; --surface: #1e293b; --surface2: #273549; --border: #334155;
    --text: #f1f5f9; --muted: #94a3b8; --accent: #38bdf8;
    --home: #60a5fa; --home-bg: rgba(59, 130, 246, 0.16);
    --away: #fb7185; --away-bg: rgba(244, 63, 94, 0.16);
    --ok: #34d399; --warn: #fbbf24; --err: #f87171;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; font-family: Inter, system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
    background: var(--bg); color: var(--text); height: 100vh;
    display: flex; flex-direction: column; overflow: hidden; font-size: 13px;
  }
  header {
    display: flex; align-items: center; gap: 10px; padding: 8px 14px;
    background: #0b1120; border-bottom: 1px solid var(--border); flex-wrap: wrap;
  }
  .brand { font-weight: 700; font-size: 15px; color: var(--accent); letter-spacing: 0.3px; margin-right: 6px; }
  .control-group { display: flex; align-items: center; gap: 6px; position: relative; }
  input, select, button {
    background: var(--surface); color: var(--text); border: 1px solid var(--border);
    border-radius: 6px; padding: 5px 10px; font-size: 12.5px; font-family: inherit;
  }
  button { cursor: pointer; font-weight: 500; transition: background 0.12s, border-color 0.12s; }
  button:hover:not(:disabled) { background: var(--surface2); border-color: #475569; }
  button:disabled { opacity: 0.45; cursor: not-allowed; }
  button.primary { background: #0284c7; border-color: #0ea5e9; color: #fff; }
  button.primary:hover:not(:disabled) { background: #0369a1; }
  button.active { background: #0369a1; border-color: var(--accent); color: #fff; }
  .badge {
    display: inline-flex; align-items: center; gap: 4px; padding: 3px 8px;
    border-radius: 999px; font-size: 11.5px; font-weight: 600; border: 1px solid transparent;
  }
  .badge.ok { background: rgba(16, 185, 129, 0.15); color: var(--ok); border-color: rgba(16, 185, 129, 0.35); }
  .badge.warn { background: rgba(245, 158, 11, 0.15); color: var(--warn); border-color: rgba(245, 158, 11, 0.35); }
  .badge.err { background: rgba(239, 68, 68, 0.15); color: var(--err); border-color: rgba(239, 68, 68, 0.35); }
  .badge.info { background: rgba(56, 189, 248, 0.12); color: var(--accent); border-color: rgba(56, 189, 248, 0.3); }

  .search-dropdown {
    position: absolute; top: 100%; left: 0; width: 380px; max-height: 280px; overflow-y: auto;
    background: var(--surface); border: 1px solid var(--border); border-radius: 8px; z-index: 100;
    box-shadow: 0 12px 30px rgba(0,0,0,0.45); display: none;
  }
  .search-item { padding: 7px 10px; cursor: pointer; border-bottom: 1px solid rgba(51,65,85,0.5); font-size: 12px; }
  .search-item:hover { background: var(--surface2); }
  .search-item small { color: var(--muted); display: block; font-size: 10.5px; }

  .workspace { display: flex; flex: 1; min-height: 0; overflow: hidden; }
  .pane-left {
    width: 47%; min-width: 280px; display: flex; flex-direction: column;
    background: #0a0f1d; border-right: 1px solid var(--border);
  }
  .resizer { width: 5px; cursor: col-resize; background: #1e293b; transition: background 0.15s; }
  .resizer:hover, .resizer.dragging { background: var(--accent); }
  .pane-right { flex: 1; min-width: 360px; display: flex; flex-direction: column; overflow: hidden; }
  .pane-toolbar {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    padding: 6px 10px; background: var(--surface); border-bottom: 1px solid var(--border); flex-wrap: wrap;
  }
  .pdf-container {
    flex: 1; overflow: auto; display: flex; justify-content: center;
    align-items: flex-start; padding: 10px; background: #111827;
  }
  .pdf-container iframe { width: 100%; height: 100%; border: none; border-radius: 4px; background: #fff; }
  .pdf-container img {
    box-shadow: 0 8px 28px rgba(0,0,0,0.55); border-radius: 4px; background: #fff; transform-origin: top center;
  }
  .tabs { display: flex; background: #0b1120; border-bottom: 1px solid var(--border); padding: 0 12px; gap: 4px; }
  .tab-btn {
    background: transparent; border: none; border-bottom: 2px solid transparent;
    border-radius: 0; padding: 9px 14px; color: var(--muted); font-weight: 600;
  }
  .tab-btn.active { background: transparent; color: var(--accent); border-bottom-color: var(--accent); }
  .tab-content { flex: 1; overflow-y: auto; padding: 12px 14px 28px; display: none; }
  .tab-content.active { display: block; }

  .card {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 10px; padding: 11px 13px; margin-bottom: 12px;
  }
  .card h3 {
    margin: 0 0 8px; font-size: 13px; color: var(--accent);
    display: flex; align-items: center; justify-content: space-between;
  }

  .scoreboard {
    display: grid; grid-template-columns: 1fr auto 1fr; align-items: center; gap: 10px; text-align: center;
  }
  .team-box { padding: 8px 10px; border-radius: 8px; border: 1px solid var(--border); }
  .team-box.home { background: var(--home-bg); border-color: rgba(96, 165, 250, 0.35); }
  .team-box.away { background: var(--away-bg); border-color: rgba(251, 113, 133, 0.35); }
  .team-box.serving { box-shadow: 0 0 0 2px var(--warn); }
  .team-name { font-weight: 700; font-size: 14px; }
  .team-sub { font-size: 11px; color: var(--muted); margin-top: 2px; }
  .score-center { display: flex; flex-direction: column; align-items: center; gap: 3px; }
  .score-big { font-size: 26px; font-weight: 800; letter-spacing: 1px; font-variant-numeric: tabular-nums; }
  .sets-pill { font-size: 12px; font-weight: 700; color: var(--accent); }
  .event-banner {
    margin-top: 10px; padding: 8px 11px; border-radius: 8px; background: #0f172a;
    border-left: 4px solid var(--accent); display: flex; justify-content: space-between;
    align-items: center; gap: 10px; flex-wrap: wrap;
  }
  .event-banner.RALLY_BREAK_POINT { border-left-color: var(--ok); }
  .event-banner.RALLY_SIDEOUT { border-left-color: var(--accent); }
  .event-banner.TIMEOUT { border-left-color: var(--warn); }
  .event-banner.SUBSTITUTION { border-left-color: #c084fc; }
  .event-banner.SANCTION, .event-banner.SET_INVALID { border-left-color: var(--err); }

  .playback-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-bottom: 8px; }
  .slider-row { display: flex; align-items: center; gap: 10px; }
  .slider-row input[type=range] { flex: 1; padding: 0; accent-color: var(--accent); }

  .courts-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
  .court-box { background: #0f172a; border: 1px solid var(--border); border-radius: 8px; padding: 8px; }
  .court-title {
    font-size: 11.5px; font-weight: 700; margin-bottom: 6px;
    display: flex; justify-content: space-between;
  }
  .court-zones { display: grid; grid-template-columns: repeat(3, 1fr); gap: 5px; }
  .court-zones.size4 { grid-template-columns: repeat(2, 1fr); }
  .zone-cell {
    background: var(--surface); border: 1px solid var(--border); border-radius: 6px;
    padding: 5px 6px; text-align: center; min-height: 46px;
    display: flex; flex-direction: column; justify-content: center;
  }
  .zone-cell.server { border-color: var(--warn); background: rgba(251, 191, 36, 0.14); }
  .zone-cell.subbed { border-color: #c084fc; }
  .zone-num { font-size: 10px; color: var(--muted); }
  .zone-jersey { font-weight: 800; font-size: 13px; }
  .zone-name { font-size: 10px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

  table { width: 100%; border-collapse: collapse; font-size: 12px; font-variant-numeric: tabular-nums; }
  th, td { padding: 5px 7px; border-bottom: 1px solid rgba(51, 65, 85, 0.7); text-align: left; }
  th {
    color: var(--muted); font-weight: 600; font-size: 11px;
    background: rgba(15, 23, 42, 0.55); position: sticky; top: 0;
  }
  td.num, th.num { text-align: right; }
  tr:hover td { background: rgba(255,255,255,0.03); }

  .two-col { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
  @media (max-width: 1200px) { .two-col, .courts-grid { grid-template-columns: 1fr; } }

  .log-list {
    max-height: 270px; overflow-y: auto; border: 1px solid var(--border);
    border-radius: 8px; background: #0f172a;
  }
  .log-item {
    display: grid; grid-template-columns: 38px 46px 56px 1fr; gap: 8px;
    padding: 5px 9px; border-bottom: 1px solid rgba(51,65,85,0.45);
    cursor: pointer; align-items: center; font-size: 12px;
  }
  .log-item:hover { background: var(--surface); }
  .log-item.current { background: rgba(56, 189, 248, 0.2); outline: 1px solid var(--accent); }
  .log-item .sc { font-weight: 700; text-align: center; font-variant-numeric: tabular-nums; }

  .kv-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(210px, 1fr)); gap: 6px 12px; }
  .kv-item { background: #0f172a; padding: 6px 9px; border-radius: 6px; border: 1px solid rgba(51,65,85,0.6); }
  .kv-item label { display: block; font-size: 10.5px; color: var(--muted); }
  .kv-item span { font-weight: 600; word-break: break-word; }

  .services-matrix th, .services-matrix td { text-align: center; border: 1px solid var(--border); padding: 4px 6px; }
  svg.chart {
    width: 100%; height: 150px; background: #0f172a;
    border-radius: 8px; border: 1px solid var(--border);
  }
  .muted { color: var(--muted); }
  .home-txt { color: var(--home); }
  .away-txt { color: var(--away); }
  .pill-btn { padding: 3px 8px; font-size: 11.5px; }
</style>
</head>
<body>
<header>
  <span class="brand">🏐 Spyke · Vérif FDME</span>
  <div class="control-group">
    <input
      id="searchInput" type="text" autocomplete="off" style="width: 240px;"
      placeholder="Code match (ex: SMAA010) ou chemin PDF..."
    />
    <button id="loadBtn" class="primary">Charger</button>
    <div id="searchDropdown" class="search-dropdown"></div>
  </div>
  <div class="control-group">
    <select id="randomFilter" title="Filtre tirage aléatoire">
      <option value="played">Aléatoire : Match joué</option>
      <option value="valid">Aléatoire : 100% valide</option>
      <option value="5sets">Aléatoire : 5 sets (Tie-break)</option>
      <option value="subs">Aléatoire : Avec remplacements</option>
      <option value="4x4">Aléatoire : Format 4x4</option>
      <option value="invalid">Aléatoire : Timeline invalide</option>
      <option value="any">Aléatoire : Tout PDF</option>
    </select>
    <button id="randomBtn">🎲 Aléatoire</button>
    <button id="reparseBtn" title="Relire le PDF actuel">↻ Re-parser</button>
  </div>
  <div id="headerBadges" style="margin-left:auto; display:flex; gap:6px; flex-wrap:wrap;"></div>
</header>

<div class="workspace">
  <section class="pane-left" id="paneLeft">
    <div class="pane-toolbar">
      <div style="display:flex; gap:5px; align-items:center;">
        <button id="viewImgBtn" class="pill-btn active">Image HD</button>
        <button id="viewPdfBtn" class="pill-btn">PDF Natif</button>
        <span id="zoomControls" style="display:inline-flex; gap:4px; align-items:center; margin-left:6px;">
          <button id="zoomOutBtn" class="pill-btn">−</button>
          <span id="zoomLabel" style="min-width:42px; text-align:center; font-size:11.5px;">100%</span>
          <button id="zoomInBtn" class="pill-btn">+</button>
          <button id="zoomFitBtn" class="pill-btn">Ajuster</button>
        </span>
      </div>
      <div style="display:flex; gap:6px; align-items:center;">
        <span
          id="filePathLabel" class="muted"
          style="font-size:11px; max-width:250px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;"
        ></span>
        <button id="openExtBtn" class="pill-btn">Ouvrir PDF externe ↗</button>
      </div>
    </div>
    <div class="pdf-container" id="pdfContainer"></div>
  </section>

  <div class="resizer" id="resizer"></div>

  <section class="pane-right">
    <div class="tabs">
      <button class="tab-btn active" data-tab="replayTab">⏱️ Reconstitution &amp; Stats Temps Réel</button>
      <button class="tab-btn" data-tab="auditTab">🔍 Lecture Intégrale FDME &amp; Audit</button>
    </div>

    <div id="replayTab" class="tab-content active">
      <div class="card">
        <div class="playback-row">
          <button id="btnStart" title="Début (Home)">⏮</button>
          <button id="btnPrevTurn" title="Tour précédent (Shift+←)">⏪</button>
          <button id="btnPrev" title="Étape précédente (←)">◀</button>
          <button id="btnPlay" class="primary" title="Lecture / Pause (Espace)">▶ Lecture</button>
          <button id="btnNext" title="Étape suivante (→)">▶</button>
          <button id="btnNextTurn" title="Tour suivant (Shift+→)">⏩</button>
          <button id="btnEnd" title="Fin du match (End)">⏭</button>
          <select id="speedSelect" title="Vitesse de lecture">
            <option value="1200">0.5x</option>
            <option value="650" selected>1x</option>
            <option value="320">2x</option>
            <option value="140">5x</option>
            <option value="50">10x</option>
          </select>
          <div id="setJumpBtns" style="display:flex; gap:4px; margin-left:auto; flex-wrap:wrap;"></div>
        </div>
        <div class="slider-row">
          <input id="stepSlider" type="range" min="0" max="0" value="0" />
          <span
            id="stepCounter" class="muted"
            style="min-width:90px; text-align:right; font-variant-numeric:tabular-nums;"
          >0 / 0</span>
        </div>
      </div>

      <div class="card" id="scoreboardCard"></div>

      <div class="card">
        <h3>
          <span>Positions sur le terrain (temps réel)</span>
          <span class="muted" style="font-weight:400; font-size:11px;">Zone I = Serveur · ⇄ = Entré en jeu</span>
        </h3>
        <div class="courts-grid" id="courtsGrid"></div>
      </div>

      <div class="card">
        <h3>
          <span>Évolution du score (Set en cours)</span>
          <span class="muted" style="font-weight:400; font-size:11px;">
            T = Temps-mort · ⇄ = Remplacement · S = Sanction
          </span>
        </h3>
        <svg id="scoreChart" class="chart" viewBox="0 0 640 150" preserveAspectRatio="none"></svg>
      </div>

      <div class="card">
        <h3>
          <span>Statistiques calculées en temps réel</span>
          <span style="display:flex; gap:5px;">
            <button id="scopeSetBtn" class="pill-btn active">Set en cours</button>
            <button id="scopeMatchBtn" class="pill-btn">Cumul Match</button>
          </span>
        </h3>
        <div id="teamStatsTable"></div>
        <div style="margin-top:12px;" id="rotationStatsTable"></div>
      </div>

      <div class="card">
        <h3>
          <span>Statistiques individuelles des joueurs (temps réel)</span>
          <span style="display:flex; gap:4px;">
            <button class="pill-btn player-filter active" data-side="ALL">Tous</button>
            <button class="pill-btn player-filter" data-side="HOME">Domicile</button>
            <button class="pill-btn player-filter" data-side="AWAY">Extérieur</button>
          </span>
        </h3>
        <div style="max-height:290px; overflow:auto;" id="playerStatsTable"></div>
      </div>

      <div class="card">
        <h3>
          <span>Déroulé chronologique (Play-by-Play)</span>
          <span style="display:flex; gap:4px;">
            <button class="pill-btn log-filter active" data-log="ALL">Tout</button>
            <button class="pill-btn log-filter" data-log="TAC">TM / Rempl. / Sanct.</button>
            <button class="pill-btn log-filter" data-log="SETS">Sets</button>
          </span>
        </h3>
        <div class="log-list" id="playByPlayLog"></div>
      </div>
    </div>

    <div id="auditTab" class="tab-content">
      <div class="card">
        <h3><span>Contrôles automatisés (Lecture intégrale &amp; Parité Stats)</span></h3>
        <div id="checksTable"></div>
      </div>
      <div class="card">
        <h3><span>En-tête, Résultats &amp; Officiels</span></h3>
        <div id="headerMetaGrid" class="kv-grid"></div>
        <div style="margin-top:10px;" id="refereesTable"></div>
        <div style="margin-top:10px;" id="sanctionsRemarksBox"></div>
      </div>
      <div class="card">
        <h3><span>Effectifs extraits (Joueurs, Capitaines, Libéros, Coachs)</span></h3>
        <div class="two-col" id="rostersBox"></div>
      </div>
      <div class="card">
        <h3><span>Détail brut extrait par Set (Formations, Grille des Services, Remplacements, Temps-morts)</span></h3>
        <div id="rawSetsBox"></div>
      </div>
      <div class="card">
        <details>
          <summary style="cursor:pointer; font-weight:600; color:var(--accent);">
            JSON complet (FdmeRecord + MatchAnalysis)
          </summary>
          <pre
            id="rawJsonBox"
            style="max-height:380px; overflow:auto; font-size:11px;
                   background:#0f172a; padding:10px; border-radius:6px;"
          ></pre>
        </details>
      </div>
    </div>
  </section>
</div>

<script>
const STATE = {
  data: null, filePath: null, idx: 0, playing: false, timer: null,
  pdfMode: "img", zoom: 1.0, statsScope: "set", playerSideFilter: "ALL", logFilter: "ALL",
};

function esc(v) {
  if (v === null || v === undefined) return "—";
  return String(v)
    .replaceAll("&", "&amp;").replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;").replaceAll('"', "&quot;");
}

function fmtPct(v) {
  return v === null || v === undefined ? "—" : `${Number(v).toFixed(1)}%`;
}

async function fetchJson(url, opts) {
  const res = await fetch(url, opts);
  const payload = await res.json();
  if (!res.ok) throw new Error(payload.error || `HTTP ${res.status}`);
  return payload;
}

function renderPdfPane() {
  const container = document.getElementById("pdfContainer");
  document.getElementById("filePathLabel").textContent = STATE.filePath || "";
  document.getElementById("filePathLabel").title = STATE.filePath || "";
  const zc = document.getElementById("zoomControls");
  if (!STATE.filePath) { container.innerHTML = ""; return; }
  const q = `path=${encodeURIComponent(STATE.filePath)}`;
  if (STATE.pdfMode === "pdf") {
    zc.style.display = "none";
    container.innerHTML = `<iframe src="/api/pdf?${q}#view=FitH"></iframe>`;
  } else {
    zc.style.display = "inline-flex";
    const pct = Math.round(STATE.zoom * 100);
    document.getElementById("zoomLabel").textContent = `${pct}%`;
    const ws = STATE.zoom === 1.0 ? "width:100%; height:auto;" : `width:${pct}%; max-width:none; height:auto;`;
    container.innerHTML = `<img src="/api/pdf-image?${q}&dpi=200" style="${ws}" alt="FDME PDF" />`;
  }
}

function setData(payload) {
  stopPlay();
  STATE.data = payload;
  STATE.filePath = payload.file_path;
  STATE.idx = payload.events.length ? payload.events.length - 1 : 0;
  document.getElementById("searchInput").value = payload.fdme.code || payload.file_name || "";
  renderPdfPane();
  renderHeaderBadges();
  renderSetJumpButtons();
  renderAuditTab();
  renderAtStep(STATE.idx);
}

function renderHeaderBadges() {
  const d = STATE.data;
  const allChecks = [...d.checks, ...d.parity_checks];
  const errs = allChecks.filter(c => c.status === "error").length;
  const warns = allChecks.filter(c => c.status === "warn").length;
  const okCount = allChecks.filter(c => c.status === "ok").length;
  const an = d.analysis;
  const badges = [];
  if (errs > 0) {
    badges.push(`<span class="badge err">✗ ${errs} erreur(s)</span>`);
  } else if (warns > 0) {
    badges.push(`<span class="badge warn">⚠ ${okCount}/${allChecks.length} OK (${warns} warn)</span>`);
  } else {
    badges.push(`<span class="badge ok">✓ ${okCount}/${allChecks.length} contrôles OK</span>`);
  }
  const tlOk = an.timeline_valid_sets === an.total_sets && an.total_sets > 0;
  const tlCls = tlOk ? "ok" : "warn";
  badges.push(`<span class="badge ${tlCls}">Timelines ${an.timeline_valid_sets}/${an.total_sets}</span>`);
  const scoreLbl = d.fdme.score_final || (d.fdme.played ? "—" : "Non joué");
  badges.push(`<span class="badge info">${esc(d.fdme.code)} · ${esc(scoreLbl)}</span>`);
  document.getElementById("headerBadges").innerHTML = badges.join("");
}

function renderSetJumpButtons() {
  const evs = STATE.data.events;
  const setStarts = new Map();
  evs.forEach((ev, i) => {
    if ((ev.kind === "SET_START" || ev.kind === "SET_INVALID") && !setStarts.has(ev.set_number)) {
      setStarts.set(ev.set_number, i);
    }
  });
  let html = `<button class="pill-btn" onclick="jumpTo(0)">Début</button>`;
  for (const [sNum, idx] of setStarts.entries()) {
    html += `<button class="pill-btn" onclick="jumpTo(${idx})">S${sNum}</button>`;
  }
  html += `<button class="pill-btn" onclick="jumpTo(${evs.length - 1})">Fin</button>`;
  document.getElementById("setJumpBtns").innerHTML = html;
}

function jumpTo(i) {
  if (!STATE.data) return;
  const max = STATE.data.events.length - 1;
  STATE.idx = Math.max(0, Math.min(max, i));
  renderAtStep(STATE.idx);
}

function renderAtStep(i) {
  const evs = STATE.data.events;
  const ev = evs[i];
  const slider = document.getElementById("stepSlider");
  slider.max = Math.max(0, evs.length - 1);
  slider.value = i;
  document.getElementById("stepCounter").textContent = `${i + 1} / ${evs.length}`;
  renderScoreboard(ev);
  renderCourts(ev);
  renderScoreChart(ev);
  renderStatsTables(ev);
  renderPlayerStats(ev);
  renderPlayByPlay(ev);
}

function renderScoreboard(ev) {
  const f = STATE.data.fdme;
  const ht = f.home_team || {};
  const at = f.away_team || {};
  const hName = ht.team_name || "Domicile";
  const aName = at.team_name || "Extérieur";
  const hSrv = ev.serving_side === "HOME";
  const aSrv = ev.serving_side === "AWAY";
  const srvTxt = `<strong>#${esc(ev.server_jersey || "?")} ${esc(ev.server_name || "")}</strong>`;
  const srvBadge = ev.serving_side
    ? `🏐 Service : ${srvTxt} (P${ev.rotation_pos || "?"}) · Série : <strong>${ev.current_run}</strong>`
    : (ev.set_number > 0 ? `Set ${ev.set_number}` : "Avant match");

  const setTxt = ev.set_number ? `· Set ${ev.set_number}` : "";
  document.getElementById("scoreboardCard").innerHTML = `
    <div class="scoreboard">
      <div class="team-box home ${hSrv ? "serving" : ""}">
        <div class="team-name home-txt">${esc(hName)}</div>
        <div class="team-sub">Domicile · Équipe ${ht.is_A_team ? "A" : "B"} ${hSrv ? "· 🏐 AU SERVICE" : ""}</div>
      </div>
      <div class="score-center">
        <div class="sets-pill">Sets ${ev.home_sets} – ${ev.away_sets} ${setTxt}</div>
        <div class="score-big">
          <span class="home-txt">${ev.home_score}</span> – <span class="away-txt">${ev.away_score}</span>
        </div>
        <div class="muted" style="font-size:11px;">${srvBadge}</div>
      </div>
      <div class="team-box away ${aSrv ? "serving" : ""}">
        <div class="team-name away-txt">${esc(aName)}</div>
        <div class="team-sub">Extérieur · Équipe ${at.is_A_team ? "A" : "B"} ${aSrv ? "· 🏐 AU SERVICE" : ""}</div>
      </div>
    </div>
    <div class="event-banner ${esc(ev.kind)}">
      <div>
        <strong>${esc(ev.title)}</strong>
        <div class="muted" style="font-size:11.5px; margin-top:2px;">${esc(ev.description)}</div>
      </div>
      <span class="badge info">${esc(ev.kind)}</span>
    </div>
  `;
}

function renderCourts(ev) {
  const f = STATE.data.fdme;
  const hName = (f.home_team || {}).team_name || "Domicile";
  const aName = (f.away_team || {}).team_name || "Extérieur";
  const rotSize = ev.rotation_size || 6;

  function renderOneCourt(courtMap, side, teamName, isServingSide) {
    const order = rotSize === 4 ? [4, 2, 3, 1] : [4, 3, 2, 5, 6, 1];
    const roman = {1: "I (Srv)", 2: "II", 3: "III", 4: "IV", 5: "V", 6: "VI"};
    const cells = order.map(z => {
      const cell = courtMap[String(z)] || {};
      const isSrv = isServingSide && z === 1;
      const isSub = Boolean(cell.is_sub);
      const cls = `zone-cell ${isSrv ? "server" : ""} ${isSub ? "subbed" : ""}`;
      const subTag = isSub ? `<span title="Remplace #${esc(cell.starter_jersey)}">⇄</span>` : "";
      return `<div class="${cls}">
        <div class="zone-num">${roman[z] || z} ${isSrv ? "🏐" : ""} ${subTag}</div>
        <div class="zone-jersey">#${esc(cell.jersey || "—")}</div>
        <div class="zone-name" title="${esc(cell.name || "")}">${esc(cell.name || "")}</div>
      </div>`;
    }).join("");
    const roleTxt = isServingSide ? "Au service" : (ev.serving_side ? "En réception" : "");
    return `<div class="court-box">
      <div class="court-title">
        <span class="${side === "HOME" ? "home-txt" : "away-txt"}">${esc(teamName)}</span>
        <span class="muted">${roleTxt}</span>
      </div>
      <div class="court-zones ${rotSize === 4 ? "size4" : ""}">${cells}</div>
    </div>`;
  }

  document.getElementById("courtsGrid").innerHTML =
    renderOneCourt(ev.home_court || {}, "HOME", hName, ev.serving_side === "HOME") +
    renderOneCourt(ev.away_court || {}, "AWAY", aName, ev.serving_side === "AWAY");
}

function renderScoreChart(ev) {
  const svg = document.getElementById("scoreChart");
  const evs = STATE.data.events;
  const setNum = ev.set_number;
  const setEvs = evs.filter(e => e.set_number === setNum && e.index <= ev.index && e.kind !== "MATCH_START");
  if (setEvs.length < 2) {
    svg.innerHTML = `<text x="320" y="78" fill="#94a3b8" text-anchor="middle" font-size="12">` +
      `Avancez dans un set valide pour voir la courbe du score en temps réel</text>`;
    return;
  }
  const allSetEvs = evs.filter(e => e.set_number === setNum && e.kind !== "MATCH_START");
  const maxPts = Math.max(25, ...allSetEvs.map(e => Math.max(e.home_score, e.away_score)));
  const maxN = Math.max(2, allSetEvs.length - 1);
  const W = 640, H = 150, padL = 28, padR = 12, padT = 12, padB = 20;
  const xOf = (k) => padL + (k / maxN) * (W - padL - padR);
  const yOf = (p) => H - padB - (p / maxPts) * (H - padT - padB);

  let pathH = "", pathA = "", markers = "";
  setEvs.forEach((e, k) => {
    const x = xOf(k).toFixed(1);
    const yh = yOf(e.home_score).toFixed(1);
    const ya = yOf(e.away_score).toFixed(1);
    pathH += (k === 0 ? "M" : "L") + `${x},${yh} `;
    pathA += (k === 0 ? "M" : "L") + `${x},${ya} `;
    const cy = e.side === "HOME" ? yh : ya;
    if (e.kind === "TIMEOUT") {
      markers += `<circle cx="${x}" cy="${cy}" r="4.5" fill="#fbbf24" stroke="#0f172a" stroke-width="1">` +
        `<title>${esc(e.title)}</title></circle>`;
    } else if (e.kind === "SUBSTITUTION") {
      markers += `<rect x="${x - 3}" y="${Number(cy) - 3}" width="6" height="6" fill="#c084fc">` +
        `<title>${esc(e.title)}</title></rect>`;
    } else if (e.kind === "SANCTION") {
      markers += `<circle cx="${x}" cy="${cy}" r="4.5" fill="#f87171"><title>${esc(e.title)}</title></circle>`;
    }
  });
  const gridLines = [0, 5, 10, 15, 20, 25].filter(v => v <= maxPts).map(v => {
    const y = yOf(v).toFixed(1);
    return `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="#1e293b" stroke-width="1"/>` +
      `<text x="${padL - 4}" y="${Number(y) + 3}" fill="#64748b" font-size="9" text-anchor="end">${v}</text>`;
  }).join("");

  svg.innerHTML = `${gridLines}
    <path d="${pathH}" fill="none" stroke="#60a5fa" stroke-width="2.2"/>
    <path d="${pathA}" fill="none" stroke="#fb7185" stroke-width="2.2"/>
    ${markers}`;
}

function renderStatsTables(ev) {
  const f = STATE.data.fdme;
  const hName = (f.home_team || {}).team_name || "Domicile";
  const aName = (f.away_team || {}).team_name || "Extérieur";
  const scopeObj = STATE.statsScope === "set" ? ev.set_stats : ev.match_stats;
  const h = scopeObj.home || {};
  const a = scopeObj.away || {};
  const label = STATE.statsScope === "set" ? `Set ${ev.set_number || "—"}` : "Cumul Match";

  const hRuns = `${h.runs_3_plus ?? 0} / ${h.runs_5_plus ?? 0} / ${h.zero_point_turns ?? 0}`;
  const aRuns = `${a.runs_3_plus ?? 0} / ${a.runs_5_plus ?? 0} / ${a.zero_point_turns ?? 0}`;
  const rows = [
    ["Points marqués", h.points ?? 0, a.points ?? 0],
    ["Tours au service", h.service_turns ?? 0, a.service_turns ?? 0],
    ["Services effectués", h.serves_attempted ?? 0, a.serves_attempted ?? 0],
    ["Break Points (pts sur service)", h.break_points ?? 0, a.break_points ?? 0],
    ["BP% (Efficacité service)", fmtPct(h.break_point_pct), fmtPct(a.break_point_pct)],
    ["Side-Outs gagnés", h.sideouts_earned ?? 0, a.sideouts_earned ?? 0],
    ["SO% (Side-Out par rallye)", fmtPct(h.sideout_rally_pct), fmtPct(a.sideout_rally_pct)],
    ["Side-Outs immédiats (0 BP adv.)", h.immediate_sideouts ?? 0, a.immediate_sideouts ?? 0],
    ["FBSO% (Side-Out immédiat)", fmtPct(h.immediate_sideout_pct), fmtPct(a.immediate_sideout_pct)],
    ["Plus longue série au service", h.max_service_run ?? 0, a.max_service_run ?? 0],
    ["Séries ≥ 3 / ≥ 5 / Tours 0 pt", hRuns, aRuns],
    ["Avance maximale", `+${h.max_lead ?? 0}`, `+${a.max_lead ?? 0}`],
    ["Changements de leader / Égalités", `${scopeObj.lead_changes ?? 0} / ${scopeObj.ties_count ?? 0}`, "—"],
    ["Temps-morts (eff. / pris)", `${h.timeouts_effective ?? 0} / ${h.timeouts_called ?? 0}`,
      `${a.timeouts_effective ?? 0} / ${a.timeouts_called ?? 0}`],
    ["Remplacements (fermés / total)", `${h.substitutions_closed ?? 0} / ${h.substitutions_made ?? 0}`,
      `${a.substitutions_closed ?? 0} / ${a.substitutions_made ?? 0}`],
    ["Points Money-Time (≥20 ou ≥12)", h.money_time_points ?? 0, a.money_time_points ?? 0],
    ["Sanctions", h.sanctions_count ?? 0, a.sanctions_count ?? 0],
  ];

  const rowsHtml = rows.map(([k, hv, av]) =>
    `<tr><td>${esc(k)}</td><td class="num"><strong>${esc(hv)}</strong></td>` +
    `<td class="num"><strong>${esc(av)}</strong></td></tr>`
  ).join("");
  document.getElementById("teamStatsTable").innerHTML = `
    <table>
      <thead><tr>
        <th>Indicateur (${label})</th>
        <th class="num home-txt">${esc(hName)}</th>
        <th class="num away-txt">${esc(aName)}</th>
      </tr></thead>
      <tbody>${rowsHtml}</tbody>
    </table>`;

  const hr = h.rotation_stats || {};
  const ar = a.rotation_stats || {};
  const maxRot = Math.max(ev.rotation_size || 6, ...Object.keys(hr).map(Number), ...Object.keys(ar).map(Number));
  let rotHtml = `<table><thead><tr><th>Rot.</th>` +
    `<th class="num home-txt">${esc(hName)} (BP/Srv · BP% · Max)</th>` +
    `<th class="num away-txt">${esc(aName)} (BP/Srv · BP% · Max)</th></tr></thead><tbody>`;
  for (let p = 1; p <= maxRot; p++) {
    const r1 = hr[String(p)];
    const r2 = ar[String(p)];
    const fmtR = (r) => r
      ? `${r.break_points}/${r.serves_attempted} (${fmtPct(r.break_point_pct)})` +
        ` · max ${r.max_run} · ${r.service_turns}t`
      : "—";
    rotHtml += `<tr><td><strong>P${p}</strong></td>` +
      `<td class="num">${fmtR(r1)}</td><td class="num">${fmtR(r2)}</td></tr>`;
  }
  rotHtml += `</tbody></table>`;
  document.getElementById("rotationStatsTable").innerHTML = rotHtml;
}

function renderPlayerStats(ev) {
  const players = (ev.match_stats && ev.match_stats.players) || [];
  const flt = STATE.playerSideFilter;
  const filtered = flt === "ALL" ? players : players.filter(p => p.side === flt);

  const onCourt = new Map();
  for (const [z, cell] of Object.entries(ev.home_court || {})) {
    if (cell.jersey) onCourt.set(`HOME:${cell.jersey}`, `Z${z}`);
  }
  for (const [z, cell] of Object.entries(ev.away_court || {})) {
    if (cell.jersey) onCourt.set(`AWAY:${cell.jersey}`, `Z${z}`);
  }

  const rows = filtered.map(p => {
    const loc = onCourt.get(`${p.side}:${p.jersey}`);
    const eq = p.side === "HOME" ? `<span class="home-txt">DOM</span>` : `<span class="away-txt">EXT</span>`;
    const tags = (p.is_captain ? " (C)" : "") + (p.is_libero ? " (L)" : "");
    const dVal = p.team_point_diff_when_started;
    const diff = p.sets_started > 0 ? (dVal >= 0 ? `+${dVal}` : `${dVal}`) : "—";
    const locHtml = loc ? `<span class="badge ok">${loc}</span>` : `<span class="muted">Banc</span>`;
    return `<tr>
      <td>${eq}</td>
      <td class="num"><strong>#${esc(p.jersey)}</strong></td>
      <td>${esc(p.name)}<span class="muted">${tags}</span></td>
      <td>${locHtml}</td>
      <td class="num">${p.sets_started}/${p.sets_subbed_in}/${p.sets_played}</td>
      <td class="num">${p.serves_attempted} (${p.service_turns})</td>
      <td class="num"><strong>${p.points_won_serving}</strong></td>
      <td class="num">${fmtPct(p.break_point_pct)}</td>
      <td class="num">${p.max_service_run}</td>
      <td class="num">${p.subs_in}/${p.subs_out}</td>
      <td class="num">${diff}</td>
    </tr>`;
  }).join("");

  document.getElementById("playerStatsTable").innerHTML = `<table>
    <thead><tr>
      <th>Éq.</th><th class="num">N°</th><th>Joueur</th><th>Statut</th>
      <th class="num">Tit/Ent/Sets</th><th class="num">Srv (T)</th><th class="num">BP</th>
      <th class="num">BP%</th><th class="num">Max</th><th class="num">E/S</th><th class="num">+/-</th>
    </tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

function renderPlayByPlay(ev) {
  const container = document.getElementById("playByPlayLog");
  const tacKinds = ["TIMEOUT", "SUBSTITUTION", "SANCTION", "COURT_SWITCH"];
  const setKinds = ["MATCH_START", "SET_START", "SET_END", "SET_INVALID", "MATCH_END"];
  const evs = STATE.data.events.filter(e => {
    if (STATE.logFilter === "TAC") return tacKinds.includes(e.kind);
    if (STATE.logFilter === "SETS") return setKinds.includes(e.kind);
    return true;
  });
  container.innerHTML = evs.map(e => {
    const cur = e.index === ev.index ? "current" : "";
    const sideCls = e.side === "HOME" ? "home-txt" : (e.side === "AWAY" ? "away-txt" : "muted");
    return `<div class="log-item ${cur}" onclick="jumpTo(${e.index})">
      <span class="muted">#${e.index}</span>
      <span class="muted">${e.set_number ? "S" + e.set_number : "—"}</span>
      <span class="sc ${sideCls}">${e.home_score}-${e.away_score}</span>
      <span>${esc(e.title)}</span>
    </div>`;
  }).join("");
  const curEl = container.querySelector(".log-item.current");
  if (curEl) curEl.scrollIntoView({ block: "nearest" });
}

function renderAuditTab() {
  const d = STATE.data;
  const f = d.fdme;
  const allChecks = [...d.checks, ...d.parity_checks];
  const checkRows = allChecks.map(c => {
    const cls = c.status === "ok" ? "ok" : (c.status === "warn" ? "warn" : "err");
    const lbl = c.status === "ok" ? "OK" : (c.status === "warn" ? "WARN" : "ERREUR");
    return `<tr><td>${esc(c.category)}</td><td>${esc(c.name)}</td>` +
      `<td><span class="badge ${cls}">${lbl}</span></td>` +
      `<td>${esc(c.expected)}</td><td>${esc(c.actual)}</td></tr>`;
  }).join("");
  document.getElementById("checksTable").innerHTML = `<table>
    <thead><tr><th>Catégorie</th><th>Contrôle</th><th>Statut</th><th>Attendu</th><th>Observé</th></tr></thead>
    <tbody>${checkRows}</tbody>
  </table>`;

  const durMin = f.total_duration_minutes ?? "—";
  const durTxt = `${f.start_time || "—"} / ${f.end_time || "—"} / ${f.duration || "—"} (${durMin} min)`;
  const fields = [
    ["Code Match", f.code], ["Journée", f.journee], ["Saison", f.season],
    ["Date (brute)", `${f.date || "—"} (${f.raw_date || "—"})`], ["Heure prévue", f.time],
    ["Début / Fin / Durée", durTxt],
    ["Compétition", f.competition_name], ["Entité", f.competition_entity],
    ["Catégorie / Genre", `${f.category || "—"} · ${f.gender || "—"}`],
    ["Salle / Ville", `${f.venue || "—"} (${f.city || "—"})`],
    ["Joué / Forfait", `${f.played ? "Oui" : "Non"} / ${f.forfeit ? "Oui" : "Non"}`],
    ["Vainqueur / Score", `${f.winner || "—"} (${f.score_final || "—"})`],
    ["Sets A / B", `${f.sets_a ?? "—"} / ${f.sets_b ?? "—"}`],
    ["Sets Dom / Ext", `${f.home_sets ?? "—"} / ${f.away_sets ?? "—"}`],
  ];
  document.getElementById("headerMetaGrid").innerHTML = fields.map(([k, v]) =>
    `<div class="kv-item"><label>${esc(k)}</label><span>${esc(v)}</span></div>`
  ).join("");

  const refs = f.referees || [];
  const refRows = refs.map(r =>
    `<tr><td>${esc(r.role)}</td><td>${esc(r.name)}</td><td>${esc(r.entity)}</td><td>${esc(r.licence)}</td></tr>`
  ).join("");
  document.getElementById("refereesTable").innerHTML = refs.length
    ? `<table><thead><tr><th>Rôle arbitre</th><th>Nom</th><th>Ligue/Entité</th><th>Licence</th></tr></thead>` +
      `<tbody>${refRows}</tbody></table>`
    : `<div class="muted">Aucun arbitre extrait.</div>`;

  const sancs = f.sanctions || [];
  const sancRows = sancs.map(sc =>
    `<tr><td>${esc(sc.sanction_type)}</td><td>${esc(sc.team)}</td><td>S${sc.set_number}</td>` +
    `<td>${sc.score ? sc.score.join(":") : "—"}</td><td>#${esc(sc.player_jersey)}</td></tr>`
  ).join("");
  const sancHtml = sancs.length
    ? `<table><thead><tr><th>Type</th><th>Équipe</th><th>Set</th><th>Score</th><th>Maillot</th></tr></thead>` +
      `<tbody>${sancRows}</tbody></table>`
    : `<div class="muted">Aucune sanction extraite.</div>`;
  document.getElementById("sanctionsRemarksBox").innerHTML =
    `${sancHtml}<div style="margin-top:6px;"><strong>Remarques :</strong> ` +
    `<span class="muted">${esc(f.remarks || "Aucune")}</span></div>`;

  function renderRosterBox(t, cls) {
    if (!t) return `<div class="muted">Équipe absente</div>`;
    const pls = (t.players || []).map(p => {
      const cTag = p.is_captain ? " <strong>(C)</strong>" : "";
      const lTag = p.is_libero ? " <span class='badge info'>L</span>" : "";
      return `<tr><td>#${esc(p.jersey)}</td><td>${esc(p.name)}${cTag}${lTag}</td><td>${esc(p.licence)}</td></tr>`;
    }).join("");
    const libs = (t.liberos || [])
      .map(l => `#${esc(l.jersey)} ${esc(l.name)} (${esc(l.licence)})`).join(", ") || "Aucun";
    const staff = (t.coaches || [])
      .map(c => `${esc(c.role)}: ${esc(c.name)} (${esc(c.licence)})`).join(" · ") || "Aucun";
    const hdrTxt = `${esc(t.team_name)} (Éq. ${t.is_A_team ? "A" : "B"} · Pts ${t.total_points ?? "—"} · ` +
      `TM ${t.total_timeouts ?? "—"} · Rempl. ${t.total_replacements ?? "—"})`;
    return `<div>
      <div class="${cls}" style="font-weight:700; margin-bottom:6px;">${hdrTxt}</div>
      <table><thead><tr><th>N°</th><th>Nom</th><th>Licence</th></tr></thead><tbody>${pls}</tbody></table>
      <div style="margin-top:6px; font-size:11.5px;">
        <strong>Libéros :</strong> <span class="muted">${libs}</span>
      </div>
      <div style="margin-top:3px; font-size:11.5px;">
        <strong>Officiels :</strong> <span class="muted">${staff}</span>
      </div>
    </div>`;
  }
  document.getElementById("rostersBox").innerHTML =
    renderRosterBox(f.home_team, "home-txt") + renderRosterBox(f.away_team, "away-txt");

  document.getElementById("rawSetsBox").innerHTML = (f.sets || []).map(s => {
    function renderSideGrid(td, title, cls) {
      if (!td) return `<div><em>Absent</em></div>`;
      const cols = [1, 2, 3, 4, 5, 6].filter(
        c => td.formation[String(c)] || (td.services[String(c)] && td.services[String(c)].length)
      );
      const maxR = Math.max(1, ...cols.map(c => (td.services[String(c)] || []).length));
      let rowsHtml = "";
      for (let r = 0; r < maxR; r++) {
        rowsHtml += `<tr>${cols.map(c => `<td>${esc((td.services[String(c)] || [])[r] ?? "")}</td>`).join("")}</tr>`;
      }
      const subsTxt = (td.replacements || []).map(r =>
        `P${r.position}: #${r.player_in}↔#${r.player_out} ` +
        `(${r.team_score ?? "?"}:${r.opponent_score ?? "?"}${r.is_closed ? ", fermé" : ""})`
      ).join(" | ") || "Aucun";
      const toTxt = (td.timeouts || []).map(t => `${t.team_score}:${t.opponent_score}`).join(", ") || "Aucun";
      const srLbl = `${td.first_server ? "Serveur S" : "Receveur R"}${td.had_initial_x ? " · X" : ""}`;
      const thRow = cols.map(c => `<th>P${c} (#${esc(td.formation[String(c)] || "—")})</th>`).join("");
      return `<div>
        <div class="${cls}" style="font-weight:700; margin-bottom:4px;">` +
          `${title} (${srLbl} · Pos finale: ${td.final_service_position ?? "—"})</div>
        <table class="services-matrix"><thead><tr>${thRow}</tr></thead><tbody>${rowsHtml}</tbody></table>
        <div style="font-size:11.5px; margin-top:5px;"><strong>Rempl. (${td.replacements_count ?? "?"}) :</strong> ` +
          `<span class="muted">${esc(subsTxt)}</span></div>
        <div style="font-size:11.5px;"><strong>TM (${td.timeouts_count ?? "?"}) :</strong> ` +
          `<span class="muted">${esc(toTxt)}</span></div>
      </div>`;
    }
    const validBadge = s.timeline_valid
      ? `<span class="badge ok">Timeline OK</span>`
      : `<span class="badge err">Invalide (${esc((s.timeline_warnings || []).join(", "))})</span>`;
    const swTxt = s.court_switch_score ? `, chgt ${s.court_switch_score.join(":")}` : "";
    const scTxt = s.score ? s.score.join("-") : "—";
    const hdrLine = `Set ${s.number} — Score ${scTxt} (${s.begin_time || "?"} → ${s.end_time || "?"}, ` +
      `${s.duration_minutes ?? "?"} min${swTxt})`;
    return `<div style="border:1px solid var(--border); border-radius:8px; padding:10px; ` +
      `margin-bottom:10px; background:#0f172a;">
      <div style="display:flex; justify-content:space-between; margin-bottom:8px; flex-wrap:wrap; gap:6px;">
        <strong>${hdrLine}</strong>${validBadge}
      </div>
      <div class="two-col">
        ${renderSideGrid(s.left_team_data, "Domicile", "home-txt")}
        ${renderSideGrid(s.right_team_data, "Extérieur", "away-txt")}
      </div>
    </div>`;
  }).join("");

  document.getElementById("rawJsonBox").textContent = JSON.stringify({ fdme: d.fdme, analysis: d.analysis }, null, 2);
}

function stopPlay() {
  STATE.playing = false;
  if (STATE.timer) { clearInterval(STATE.timer); STATE.timer = null; }
  document.getElementById("btnPlay").textContent = "▶ Lecture";
}

function togglePlay() {
  if (!STATE.data) return;
  if (STATE.playing) { stopPlay(); return; }
  if (STATE.idx >= STATE.data.events.length - 1) STATE.idx = 0;
  STATE.playing = true;
  document.getElementById("btnPlay").textContent = "⏸ Pause";
  const delay = Number(document.getElementById("speedSelect").value) || 650;
  STATE.timer = setInterval(() => {
    if (STATE.idx >= STATE.data.events.length - 1) { stopPlay(); return; }
    STATE.idx += 1;
    renderAtStep(STATE.idx);
  }, delay);
}

function jumpTurn(dir) {
  if (!STATE.data) return;
  const evs = STATE.data.events;
  const curTurn = evs[STATE.idx].turn_index;
  const curSet = evs[STATE.idx].set_number;
  let i = STATE.idx + dir;
  while (i >= 0 && i < evs.length) {
    if (evs[i].set_number !== curSet || evs[i].turn_index !== curTurn) {
      jumpTo(i);
      return;
    }
    i += dir;
  }
  jumpTo(dir > 0 ? evs.length - 1 : 0);
}

async function loadTarget(target) {
  if (!target) return;
  const isPdf = target.toLowerCase().endsWith(".pdf");
  const param = isPdf ? `path=${encodeURIComponent(target)}` : `code=${encodeURIComponent(target)}`;
  try {
    const payload = await fetchJson(`/api/replay?${param}`);
    setData(payload);
  } catch (err) {
    alert("Erreur chargement : " + err.message);
  }
}

async function loadRandom() {
  const flt = document.getElementById("randomFilter").value;
  try {
    const payload = await fetchJson(`/api/random?filter=${encodeURIComponent(flt)}`);
    setData(payload);
  } catch (err) {
    alert("Erreur tirage aléatoire : " + err.message);
  }
}

document.getElementById("loadBtn").onclick = () => loadTarget(document.getElementById("searchInput").value.trim());
document.getElementById("randomBtn").onclick = loadRandom;
document.getElementById("reparseBtn").onclick = () => { if (STATE.filePath) loadTarget(STATE.filePath); };
document.getElementById("openExtBtn").onclick = () => {
  if (STATE.filePath) fetch(`/api/open-external?path=${encodeURIComponent(STATE.filePath)}`, { method: "POST" });
};

document.getElementById("viewImgBtn").onclick = () => {
  STATE.pdfMode = "img";
  document.getElementById("viewImgBtn").classList.add("active");
  document.getElementById("viewPdfBtn").classList.remove("active");
  renderPdfPane();
};
document.getElementById("viewPdfBtn").onclick = () => {
  STATE.pdfMode = "pdf";
  document.getElementById("viewPdfBtn").classList.add("active");
  document.getElementById("viewImgBtn").classList.remove("active");
  renderPdfPane();
};
document.getElementById("zoomInBtn").onclick = () => {
  STATE.zoom = Math.min(3.0, +(STATE.zoom + 0.2).toFixed(2));
  renderPdfPane();
};
document.getElementById("zoomOutBtn").onclick = () => {
  STATE.zoom = Math.max(0.4, +(STATE.zoom - 0.2).toFixed(2));
  renderPdfPane();
};
document.getElementById("zoomFitBtn").onclick = () => { STATE.zoom = 1.0; renderPdfPane(); };

document.getElementById("btnStart").onclick = () => { stopPlay(); jumpTo(0); };
document.getElementById("btnEnd").onclick = () => { stopPlay(); jumpTo((STATE.data?.events.length || 1) - 1); };
document.getElementById("btnPrev").onclick = () => { stopPlay(); jumpTo(STATE.idx - 1); };
document.getElementById("btnNext").onclick = () => { stopPlay(); jumpTo(STATE.idx + 1); };
document.getElementById("btnPrevTurn").onclick = () => { stopPlay(); jumpTurn(-1); };
document.getElementById("btnNextTurn").onclick = () => { stopPlay(); jumpTurn(1); };
document.getElementById("btnPlay").onclick = togglePlay;
document.getElementById("speedSelect").onchange = () => { if (STATE.playing) { stopPlay(); togglePlay(); } };
document.getElementById("stepSlider").oninput = (e) => { stopPlay(); jumpTo(Number(e.target.value)); };

document.getElementById("scopeSetBtn").onclick = () => {
  STATE.statsScope = "set";
  document.getElementById("scopeSetBtn").classList.add("active");
  document.getElementById("scopeMatchBtn").classList.remove("active");
  if (STATE.data) renderStatsTables(STATE.data.events[STATE.idx]);
};
document.getElementById("scopeMatchBtn").onclick = () => {
  STATE.statsScope = "match";
  document.getElementById("scopeMatchBtn").classList.add("active");
  document.getElementById("scopeSetBtn").classList.remove("active");
  if (STATE.data) renderStatsTables(STATE.data.events[STATE.idx]);
};

document.querySelectorAll(".tab-btn").forEach(btn => {
  btn.onclick = () => {
    document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
    document.querySelectorAll(".tab-content").forEach(t => t.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById(btn.dataset.tab).classList.add("active");
  };
});

document.querySelectorAll(".player-filter").forEach(btn => {
  btn.onclick = () => {
    document.querySelectorAll(".player-filter").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    STATE.playerSideFilter = btn.dataset.side;
    if (STATE.data) renderPlayerStats(STATE.data.events[STATE.idx]);
  };
});

document.querySelectorAll(".log-filter").forEach(btn => {
  btn.onclick = () => {
    document.querySelectorAll(".log-filter").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    STATE.logFilter = btn.dataset.log;
    if (STATE.data) renderPlayByPlay(STATE.data.events[STATE.idx]);
  };
});

let searchTimeout = null;
const searchInput = document.getElementById("searchInput");
const searchDropdown = document.getElementById("searchDropdown");
searchInput.addEventListener("input", () => {
  clearTimeout(searchTimeout);
  const q = searchInput.value.trim();
  if (q.length < 2) { searchDropdown.style.display = "none"; return; }
  searchTimeout = setTimeout(async () => {
    try {
      const items = await fetchJson(`/api/search?q=${encodeURIComponent(q)}`);
      if (!items.length) { searchDropdown.style.display = "none"; return; }
      searchDropdown.innerHTML = items.map(it =>
        `<div class="search-item" data-path="${esc(it.path)}">` +
        `<strong>${esc(it.code)}</strong><small>${esc(it.rel)}</small></div>`
      ).join("");
      searchDropdown.style.display = "block";
      searchDropdown.querySelectorAll(".search-item").forEach(el => {
        el.onclick = () => { searchDropdown.style.display = "none"; loadTarget(el.dataset.path); };
      });
    } catch (_) { searchDropdown.style.display = "none"; }
  }, 180);
});
searchInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter") { searchDropdown.style.display = "none"; loadTarget(searchInput.value.trim()); }
});
document.addEventListener("click", (e) => {
  if (!e.target.closest(".control-group")) searchDropdown.style.display = "none";
});

document.addEventListener("keydown", (e) => {
  if (["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement.tagName)) return;
  if (e.key === "ArrowRight" && e.shiftKey) { e.preventDefault(); stopPlay(); jumpTurn(1); }
  else if (e.key === "ArrowLeft" && e.shiftKey) { e.preventDefault(); stopPlay(); jumpTurn(-1); }
  else if (e.key === "ArrowRight") { e.preventDefault(); stopPlay(); jumpTo(STATE.idx + 1); }
  else if (e.key === "ArrowLeft") { e.preventDefault(); stopPlay(); jumpTo(STATE.idx - 1); }
  else if (e.key === " ") { e.preventDefault(); togglePlay(); }
  else if (e.key === "Home") { e.preventDefault(); stopPlay(); jumpTo(0); }
  else if (e.key === "End") { e.preventDefault(); stopPlay(); jumpTo((STATE.data?.events.length || 1) - 1); }
});

const resizer = document.getElementById("resizer");
const paneLeft = document.getElementById("paneLeft");
let dragging = false;
resizer.addEventListener("mousedown", () => { dragging = true; resizer.classList.add("dragging"); });
document.addEventListener("mousemove", (e) => {
  if (!dragging) return;
  const pct = Math.min(72, Math.max(25, (e.clientX / window.innerWidth) * 100));
  paneLeft.style.width = `${pct}%`;
});
document.addEventListener("mouseup", () => { dragging = false; resizer.classList.remove("dragging"); });

(async () => {
  try {
    const payload = await fetchJson("/api/initial");
    setData(payload);
  } catch (err) {
    alert("Erreur initialisation : " + err.message);
  }
})();
</script>
</body>
</html>
"""


class _ServerState:
    """Shared state for the local verification HTTP server."""

    def __init__(
        self,
        *,
        initial_pdf: Path,
        archive_dir: Path,
        pdfs: list[Path],
        rng: random.Random,
    ) -> None:
        self.initial_pdf = initial_pdf
        self.archive_dir = archive_dir
        self.pdfs = pdfs
        self.rng = rng
        self.parser = FdmeParser()
        self.lock = threading.Lock()

    def resolve_pdf(self, *, path_str: str | None, code_str: str | None) -> Path:
        if path_str:
            cand = Path(path_str).expanduser().resolve()
            if cand.is_file() and cand.suffix.lower() == ".pdf":
                return cand
            raise FileNotFoundError(f"Fichier PDF introuvable : {path_str}")
        if code_str:
            resolved = _resolve_target(code_str, self.pdfs)
            if resolved is not None:
                return resolved
            raise FileNotFoundError(f"Code match introuvable dans l'archive : {code_str}")
        raise ValueError("Paramètre 'path' ou 'code' requis.")

    def build_payload(self, pdf_path: Path) -> dict[str, Any]:
        with self.lock:
            rec = self.parser.parse_file(pdf_path)
            replay = build_match_replay(rec)
        return {
            "file_path": str(pdf_path),
            "file_name": pdf_path.name,
            **replay.to_dict(),
        }


class _VerifyHandler(BaseHTTPRequestHandler):
    """HTTP handler serving the split-screen UI, PDF renders, and replay JSON APIs."""

    server_version = "SpykeFdmeVerify/1.0"

    def __init__(self, state: _ServerState, *args: Any, **kwargs: Any) -> None:
        self.state = state
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_bytes(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, "application/json; charset=utf-8", body)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        try:
            if parsed.path == "/":
                self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", _HTML_PAGE.encode("utf-8"))
                return

            if parsed.path == "/api/initial":
                self._send_json(HTTPStatus.OK, self.state.build_payload(self.state.initial_pdf))
                return

            if parsed.path == "/api/replay":
                pdf_path = self.state.resolve_pdf(
                    path_str=(qs.get("path") or [None])[0],
                    code_str=(qs.get("code") or [None])[0],
                )
                self._send_json(HTTPStatus.OK, self.state.build_payload(pdf_path))
                return

            if parsed.path == "/api/random":
                raw_flt = (qs.get("filter") or ["played"])[0] or "played"
                try:
                    flt = RandomFilter(raw_flt)
                except ValueError:
                    flt = RandomFilter.PLAYED
                with self.state.lock:
                    chosen = _pick_random_pdf(self.state.pdfs, flt, self.state.rng, self.state.parser)
                self._send_json(HTTPStatus.OK, self.state.build_payload(chosen))
                return

            if parsed.path == "/api/search":
                q = ((qs.get("q") or [""])[0] or "").strip().upper()
                matches: list[dict[str, str]] = []
                if q:
                    for p in self.state.pdfs:
                        if q in p.stem.upper() or q in str(p).upper():
                            try:
                                rel = str(p.relative_to(self.state.archive_dir))
                            except ValueError:
                                rel = str(p)
                            matches.append({"code": p.stem, "path": str(p.resolve()), "rel": rel})
                            if len(matches) >= 30:
                                break
                self._send_json(HTTPStatus.OK, matches)
                return

            if parsed.path == "/api/pdf":
                pdf_path = self.state.resolve_pdf(
                    path_str=(qs.get("path") or [None])[0],
                    code_str=(qs.get("code") or [None])[0],
                )
                self._send_bytes(HTTPStatus.OK, "application/pdf", pdf_path.read_bytes())
                return

            if parsed.path == "/api/pdf-image":
                pdf_path = self.state.resolve_pdf(
                    path_str=(qs.get("path") or [None])[0],
                    code_str=(qs.get("code") or [None])[0],
                )
                dpi = int((qs.get("dpi") or ["200"])[0] or "200")
                dpi = max(72, min(300, dpi))
                png_bytes = _render_pdf_png(pdf_path, dpi=dpi)
                self._send_bytes(HTTPStatus.OK, "image/png", png_bytes)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Route inconnue: {parsed.path}"})
        except FileNotFoundError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        try:
            if parsed.path == "/api/open-external":
                pdf_path = self.state.resolve_pdf(
                    path_str=(qs.get("path") or [None])[0],
                    code_str=(qs.get("code") or [None])[0],
                )
                _open_external_pdf(pdf_path)
                self._send_json(HTTPStatus.OK, {"opened": str(pdf_path)})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Route inconnue: {parsed.path}"})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})


@app.command()
def main(
    target: Annotated[
        str | None,
        typer.Argument(help="Chemin d'un PDF FDME ou code match (ex: SMAA010). Absent = tirage aléatoire."),
    ] = None,
    archive_dir: Annotated[
        Path | None,
        typer.Option("--archive-dir", "-d", help="Répertoire des PDF FDME (défaut : data/archive/fdme)."),
    ] = None,
    random_filter: Annotated[
        RandomFilter,
        typer.Option("--filter", "-f", help="Filtre pour le tirage aléatoire."),
    ] = RandomFilter.PLAYED,
    seed: Annotated[
        int | None,
        typer.Option("--seed", help="Graine aléatoire optionnelle."),
    ] = None,
    host: Annotated[
        str,
        typer.Option("--host", help="Adresse d'écoute du serveur local."),
    ] = "127.0.0.1",
    port: Annotated[
        int,
        typer.Option("--port", "-p", help="Port HTTP local (0 = choix automatique)."),
    ] = 0,
    no_browser: Annotated[
        bool,
        typer.Option("--no-browser", help="Ne pas ouvrir automatiquement le navigateur."),
    ] = False,
    open_pdf: Annotated[
        bool,
        typer.Option("--open-pdf", help="Ouvrir aussi le PDF avec la visionneuse système (xdg-open)."),
    ] = False,
    check_only: Annotated[
        bool,
        typer.Option("--check-only", help="Afficher uniquement le rapport de vérification en terminal et quitter."),
    ] = False,
) -> None:
    """Ouvre une feuille de match FDME avec sa reconstitution chronologique et ses stats temps réel."""
    fdme_dir = (archive_dir or (settings.archive_dir / "fdme")).expanduser().resolve()
    pdfs = _discover_pdfs(fdme_dir)
    rng = random.Random(seed)
    parser = FdmeParser()

    if target is not None:
        pdf_path = _resolve_target(target, pdfs)
        if pdf_path is None:
            console.print(f"[red]Impossible de trouver la feuille de match {target!r} dans {fdme_dir}.[/red]")
            raise typer.Exit(code=1)
    else:
        if not pdfs:
            console.print(f"[red]Aucun PDF trouvé dans {fdme_dir}. Précisez un chemin PDF.[/red]")
            raise typer.Exit(code=1)
        pdf_path = _pick_random_pdf(pdfs, random_filter, rng, parser)

    record = parser.parse_file(pdf_path)
    replay = build_match_replay(record)
    _print_terminal_report(pdf_path, replay)

    if open_pdf:
        _open_external_pdf(pdf_path)

    if check_only:
        has_err = any(c.status == "error" for c in (*replay.checks, *replay.parity_checks))
        raise typer.Exit(code=1 if has_err else 0)

    state = _ServerState(initial_pdf=pdf_path, archive_dir=fdme_dir, pdfs=pdfs, rng=rng)
    handler_cls = partial(_VerifyHandler, state)
    server = ThreadingHTTPServer((host, port), handler_cls)
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}/"

    console.print(f"\n[bold green]Interface de vérification active :[/bold green] {url}")
    console.print("[dim]Appuyez sur Ctrl+C pour arrêter le serveur.[/dim]\n")

    if not no_browser:
        webbrowser.open(url)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        console.print("\n[yellow]Arrêt du serveur.[/yellow]")
    finally:
        server.server_close()


if __name__ == "__main__":
    app()
