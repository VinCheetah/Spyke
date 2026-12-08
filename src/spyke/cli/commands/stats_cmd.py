"""Sous-commandes CLI ``spyke stats`` pour calculer et explorer les statistiques."""

from __future__ import annotations

import json
from typing import Annotated, Any, cast

import typer
from rich import box
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, selectinload

from spyke.application.statistics import (
    StatisticsEngine,
    analyze_match_from_db,
    apply_database_anomaly_fixes,
    get_club_summary,
    get_coach_summary,
    get_competition_summary,
    get_data_anomalies_summary,
    get_entity_summary,
    get_player_summary,
    get_pool_summary,
    get_referee_summary,
    get_team_season_summary,
)
from spyke.cli.shared.db_inspector import serialize_value
from spyke.cli.shared.progress import format_duration, track_facet_progress
from spyke.domain.enums import Side
from spyke.infrastructure.database.models.models import (
    ClubModel,
    CompetitionModel,
    EntityModel,
    MatchModel,
    MatchPlayerModel,
    PersonModel,
    PoolModel,
    TeamSeasonModel,
)
from spyke.infrastructure.database.session import DatabaseSession, database_url, get_engine, init_database
from spyke.infrastructure.storage.keys import normalize_season_code

console = Console()

stats_app = typer.Typer(
    name="stats",
    help="Calculer et consulter les analyses de match et statistiques détaillées.",
    no_args_is_help=True,
)


def _resolve_engine(ctx: typer.Context) -> Engine:
    obj: Any = ctx.obj
    custom_url = cast(dict[str, Any], obj).get("database_url") if isinstance(obj, dict) else None
    url = custom_url if isinstance(custom_url, str) and custom_url else database_url()
    return get_engine(url)


def _as_dict(val: Any) -> dict[str, Any]:
    return cast(dict[str, Any], val) if isinstance(val, dict) else {}


def _fmt_pct(val: Any) -> str:
    if val is None:
        return "—"
    return f"{float(val):.1f}%"


def _fmt_num(val: Any) -> str:
    if val is None:
        return "—"
    if isinstance(val, float):
        return f"{val:.1f}"
    return f"{int(val):,}"


@stats_app.callback()
def stats_root(
    ctx: typer.Context,
    url: Annotated[
        str | None,
        typer.Option("--url", help="URL SQLAlchemy cible (défaut : SPYKE_DATABASE_URL ou configuration)."),
    ] = None,
) -> None:
    """Point d'entrée des commandes d'analyse et de statistiques."""
    ctx.ensure_object(dict)
    if url is not None:
        ctx.obj["database_url"] = url


@stats_app.command("compute")
def stats_compute(
    ctx: typer.Context,
    match_ids: Annotated[
        list[int] | None,
        typer.Option("--match-id", "-m", help="Recalcul incrémental uniquement pour ces IDs de match."),
    ] = None,
    precompute: Annotated[
        bool,
        typer.Option("--precompute", help="Précalculer également les snapshots UI globaux."),
    ] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Afficher le rapport au format JSON.")] = False,
) -> None:
    """Calculer ou actualiser toutes les tables analytiques à partir des faits canoniques."""
    engine = _resolve_engine(ctx)
    try:
        init_database(engine)
        with (
            DatabaseSession(engine) as session,
            track_facet_progress(
                console,
                phase_labels={
                    "clear_stats": "Purge tables analytiques",
                    "match_level": "Calcul stats par match",
                    "aggregates": "Agrégations & classements",
                    "precompute": "Précalcul snapshots UI",
                },
                disable=json_output,
            ) as (_progress, tracker),
        ):
            eng = StatisticsEngine(session)
            report = (
                eng.recompute_incremental(match_ids, on_progress=tracker.callback)
                if match_ids
                else eng.recompute_all(on_progress=tracker.callback)
            )
            if precompute:
                from spyke.application.database.precompute import PrecomputeService

                PrecomputeService(session).precompute_all(on_progress=tracker.callback)
            session.commit()

        if json_output:
            console.print_json(
                json.dumps(
                    {
                        "mode": report.mode,
                        "duration_s": round(report.duration_s, 3),
                        "matches_analyzed": report.matches_analyzed,
                        "total_rows_written": report.total_rows_written,
                        "counts": report.counts,
                        "stage_timings": report.stage_timings,
                    },
                    ensure_ascii=False,
                )
            )
            return

        tbl = Table(box=box.SIMPLE_HEAVY, expand=True)
        tbl.add_column("Table analytique", style="bold cyan")
        tbl.add_column("Lignes écrites", justify="right", style="green")
        for tbl_name, cnt in sorted(report.counts.items()):
            tbl.add_row(tbl_name, f"{cnt:,}")
        title = (
            f"[bold green]✓ Statistiques calculées ({report.mode} · "
            f"{report.matches_analyzed:,} matchs · {format_duration(report.duration_s)})[/bold green]"
        )
        console.print(Panel(tbl, title=title, border_style="green", box=box.ROUNDED))
        if report.stage_timings:
            stbl = Table(title="Temps par sous-étape", box=box.SIMPLE)
            stbl.add_column("Sous-étape", style="cyan")
            stbl.add_column("Durée", justify="right", style="green")
            for sk, sv in sorted(report.stage_timings.items(), key=lambda x: -float(x[1])):
                stbl.add_row(escape(sk), format_duration(sv))
            console.print(stbl)
    finally:
        engine.dispose()


@stats_app.command("match")
def stats_match(
    ctx: typer.Context,
    query: Annotated[str, typer.Argument(help="Code match (ex: SMAA010) ou ID SQL.")],
    timeline: Annotated[
        bool,
        typer.Option("--timeline", "-t", help="Afficher le déroulé tour par tour des services."),
    ] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Afficher l'analyse complète en JSON.")] = False,
) -> None:
    """Analyser précisément un match et l'ensemble de ses sets (services, rotations, temps-morts)."""
    engine = _resolve_engine(ctx)
    try:
        q = query.strip()
        with DatabaseSession(engine) as session:
            stmt = select(MatchModel).options(
                selectinload(MatchModel.season),
                selectinload(MatchModel.pool),
                selectinload(MatchModel.home_team),
                selectinload(MatchModel.away_team),
                selectinload(MatchModel.sets),
                selectinload(MatchModel.players).selectinload(MatchPlayerModel.person),
                selectinload(MatchModel.sanctions),
            )
            matches = list(session.scalars(stmt.where(MatchModel.code == q.upper())).all())
            if not matches and q.isdigit():
                by_id = session.scalar(stmt.where(MatchModel.id == int(q)))
                if by_id is not None:
                    matches = [by_id]
            if not matches:
                console.print(f"[red]Aucun match trouvé pour {query!r}.[/red]")
                raise typer.Exit(code=1)
            if len(matches) > 1:
                console.print(f"[yellow]{len(matches)} matchs correspondent à {query!r}. Précisez l'ID exact.[/yellow]")
                for m_cand in matches[:15]:
                    console.print(f"  • id={m_cand.id} · {m_cand.code} ({m_cand.season.code})")
                raise typer.Exit(code=1)

            m = matches[0]
            analysis = analyze_match_from_db(session, m)
            home_name = m.home_team.name if m.home_team else "Domicile"
            away_name = m.away_team.name if m.away_team else "Extérieur"
            person_names = {mp.person_id: mp.person.full_name for mp in m.players}

        if json_output:
            payload = analysis.to_metrics_dict(include_timeline=timeline)
            payload["home_team"] = {
                "name": home_name,
                "sets_won": analysis.home_team.sets_won,
                "points_for": analysis.home_team.points_for,
                "service_turns": analysis.home_team.service_turns,
                "serves_attempted": analysis.home_team.serves_attempted,
                "break_points": analysis.home_team.break_points,
                "max_service_run": analysis.home_team.max_service_run,
                "timeouts_called": analysis.home_team.timeouts_called,
                "timeouts_effective": analysis.home_team.timeouts_effective,
                **analysis.home_team.to_metrics_dict(),
            }
            payload["away_team"] = {
                "name": away_name,
                "sets_won": analysis.away_team.sets_won,
                "points_for": analysis.away_team.points_for,
                "service_turns": analysis.away_team.service_turns,
                "serves_attempted": analysis.away_team.serves_attempted,
                "break_points": analysis.away_team.break_points,
                "max_service_run": analysis.away_team.max_service_run,
                "timeouts_called": analysis.away_team.timeouts_called,
                "timeouts_effective": analysis.away_team.timeouts_effective,
                **analysis.away_team.to_metrics_dict(),
            }
            payload["players"] = [
                {
                    "person_id": p.person_id,
                    "full_name": person_names.get(p.person_id),
                    "side": p.side.value,
                    "sets_started": p.sets_started,
                    "sets_subbed_in": p.sets_subbed_in,
                    "sets_played": p.sets_played,
                    "service_turns": p.service_turns,
                    "points_won_serving": p.points_won_serving,
                    "max_service_run": p.max_service_run,
                    **p.to_metrics_dict(),
                }
                for p in analysis.players
            ]
            console.print_json(json.dumps(payload, ensure_ascii=False, default=serialize_value))
            return

        hdr = Table.grid(padding=(0, 2))
        hdr.add_column(style="bold cyan", justify="right")
        hdr.add_column()
        hdr.add_row(
            "Match :",
            f"#{m.id} · [bold]{escape(m.code)}[/bold] ({escape(m.season.code)} · {escape(m.pool.code)})",
        )
        hdr.add_row(
            "Affiche :",
            f"[bold]{escape(home_name)}[/bold] {analysis.home_sets} - {analysis.away_sets} "
            f"[bold]{escape(away_name)}[/bold]",
        )
        hdr.add_row("Points totaux :", f"{analysis.home_points} - {analysis.away_points}")
        comeback_tag = " · [yellow]Comeback[/yellow]" if analysis.comeback_match else ""
        hdr.add_row(
            "Déroulé :",
            f"{analysis.timeline_valid_sets}/{analysis.total_sets} sets reconstruits · "
            f"{analysis.lead_changes} changements de leader · {analysis.ties_count} égalités{comeback_tag}",
        )
        console.print(Panel(hdr, title=f"[bold cyan]📊 Analyse Match {escape(m.code)}[/bold cyan]", box=box.ROUNDED))

        comp_tbl = Table(title="Comparatif équipes", box=box.SIMPLE_HEAVY, expand=True)
        comp_tbl.add_column("Indicateur", style="bold cyan")
        comp_tbl.add_column(escape(home_name), justify="right")
        comp_tbl.add_column(escape(away_name), justify="right")
        ht, at = analysis.home_team, analysis.away_team
        comp_tbl.add_row(
            "Services tentés / Break pts",
            f"{ht.serves_attempted} / {ht.break_points}",
            f"{at.serves_attempted} / {at.break_points}",
        )
        comp_tbl.add_row(
            "BP% (Efficacité service)",
            _fmt_pct(ht.break_point_pct),
            _fmt_pct(at.break_point_pct),
        )
        comp_tbl.add_row(
            "SO% (Side-Out immédiat / rally)",
            f"{_fmt_pct(ht.immediate_sideout_pct)} / {_fmt_pct(ht.sideout_rally_pct)}",
            f"{_fmt_pct(at.immediate_sideout_pct)} / {_fmt_pct(at.sideout_rally_pct)}",
        )
        comp_tbl.add_row(
            "Série max (srv / BP) · Moy.",
            f"{ht.max_service_run} srv / +{ht.max_bp_run} BP · {_fmt_num(ht.avg_service_run)}",
            f"{at.max_service_run} srv / +{at.max_bp_run} BP · {_fmt_num(at.avg_service_run)}",
        )
        comp_tbl.add_row(
            "Balles de set (conv. / sauv.)",
            f"{ht.set_points_converted}/{ht.set_points_for} · {ht.set_points_saved}/{ht.set_points_faced}",
            f"{at.set_points_converted}/{at.set_points_for} · {at.set_points_saved}/{at.set_points_faced}",
        )
        comp_tbl.add_row(
            "Balles de match (conv. / sauv.)",
            f"{ht.match_points_converted}/{ht.match_points_for} · {ht.match_points_saved}/{ht.match_points_faced}",
            f"{at.match_points_converted}/{at.match_points_for} · {at.match_points_saved}/{at.match_points_faced}",
        )
        comp_tbl.add_row(
            "Avance max / Remontée max",
            f"+{ht.max_lead} / -{ht.max_deficit_overcome_set}",
            f"+{at.max_lead} / -{at.max_deficit_overcome_set}",
        )
        comp_tbl.add_row(
            "Temps-morts (efficaces/pris)",
            f"{ht.timeouts_effective}/{ht.timeouts_called}",
            f"{at.timeouts_effective}/{at.timeouts_called}",
        )
        comp_tbl.add_row(
            "Remplacements (fermés/total)",
            f"{ht.substitutions_closed}/{ht.substitutions_made}",
            f"{at.substitutions_closed}/{at.substitutions_made}",
        )
        comp_tbl.add_row(
            "Joueurs utilisés / listés",
            f"{ht.players_used}/{ht.players_listed}",
            f"{at.players_used}/{at.players_listed}",
        )
        console.print(comp_tbl)

        stbl = Table(title="Analyse par set", box=box.SIMPLE_HEAVY, expand=True)
        stbl.add_column("Set", style="bold cyan", justify="right")
        stbl.add_column("Score", justify="center")
        stbl.add_column("Durée", justify="right")
        stbl.add_column("1er Srv")
        stbl.add_column("BP% Dom / Ext", justify="right")
        stbl.add_column("FBSO% Dom / Ext", justify="right")
        stbl.add_column("Max Run D/E", justify="right")
        stbl.add_column("Chgts / Égal.", justify="right")
        for s in analysis.sets:
            if s.first_serving_side == Side.HOME:
                srv_lbl = "DOM"
            elif s.first_serving_side == Side.AWAY:
                srv_lbl = "EXT"
            else:
                srv_lbl = "—"
            dur_lbl = f"{s.duration_minutes}m" if s.duration_minutes is not None else "—"
            if not s.timeline.timeline_valid:
                srv_lbl += " [yellow]*[/yellow]"
            stbl.add_row(
                f"S{s.set_number}",
                f"{s.home_score}-{s.away_score}",
                dur_lbl,
                srv_lbl,
                f"{_fmt_pct(s.home.break_point_pct)} / {_fmt_pct(s.away.break_point_pct)}",
                f"{_fmt_pct(s.home.immediate_sideout_pct)} / {_fmt_pct(s.away.immediate_sideout_pct)}",
                f"{s.home.max_service_run} / {s.away.max_service_run}",
                f"{s.lead_changes} / {s.ties_count}",
            )
        console.print(stbl)

        rtbl = Table(title="Efficacité par rotation (P1–P6 : Service & Réception)", box=box.SIMPLE_HEAVY, expand=True)
        rtbl.add_column("Rotation", style="bold cyan")
        rtbl.add_column(f"{escape(home_name)} (BP% · SO% · +/-)", justify="right")
        rtbl.add_column(f"{escape(away_name)} (BP% · SO% · +/-)", justify="right")
        for pos in range(1, 7):
            hr = ht.rotation_stats.get(pos)
            ar = at.rotation_stats.get(pos)
            h_txt = (
                f"{hr.break_points}/{hr.serves_attempted} ({_fmt_pct(hr.break_point_pct)}) · "
                f"SO {_fmt_pct(hr.sideout_pct)} · {hr.point_diff:+d} · max {hr.max_service_run} srv"
                if hr
                else "—"
            )
            a_txt = (
                f"{ar.break_points}/{ar.serves_attempted} ({_fmt_pct(ar.break_point_pct)}) · "
                f"SO {_fmt_pct(ar.sideout_pct)} · {ar.point_diff:+d} · max {ar.max_service_run} srv"
                if ar
                else "—"
            )
            rtbl.add_row(f"P{pos}", h_txt, a_txt)
        console.print(rtbl)

        ptbl = Table(title="Statistiques joueurs du match", box=box.SIMPLE_HEAVY, expand=True)
        ptbl.add_column("Éq.")
        ptbl.add_column("N°", justify="right", style="cyan")
        ptbl.add_column("Joueur")
        ptbl.add_column("Tit/Ent/Sets", justify="right")
        ptbl.add_column("Présence (Temps)", justify="right")
        ptbl.add_column("Srv (Tours)", justify="right")
        ptbl.add_column("BP (BP%)", justify="right", style="green")
        ptbl.add_column("Max srv/BP", justify="right")
        ptbl.add_column("+/- terrain", justify="right")
        sorted_players = sorted(
            analysis.players,
            key=lambda p: (0 if p.side == Side.HOME else 1, -p.points_won_serving, -p.sets_played, p.jersey or 999),
        )
        for p in sorted_players:
            s_lbl = "DOM" if p.side == Side.HOME else "EXT"
            name = escape(person_names.get(p.person_id, f"#{p.person_id}"))
            if p.is_captain:
                name += " [yellow](C)[/yellow]"
            if p.is_libero:
                name += " [cyan](L)[/cyan]"
            if p.is_libero:
                pres_txt = "Inconnu (L)"
            elif p.court_presence_pct is not None:
                t_txt = f" ({p.court_time_minutes:.0f}m)" if p.court_time_minutes is not None else ""
                pres_txt = f"{p.court_presence_pct:.0f}%{t_txt}"
            else:
                pres_txt = "—"
            ptbl.add_row(
                s_lbl,
                str(p.jersey) if p.jersey is not None else "—",
                name,
                f"{p.sets_started}/{p.sets_subbed_in}/{p.sets_played}",
                pres_txt,
                f"{p.serves_attempted} ({p.service_turns})",
                f"{p.points_won_serving} ({_fmt_pct(p.break_point_pct)})",
                f"{p.max_service_run} / +{p.max_bp_run}",
                (
                    f"{p.on_court_point_diff:+d}"
                    if p.lineup_known
                    else (f"{p.team_point_diff_when_started:+d}" if p.sets_started > 0 else "—")
                ),
            )
        console.print(ptbl)

        if timeline:
            for s in analysis.sets:
                if not s.timeline.turns:
                    continue
                ttbl = Table(
                    title=f"Déroulé exact des services — Set {s.set_number} ({s.home_score}-{s.away_score})",
                    box=box.SIMPLE_HEAVY,
                    expand=True,
                )
                ttbl.add_column("#", justify="right", style="dim")
                ttbl.add_column("Équipe")
                ttbl.add_column("Rot.", justify="center")
                ttbl.add_column("Serveur")
                ttbl.add_column("Score début", justify="center")
                ttbl.add_column("Score fin", justify="center")
                ttbl.add_column("BP", justify="right", style="green")
                for t in s.timeline.turns:
                    eq = escape(home_name) if t.side == Side.HOME else escape(away_name)
                    srv_name = person_names.get(t.server_person_id, "") if t.server_person_id else ""
                    srv_lbl = f"#{t.server_jersey or '?'} {srv_name}".strip()
                    ttbl.add_row(
                        str(t.turn_index + 1),
                        eq,
                        f"P{t.rotation_pos}",
                        escape(srv_lbl),
                        f"{t.start_score_home}-{t.start_score_away}",
                        f"{t.end_score_home}-{t.end_score_away}",
                        f"+{t.break_points}" if t.break_points > 0 else "0",
                    )
                console.print(ttbl)
    finally:
        engine.dispose()


def _resolve_person(session: Session, query: str) -> PersonModel:
    q = query.strip()
    persons = list(session.scalars(select(PersonModel).where(PersonModel.licence == q)).all())
    if not persons and q.isdigit():
        by_id = session.scalar(select(PersonModel).where(PersonModel.id == int(q)))
        if by_id is not None:
            persons = [by_id]
    if not persons:
        persons = list(
            session.scalars(select(PersonModel).where(PersonModel.full_name.ilike(f"%{q}%")).limit(15)).all()
        )
    if not persons:
        console.print(f"[red]Aucune personne trouvée pour {query!r}.[/red]")
        raise typer.Exit(code=1)
    if len(persons) > 1:
        console.print(f"[yellow]{len(persons)} personnes correspondent à {query!r} :[/yellow]")
        for p in persons:
            console.print(f"  • id={p.id} · licence={p.licence or '—'} — {p.full_name}")
        raise typer.Exit(code=1)
    return persons[0]


@stats_app.command("player")
def stats_player(
    ctx: typer.Context,
    query: Annotated[str, typer.Argument(help="Nom, licence ou ID d'un joueur.")],
    season: Annotated[str | None, typer.Option("--season", "-s", help="Filtrer par saison (ex: 2025/2026).")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Sortie JSON.")] = False,
) -> None:
    """Afficher les statistiques complètes d'un joueur (matchs, saison, carrière)."""
    engine = _resolve_engine(ctx)
    try:
        sc = normalize_season_code(season) if season else None
        with DatabaseSession(engine) as session:
            person = _resolve_person(session, query)
            data = get_player_summary(session, person.id, season_code=sc)
        if json_output:
            console.print_json(json.dumps(data, ensure_ascii=False, default=serialize_value))
            return

        p_info = _as_dict(data.get("person"))
        car = _as_dict(data.get("career"))
        grid = Table.grid(padding=(0, 2))
        grid.add_column(style="bold cyan", justify="right")
        grid.add_column()
        p_name = str(p_info.get("full_name", ""))
        p_lic = str(p_info.get("licence") or "—")
        grid.add_row("Joueur :", f"[bold]{escape(p_name)}[/bold] (licence {escape(p_lic)})")
        if car:
            cm = _as_dict(car.get("metrics"))
            grid.add_row(
                "Carrière :",
                f"{car['seasons_played']} saison(s) · {car['teams_count']} équipe(s) · "
                f"{car['matches_played']}/{car['matches_listed']} matchs · {car['sets_played']} sets "
                f"({car['sets_started']} tit. / {car['sets_subbed_in']} ent.)",
            )
            cpct = cm.get("court_presence_pct")
            ctime = cm.get("court_time_minutes")
            lib_m = int(cm.get("libero_matches", 0) or 0)
            if cpct is not None:
                presence_str = (
                    f"{_fmt_pct(cpct)} (moy. {_fmt_pct(cm.get('avg_match_presence_pct'))}) · "
                    f"{f'{float(ctime):.1f} min' if ctime is not None else 'durée inc.'}"
                )
            elif lib_m > 0:
                presence_str = f"[yellow]Inconnu (libéro sur {lib_m} m.)[/yellow]"
            else:
                presence_str = "Inconnu"
            dnp = cm.get("matches_dnp")
            full_s = cm.get("matches_full_starter")
            ever_p = cm.get("matches_ever_present")
            sub_o = cm.get("matches_sub_only")
            profile_parts: list[str] = []
            if ever_p is not None:
                profile_parts.append(f"100% présent {ever_p}")
            if full_s is not None:
                profile_parts.append(f"tit. tous sets {full_s}")
            if sub_o is not None:
                profile_parts.append(f"rempl. pur {sub_o}")
            if dnp is not None:
                profile_parts.append(f"DNP {dnp}")
            grid.add_row(
                "Présence :",
                presence_str + (f" · {' / '.join(profile_parts)}" if profile_parts else ""),
            )
            on_diff = cm.get("on_court_point_diff")
            tit_diff = int(cm.get("team_point_diff_when_started", 0))
            diff_str = f"{int(on_diff):+d}" if on_diff is not None else f"{tit_diff:+d} (tit.)"
            subs_in_v = int(cm.get("subs_in", 0) or 0)
            subs_out_v = int(cm.get("subs_out", 0) or 0)
            grid.add_row(
                "Bilan :",
                f"[green]{car['wins']}V[/green] / [red]{car['losses']}D[/red] ({_fmt_pct(cm.get('win_pct'))}) · "
                f"+/- sur terrain {diff_str} · changements +{subs_in_v}/-{subs_out_v} "
                f"(fermés {int(cm.get('closed_subs', 0) or 0)})",
            )
            avg_run = cm.get("avg_service_run")
            avg_run_s = f"{float(avg_run):.2f}" if avg_run is not None else "—"
            mp_p = int(cm.get("serves_under_mp_pressure", 0) or 0)
            mp_s = int(cm.get("serves_under_mp_saved", 0) or 0)
            mp_txt = f" · BDM défendues {mp_s}/{mp_p}" if mp_p > 0 else ""
            max_bp_r = int(cm.get("max_bp_run", 0) or 0)
            grid.add_row(
                "Service :",
                f"{car['points_won_serving']} BP / {car['serves_attempted']} srv "
                f"({_fmt_pct(cm.get('break_point_pct'))}) · max {car['max_service_run']} srv (BP max +{max_bp_r}) · "
                f"moy. {avg_run_s} srv/tour{mp_txt}",
            )
        console.print(Panel(grid, title=f"[bold cyan]🏐 Stats Joueur — {escape(p_name)}[/bold cyan]", box=box.ROUNDED))

        seasons_list = cast(list[dict[str, Any]], data.get("seasons") or [])
        if seasons_list:
            stbl = Table(title="Par saison & équipe", box=box.SIMPLE_HEAVY, expand=True)
            stbl.add_column("Saison")
            stbl.add_column("Poule", style="cyan")
            stbl.add_column("Équipe")
            stbl.add_column("J/L", justify="right")
            stbl.add_column("Prés%", justify="right")
            stbl.add_column("Sets (Tit)", justify="right")
            stbl.add_column("V-D", justify="right")
            stbl.add_column("BP / Srv", justify="right", style="green")
            stbl.add_column("BP%", justify="right")
            stbl.add_column("Max (BP)", justify="right")
            for s in seasons_list:
                sm = _as_dict(s.get("metrics"))
                s_cpct = sm.get("court_presence_pct")
                s_lib = int(sm.get("libero_matches", 0) or 0)
                s_pres = _fmt_pct(s_cpct) if s_cpct is not None else ("Inc.(L)" if s_lib > 0 else "—")
                stbl.add_row(
                    escape(str(s["season"])),
                    escape(str(s["pool_code"])),
                    escape(str(s["team"])),
                    f"{s['matches_played']}/{s['matches_listed']}",
                    s_pres,
                    f"{s['sets_played']} ({sm.get('sets_started', 0)})",
                    f"{sm.get('wins', 0)}-{sm.get('losses', 0)}",
                    f"{s['points_won_serving']} / {sm.get('serves_attempted', 0)}",
                    _fmt_pct(sm.get("break_point_pct")),
                    f"{sm.get('max_service_run', 0)} (+{sm.get('max_bp_run', 0)})",
                )
            console.print(stbl)
    finally:
        engine.dispose()


@stats_app.command("coach")
def stats_coach(
    ctx: typer.Context,
    query: Annotated[str, typer.Argument(help="Nom, licence ou ID d'un coach/officiel.")],
    season: Annotated[str | None, typer.Option("--season", "-s", help="Filtrer par saison.")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Sortie JSON.")] = False,
) -> None:
    """Afficher les statistiques d'un coach / officiel (V/D, tie-breaks, efficacité TM)."""
    engine = _resolve_engine(ctx)
    try:
        sc = normalize_season_code(season) if season else None
        with DatabaseSession(engine) as session:
            person = _resolve_person(session, query)
            data = get_coach_summary(session, person.id, season_code=sc)
        if json_output:
            console.print_json(json.dumps(data, ensure_ascii=False, default=serialize_value))
            return

        p_info = _as_dict(data.get("person"))
        car = _as_dict(data.get("career"))
        p_name = str(p_info.get("full_name", ""))
        p_lic = str(p_info.get("licence") or "—")
        grid = Table.grid(padding=(0, 2))
        grid.add_column(style="bold cyan", justify="right")
        grid.add_column()
        grid.add_row("Coach :", f"[bold]{escape(p_name)}[/bold] (licence {escape(p_lic)})")
        if car:
            cm = _as_dict(car.get("metrics"))
            grid.add_row(
                "Carrière :",
                f"{car['seasons_played']} saison(s) · {car['teams_count']} équipe(s) · {car['matches_coached']} matchs",
            )
            grid.add_row(
                "Bilan :",
                f"[green]{car['wins']}V[/green] / [red]{car['losses']}D[/red] ({_fmt_pct(cm.get('win_pct'))}) · "
                f"Sets {car['sets_won']}:{car['sets_lost']} · "
                f"Tie-breaks {car['tiebreaks_won']}/{car['tiebreaks_played']}",
            )
            grid.add_row(
                "Tactique :",
                f"TM efficaces {car['timeouts_effective']}/{car['timeouts_called']} "
                f"({_fmt_pct(cm.get('timeout_efficiency_pct'))}) · "
                f"Rempl. {car['substitutions_made']} ({_fmt_num(cm.get('subs_per_set'))}/set)",
            )
        else:
            grid.add_row("Info :", "Aucune statistique de coaching trouvée (exécutez `spyke stats compute`).")
        console.print(Panel(grid, title=f"[bold cyan]📋 Stats Coach — {escape(p_name)}[/bold cyan]", box=box.ROUNDED))

        seasons_list = cast(list[dict[str, Any]], data.get("seasons") or [])
        if seasons_list:
            stbl = Table(title="Détail par saison & équipe", box=box.SIMPLE_HEAVY, expand=True)
            stbl.add_column("Saison")
            stbl.add_column("Poule", style="cyan")
            stbl.add_column("Équipe")
            stbl.add_column("M", justify="right")
            stbl.add_column("V-D", justify="right")
            stbl.add_column("Sets", justify="right")
            stbl.add_column("TB", justify="right")
            stbl.add_column("TM Eff.", justify="right", style="green")
            stbl.add_column("Rempl.", justify="right")
            for s in seasons_list:
                sm = _as_dict(s.get("metrics"))
                to_eff_pct = _fmt_pct(sm.get("timeout_efficiency_pct"))
                stbl.add_row(
                    escape(str(s["season"])),
                    escape(str(s["pool_code"])),
                    escape(str(s["team"])),
                    str(s["matches_coached"]),
                    f"{s['wins']}-{s['losses']}",
                    f"{s['sets_won']}:{s['sets_lost']}",
                    f"{s['tiebreaks_won']}/{s['tiebreaks_played']}",
                    f"{s['timeouts_effective']}/{s['timeouts_called']} ({to_eff_pct})",
                    str(s["substitutions_made"]),
                )
            console.print(stbl)
    finally:
        engine.dispose()


@stats_app.command("referee")
def stats_referee(
    ctx: typer.Context,
    query: Annotated[str, typer.Argument(help="Nom, licence ou ID d'un arbitre.")],
    season: Annotated[str | None, typer.Option("--season", "-s", help="Filtrer par saison.")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Sortie JSON.")] = False,
) -> None:
    """Afficher les statistiques d'un arbitre / officiel de table."""
    engine = _resolve_engine(ctx)
    try:
        sc = normalize_season_code(season) if season else None
        with DatabaseSession(engine) as session:
            person = _resolve_person(session, query)
            data = get_referee_summary(session, person.id, season_code=sc)
        if json_output:
            console.print_json(json.dumps(data, ensure_ascii=False, default=serialize_value))
            return

        p_info = _as_dict(data.get("person"))
        car = _as_dict(data.get("career"))
        p_name = str(p_info.get("full_name", ""))
        p_lic = str(p_info.get("licence") or "—")
        grid = Table.grid(padding=(0, 2))
        grid.add_column(style="bold cyan", justify="right")
        grid.add_column()
        grid.add_row("Arbitre :", f"[bold]{escape(p_name)}[/bold] (licence {escape(p_lic)})")
        if car:
            cm = _as_dict(car.get("metrics"))
            grid.add_row(
                "Carrière :",
                f"{car['seasons_played']} saison(s) · {car['matches_officiated']} matchs "
                f"(1er: {car['matches_first_ref']}, 2e: {car['matches_second_ref']}, Marq: {car['matches_scorer']})",
            )
            grid.add_row(
                "Physionomie :",
                f"5 sets: {car['five_set_matches']} ({_fmt_pct(cm.get('tiebreak_pct'))}) · "
                f"Durée moy: {_fmt_num(cm.get('avg_duration_minutes'))} min · Sanctions: {car['sanctions_issued']}",
            )
        console.print(Panel(grid, title=f"[bold cyan]⚖️ Stats Arbitre — {escape(p_name)}[/bold cyan]", box=box.ROUNDED))

        seasons_list = cast(list[dict[str, Any]], data.get("seasons") or [])
        if seasons_list:
            stbl = Table(title="Par saison", box=box.SIMPLE_HEAVY, expand=True)
            stbl.add_column("Saison")
            stbl.add_column("Matchs", justify="right")
            stbl.add_column("1er", justify="right")
            stbl.add_column("2e", justify="right")
            stbl.add_column("Marq.", justify="right")
            stbl.add_column("5 sets", justify="right")
            stbl.add_column("Durée moy", justify="right")
            for s in seasons_list:
                sm = _as_dict(s.get("metrics"))
                stbl.add_row(
                    escape(str(s["season"])),
                    str(s["matches_officiated"]),
                    str(s["matches_first_ref"]),
                    str(s["matches_second_ref"]),
                    str(s["matches_scorer"]),
                    str(s["five_set_matches"]),
                    f"{_fmt_num(sm.get('avg_duration_minutes'))} min",
                )
            console.print(stbl)
    finally:
        engine.dispose()


@stats_app.command("team")
def stats_team(
    ctx: typer.Context,
    query: Annotated[str, typer.Argument(help="ID ou nom d'équipe (TeamSeason).")],
    json_output: Annotated[bool, typer.Option("--json", help="Sortie JSON.")] = False,
) -> None:
    """Afficher les statistiques complètes d'une équipe (classement, BP%/SO%, rotations, joueurs)."""
    engine = _resolve_engine(ctx)
    try:
        q = query.strip()
        with DatabaseSession(engine) as session:
            teams: list[TeamSeasonModel] = []
            if q.isdigit():
                by_id = session.scalar(select(TeamSeasonModel).where(TeamSeasonModel.id == int(q)))
                if by_id is not None:
                    teams = [by_id]
            if not teams:
                teams = list(
                    session.scalars(
                        select(TeamSeasonModel)
                        .where(TeamSeasonModel.name.ilike(f"%{q}%"))
                        .options(selectinload(TeamSeasonModel.season), selectinload(TeamSeasonModel.pool))
                        .limit(15)
                    ).all()
                )
            if not teams:
                console.print(f"[red]Aucune équipe trouvée pour {query!r}.[/red]")
                raise typer.Exit(code=1)
            if len(teams) > 1:
                console.print(f"[yellow]{len(teams)} équipes correspondent à {query!r} :[/yellow]")
                for t in teams:
                    console.print(f"  • id={t.id} · {t.name} ({t.season.code}, poule {t.pool.code})")
                raise typer.Exit(code=1)
            data = get_team_season_summary(session, teams[0].id)

        if json_output:
            console.print_json(json.dumps(data, ensure_ascii=False, default=serialize_value))
            return

        ts_info = _as_dict(data.get("team_season"))
        st = _as_dict(data.get("season_stats"))
        t_name = str(ts_info.get("name", ""))
        grid = Table.grid(padding=(0, 2))
        grid.add_column(style="bold cyan", justify="right")
        grid.add_column()
        grid.add_row("Équipe :", f"[bold]{escape(t_name)}[/bold] (#{ts_info['id']})")
        grid.add_row(
            "Contexte :",
            f"{escape(str(ts_info['season']))} · {escape(str(ts_info['pool_code']))} — "
            f"{escape(str(ts_info['competition']))}",
        )
        if st:
            m = _as_dict(st.get("metrics"))
            grid.add_row(
                "Bilan :",
                f"{st['matches_played']} MJ · [green]{st['wins']}V[/green] / [red]{st['losses']}D[/red] "
                f"({m.get('ranking_points', 0)} pts FFVB · {_fmt_pct(m.get('win_pct'))}) · "
                f"Sets {st['sets_won']}:{st['sets_lost']} · Pts {st['points_for']}:{st['points_against']}",
            )
            grid.add_row(
                "Dom / Ext / TB :",
                f"Dom {m.get('home_wins', 0)}-{m.get('home_losses', 0)} · "
                f"Ext {m.get('away_wins', 0)}-{m.get('away_losses', 0)} · "
                f"5e sets {m.get('tiebreaks_won', 0)}/{m.get('tiebreaks_played', 0)}",
            )
            grid.add_row(
                "Service / Réc. :",
                f"BP% {_fmt_pct(m.get('break_point_pct'))} · FBSO% {_fmt_pct(m.get('immediate_sideout_pct'))} · "
                f"SO% {_fmt_pct(m.get('sideout_rally_pct'))} · Max série {m.get('max_service_run', 0)}",
            )
            grid.add_row(
                "Coaching :",
                f"TM eff. {m.get('timeouts_effective', 0)}/{m.get('timeouts_called', 0)} "
                f"({_fmt_pct(m.get('timeout_efficiency_pct'))}) · Série V en cours: {m.get('current_win_streak', 0)} "
                f"(max {m.get('best_win_streak', 0)})",
            )
        console.print(Panel(grid, title=f"[bold cyan]👕 Stats Équipe — {escape(t_name)}[/bold cyan]", box=box.ROUNDED))

        players_list = cast(list[dict[str, Any]], data.get("players") or [])
        if players_list:
            ptbl = Table(title="Bilan des joueurs de l'équipe", box=box.SIMPLE_HEAVY, expand=True)
            ptbl.add_column("Joueur")
            ptbl.add_column("J/L", justify="right")
            ptbl.add_column("Sets", justify="right")
            ptbl.add_column("BP / Srv", justify="right", style="green")
            ptbl.add_column("BP%", justify="right")
            ptbl.add_column("Max", justify="right")
            for pl in players_list[:20]:
                pm = _as_dict(pl.get("metrics"))
                ptbl.add_row(
                    escape(str(pl["full_name"])),
                    f"{pl['matches_played']}/{pl['matches_listed']}",
                    str(pl["sets_played"]),
                    f"{pl['points_won_serving']} / {pm.get('serves_attempted', 0)}",
                    _fmt_pct(pm.get("break_point_pct")),
                    str(pm.get("max_service_run", 0)),
                )
            console.print(ptbl)
    finally:
        engine.dispose()


@stats_app.command("club")
def stats_club(
    ctx: typer.Context,
    query: Annotated[str, typer.Argument(help="Code FFVB, nom ou ID du club.")],
    season: Annotated[str | None, typer.Option("--season", "-s", help="Filtrer par saison.")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Sortie JSON.")] = False,
) -> None:
    """Afficher les statistiques globales et saisonnières d'un club."""
    engine = _resolve_engine(ctx)
    try:
        sc = normalize_season_code(season) if season else None
        q = query.strip()
        with DatabaseSession(engine) as session:
            clubs = list(session.scalars(select(ClubModel).where(ClubModel.code_ffvb == q)).all())
            if not clubs and q.isdigit():
                by_id = session.scalar(select(ClubModel).where(ClubModel.id == int(q)))
                if by_id is not None:
                    clubs = [by_id]
            if not clubs:
                clubs = list(session.scalars(select(ClubModel).where(ClubModel.name.ilike(f"%{q}%")).limit(15)).all())
            if not clubs:
                console.print(f"[red]Aucun club trouvé pour {query!r}.[/red]")
                raise typer.Exit(code=1)
            if len(clubs) > 1:
                for c in clubs:
                    console.print(f"  • id={c.id} · {c.code_ffvb} — {c.name}")
                raise typer.Exit(code=1)
            data = get_club_summary(session, clubs[0].id, season_code=sc)

        if json_output:
            console.print_json(json.dumps(data, ensure_ascii=False, default=serialize_value))
            return

        c_info = _as_dict(data.get("club"))
        ov = _as_dict(data.get("overall"))
        c_code = str(c_info.get("code_ffvb", ""))
        c_name = str(c_info.get("name", ""))
        grid = Table.grid(padding=(0, 2))
        grid.add_column(style="bold cyan", justify="right")
        grid.add_column()
        grid.add_row("Club :", f"[bold]{escape(c_name)}[/bold] ({escape(c_code)})")
        if ov:
            om = _as_dict(ov.get("metrics"))
            grid.add_row(
                "Global :",
                f"{ov['seasons_played']} saison(s) · {ov['teams_count']} équipe(s) · "
                f"{ov['matches_played']} MJ · [green]{ov['wins']}V[/green]/[red]{ov['losses']}D[/red] "
                f"({_fmt_pct(om.get('win_pct'))}) · Sets {ov['sets_won']}:{ov['sets_lost']}",
            )
            grid.add_row(
                "Service / Réc. :",
                f"BP% {_fmt_pct(om.get('break_point_pct'))} · FBSO% {_fmt_pct(om.get('immediate_sideout_pct'))}",
            )
        console.print(Panel(grid, title=f"[bold cyan]🏛 Stats Club — {escape(c_code)}[/bold cyan]", box=box.ROUNDED))

        seasons_list = cast(list[dict[str, Any]], data.get("seasons") or [])
        if seasons_list:
            stbl = Table(title="Par saison", box=box.SIMPLE_HEAVY, expand=True)
            stbl.add_column("Saison")
            stbl.add_column("Équipes", justify="right")
            stbl.add_column("Joueurs", justify="right")
            stbl.add_column("Coachs", justify="right")
            stbl.add_column("V-D", justify="right")
            stbl.add_column("BP%", justify="right")
            stbl.add_column("FBSO%", justify="right")
            for s in seasons_list:
                sm = _as_dict(s.get("metrics"))
                stbl.add_row(
                    escape(str(s["season"])),
                    str(s["teams_count"]),
                    str(s["unique_players"]),
                    str(s["unique_coaches"]),
                    f"{s['wins']}-{s['losses']}",
                    _fmt_pct(sm.get("break_point_pct")),
                    _fmt_pct(sm.get("immediate_sideout_pct")),
                )
            console.print(stbl)
    finally:
        engine.dispose()


@stats_app.command("pool")
def stats_pool(
    ctx: typer.Context,
    query: Annotated[str, typer.Argument(help="Code poule (ex: SMA), nom ou ID.")],
    json_output: Annotated[bool, typer.Option("--json", help="Sortie JSON.")] = False,
) -> None:
    """Afficher les statistiques, le classement FFVB et les meilleurs serveurs d'une poule."""
    engine = _resolve_engine(ctx)
    try:
        q = query.strip()
        with DatabaseSession(engine) as session:
            pools = list(session.scalars(select(PoolModel).where(PoolModel.code == q.upper())).all())
            if not pools and q.isdigit():
                by_id = session.scalar(select(PoolModel).where(PoolModel.id == int(q)))
                if by_id is not None:
                    pools = [by_id]
            if not pools:
                pools = list(session.scalars(select(PoolModel).where(PoolModel.name.ilike(f"%{q}%")).limit(15)).all())
            if not pools:
                console.print(f"[red]Aucune poule trouvée pour {query!r}.[/red]")
                raise typer.Exit(code=1)
            if len(pools) > 1:
                for p in pools:
                    console.print(f"  • id={p.id} · {p.code} — {p.name}")
                raise typer.Exit(code=1)
            data = get_pool_summary(session, pools[0].id)

        if json_output:
            console.print_json(json.dumps(data, ensure_ascii=False, default=serialize_value))
            return

        p_info = _as_dict(data.get("pool"))
        st = _as_dict(data.get("stats"))
        p_code = str(p_info.get("code", ""))
        grid = Table.grid(padding=(0, 2))
        grid.add_column(style="bold cyan", justify="right")
        grid.add_column()
        grid.add_row("Poule :", f"[bold]{escape(p_code)}[/bold] — {escape(str(p_info.get('name', '')))}")
        grid.add_row(
            "Contexte :",
            f"{escape(str(p_info['season']))} · {escape(str(p_info['organizer']))} · "
            f"{escape(str(p_info['division']))}",
        )
        if st:
            m = _as_dict(st.get("metrics"))
            grid.add_row(
                "Volumes :",
                f"{st['teams_count']} équipes · {st['matches_played']}/{st['matches_total']} matchs joués · "
                f"FDME {st['fdme_count']} ({_fmt_pct(m.get('fdme_coverage_pct'))}) · "
                f"{m.get('unique_players', 0)} joueurs",
            )
            grid.add_row(
                "Physionomie :",
                f"Tie-breaks {st['tiebreak_matches']} ({_fmt_pct(m.get('tiebreak_pct'))}) · "
                f"Dom {_fmt_pct(m.get('home_win_pct'))} · Sets serrés {_fmt_pct(m.get('close_sets_pct'))} · "
                f"Durée moy. {_fmt_num(st['avg_duration_minutes'])} min",
            )
            grid.add_row(
                "Benchmarks :",
                f"BP% moy {_fmt_pct(m.get('avg_break_point_pct'))} · "
                f"FBSO% moy {_fmt_pct(m.get('avg_immediate_sideout_pct'))} · "
                f"Max série {m.get('max_service_run', 0)}",
            )
        console.print(Panel(grid, title=f"[bold cyan]🏆 Stats Poule — {escape(p_code)}[/bold cyan]", box=box.ROUNDED))

        standings_list = cast(list[dict[str, Any]], data.get("standings") or [])
        if standings_list:
            ctbl = Table(title="Classement & profil tactique", box=box.SIMPLE_HEAVY, expand=True)
            ctbl.add_column("#", justify="right", style="dim")
            ctbl.add_column("Équipe", style="bold")
            ctbl.add_column("Pts", justify="right", style="bold cyan")
            ctbl.add_column("MJ", justify="right")
            ctbl.add_column("V-D", justify="right")
            ctbl.add_column("Sets", justify="right")
            ctbl.add_column("BP%", justify="right")
            ctbl.add_column("FBSO%", justify="right")
            for row in standings_list:
                rm = _as_dict(row.get("metrics"))
                ctbl.add_row(
                    str(row["rank"]),
                    escape(str(row["team"])),
                    str(row["ranking_points"]),
                    str(row["matches_played"]),
                    f"{row['wins']}-{row['losses']}",
                    f"{row['sets_won']}:{row['sets_lost']}",
                    _fmt_pct(rm.get("break_point_pct")),
                    _fmt_pct(rm.get("immediate_sideout_pct")),
                )
            console.print(ctbl)

        top_servers = cast(list[dict[str, Any]], data.get("top_servers") or [])
        if top_servers:
            ltbl = Table(title="Meilleurs serveurs (Break Points)", box=box.SIMPLE_HEAVY, expand=True)
            ltbl.add_column("Joueur")
            ltbl.add_column("Équipe")
            ltbl.add_column("Sets", justify="right")
            ltbl.add_column("BP / Srv", justify="right", style="green")
            ltbl.add_column("BP%", justify="right")
            ltbl.add_column("Max", justify="right")
            for srv in top_servers:
                sm = _as_dict(srv.get("metrics"))
                ltbl.add_row(
                    escape(str(srv["full_name"])),
                    escape(str(srv["team"])),
                    str(srv["sets_played"]),
                    f"{srv['points_won_serving']} / {sm.get('serves_attempted', 0)}",
                    _fmt_pct(sm.get("break_point_pct")),
                    str(sm.get("max_service_run", 0)),
                )
            console.print(ltbl)
    finally:
        engine.dispose()


@stats_app.command("competition")
def stats_competition(
    ctx: typer.Context,
    query: Annotated[str, typer.Argument(help="Nom ou ID d'une compétition.")],
    json_output: Annotated[bool, typer.Option("--json", help="Sortie JSON.")] = False,
) -> None:
    """Afficher les statistiques agrégées d'une compétition."""
    engine = _resolve_engine(ctx)
    try:
        q = query.strip()
        with DatabaseSession(engine) as session:
            comps: list[CompetitionModel] = []
            if q.isdigit():
                by_id = session.scalar(select(CompetitionModel).where(CompetitionModel.id == int(q)))
                if by_id is not None:
                    comps = [by_id]
            if not comps:
                comps = list(
                    session.scalars(
                        select(CompetitionModel).where(CompetitionModel.name.ilike(f"%{q}%")).limit(15)
                    ).all()
                )
            if not comps:
                console.print(f"[red]Aucune compétition trouvée pour {query!r}.[/red]")
                raise typer.Exit(code=1)
            if len(comps) > 1:
                for c in comps:
                    console.print(f"  • id={c.id} · {c.name}")
                raise typer.Exit(code=1)
            data = get_competition_summary(session, comps[0].id)

        if json_output:
            console.print_json(json.dumps(data, ensure_ascii=False, default=serialize_value))
            return

        c_info = _as_dict(data.get("competition"))
        st = _as_dict(data.get("stats"))
        grid = Table.grid(padding=(0, 2))
        grid.add_column(style="bold cyan", justify="right")
        grid.add_column()
        grid.add_row(
            "Compétition :",
            f"[bold]{escape(str(c_info['name']))}[/bold] ({escape(str(c_info['season']))} · "
            f"{escape(str(c_info['organizer']))})",
        )
        if st:
            m = _as_dict(st.get("metrics"))
            grid.add_row(
                "Volumes :",
                f"{st['pools_count']} poules · {st['teams_count']} équipes · {st['clubs_count']} clubs · "
                f"{st['unique_players']} joueurs",
            )
            grid.add_row(
                "Matchs :",
                f"{st['matches_played']}/{st['matches_total']} joués · FDME {st['fdme_count']} "
                f"({_fmt_pct(m.get('fdme_coverage_pct'))})",
            )
            grid.add_row(
                "Indicateurs :",
                f"Tie-breaks {_fmt_pct(m.get('tiebreak_pct'))} · Dom {_fmt_pct(m.get('home_win_pct'))} · "
                f"BP% {_fmt_pct(m.get('avg_break_point_pct'))}",
            )
        console.print(
            Panel(grid, title=f"[bold cyan]🥇 Stats Compétition #{c_info['id']}[/bold cyan]", box=box.ROUNDED)
        )
    finally:
        engine.dispose()


@stats_app.command("entity")
def stats_entity(
    ctx: typer.Context,
    query: Annotated[str, typer.Argument(help="Code FFVB (ex: PTRA69, LIRA), nom ou ID d'une entité.")],
    season: Annotated[str | None, typer.Option("--season", "-s", help="Filtrer par saison.")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Sortie JSON.")] = False,
) -> None:
    """Afficher les statistiques globales et par saison d'une entité FFVB."""
    engine = _resolve_engine(ctx)
    try:
        sc = normalize_season_code(season) if season else None
        q = query.strip()
        with DatabaseSession(engine) as session:
            ents = list(session.scalars(select(EntityModel).where(EntityModel.code_ffvb == q.upper())).all())
            if not ents and q.isdigit():
                by_id = session.scalar(select(EntityModel).where(EntityModel.id == int(q)))
                if by_id is not None:
                    ents = [by_id]
            if not ents:
                ents = list(
                    session.scalars(select(EntityModel).where(EntityModel.name.ilike(f"%{q}%")).limit(15)).all()
                )
            if not ents:
                console.print(f"[red]Aucune entité trouvée pour {query!r}.[/red]")
                raise typer.Exit(code=1)
            if len(ents) > 1:
                for e in ents:
                    console.print(f"  • id={e.id} · {e.code_ffvb} — {e.name}")
                raise typer.Exit(code=1)
            data = get_entity_summary(session, ents[0].id, season_code=sc)

        if json_output:
            console.print_json(json.dumps(data, ensure_ascii=False, default=serialize_value))
            return

        e_info = _as_dict(data.get("entity"))
        ov = _as_dict(data.get("overall"))
        e_code = str(e_info.get("code_ffvb", ""))
        grid = Table.grid(padding=(0, 2))
        grid.add_column(style="bold cyan", justify="right")
        grid.add_column()
        grid.add_row(
            "Entité :",
            f"[bold]{escape(e_code)}[/bold] — {escape(str(e_info['name']))} ({escape(str(e_info['echelon']))})",
        )
        if ov:
            om = _as_dict(ov.get("metrics"))
            grid.add_row(
                "Global :",
                f"{ov['seasons_count']} saison(s) · {ov['competitions_count']} comp. · {ov['pools_count']} poules · "
                f"{ov['teams_count']} équipes · {ov['unique_players']} joueurs",
            )
            grid.add_row(
                "Matchs :",
                f"{ov['matches_played']}/{ov['matches_total']} joués · FDME {ov['fdme_count']} "
                f"({_fmt_pct(om.get('fdme_coverage_pct'))})",
            )
            grid.add_row(
                "Indicateurs :",
                f"Dom {_fmt_pct(om.get('home_win_pct'))} · Tie-breaks {_fmt_pct(om.get('tiebreak_pct'))} · "
                f"BP% {_fmt_pct(om.get('avg_break_point_pct'))}",
            )
        console.print(Panel(grid, title=f"[bold cyan]🏢 Stats Entité — {escape(e_code)}[/bold cyan]", box=box.ROUNDED))
    finally:
        engine.dispose()


@stats_app.command("anomalies")
def stats_anomalies(
    ctx: typer.Context,
    category: Annotated[str | None, typer.Option("--category", "-c", help="Filtrer par catégorie d'anomalie.")] = None,
    status: Annotated[
        str | None, typer.Option("--status", help="Filtrer par statut (DETECTED/CORRECTED/EXCLUDED).")
    ] = None,
    season: Annotated[str | None, typer.Option("--season", "-s", help="Filtrer par saison.")] = None,
    query: Annotated[str | None, typer.Option("--query", "-q", help="Recherche sur code match ou description.")] = None,
    limit: Annotated[int, typer.Option("--limit", "-n", help="Nombre de lignes à afficher.")] = 30,
    apply_fixes: Annotated[
        bool,
        typer.Option("--apply-fixes", help="Corriger automatiquement les dates factices et scores 0/0 marqués joués."),
    ] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Sortie JSON.")] = False,
) -> None:
    """Afficher le journal des incohérences détectées et des corrections appliquées (FDME & calendriers)."""
    engine = _resolve_engine(ctx)
    try:
        init_database(engine)
        sc = normalize_season_code(season) if season else None
        with DatabaseSession(engine) as session:
            fix_res = apply_database_anomaly_fixes(session) if apply_fixes else None
            data = get_data_anomalies_summary(
                session,
                category=category,
                status=status,
                season=sc,
                q=query,
                page=1,
                per_page=max(1, min(limit, 200)),
            )

        if json_output:
            if fix_res is not None:
                data["applied_fixes"] = fix_res
            console.print_json(json.dumps(data, ensure_ascii=False, default=serialize_value))
            return

        if fix_res is not None:
            console.print(
                f"[green]✓ Corrections appliquées : {fix_res['zero_score_fixed']} scores 0/0, "
                f"{fix_res['dummy_dates_fixed']} dates factices.[/green]"
            )

        summary = _as_dict(data.get("summary"))
        by_st = _as_dict(summary.get("by_status"))
        grid = Table.grid(padding=(0, 2))
        grid.add_column(style="bold cyan", justify="right")
        grid.add_column()
        grid.add_row("Total journalisé :", f"{int(summary.get('total_all', 0)):,}")
        grid.add_row(
            "Par statut :",
            f"Corrigées: {int(by_st.get('CORRECTED', 0)):,} · "
            f"Exclues des stats: {int(by_st.get('EXCLUDED', 0)):,} · "
            f"Détectées: {int(by_st.get('DETECTED', 0)):,}",
        )
        console.print(
            Panel(grid, title="[bold cyan]🩺 Journal Qualité & Corrections FDME[/bold cyan]", box=box.ROUNDED)
        )

        by_cat = cast(list[dict[str, Any]], summary.get("by_category") or [])
        if by_cat:
            ctbl = Table(title="Répartition par catégorie", box=box.SIMPLE_HEAVY, expand=True)
            ctbl.add_column("Catégorie", style="bold cyan")
            ctbl.add_column("Occurrences", justify="right", style="yellow")
            for c in by_cat:
                ctbl.add_row(escape(str(c["category"])), f"{int(c['count']):,}")
            console.print(ctbl)

        items = cast(list[dict[str, Any]], data.get("items") or [])
        if items:
            itbl = Table(title=f"Détails ({len(items)}/{data['total']})", box=box.SIMPLE_HEAVY, expand=True)
            itbl.add_column("Statut")
            itbl.add_column("Catégorie", style="cyan")
            itbl.add_column("Match")
            itbl.add_column("Saison")
            itbl.add_column("Avant → Après")
            itbl.add_column("Description")
            for it in items:
                orig = str(it.get("original_value") or "—")
                corr = str(it.get("corrected_value") or "—")
                itbl.add_row(
                    escape(str(it["status"])),
                    escape(str(it["category"])),
                    escape(str(it.get("match_code") or "—")),
                    escape(str(it.get("season_code") or "—")),
                    escape(f"{orig} → {corr}"),
                    escape(str(it["description"])),
                )
            console.print(itbl)
    finally:
        engine.dispose()
