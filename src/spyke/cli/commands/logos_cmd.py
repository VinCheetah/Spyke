"""Sous-commandes CLI ``spyke logos`` pour enrichir, tester et vérifier les logos de clubs."""

from __future__ import annotations

import json
import os
import threading
import webbrowser
from dataclasses import asdict
from typing import Annotated, Any, Literal, cast

import typer
import uvicorn
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from spyke.application.logos import ClubLogoService, LogoSourceFilter
from spyke.cli.shared.progress import format_duration, track_facet_progress
from spyke.config import settings
from spyke.infrastructure.database.session import DatabaseSession, database_url, get_engine, init_database

console = Console()

logos_app = typer.Typer(
    name="logos",
    help="Collecter, tester et vérifier les logos des clubs FFVB (Volleybox + sites officiels).",
    no_args_is_help=True,
)


@logos_app.command("sync")
def logos_sync(
    source: Annotated[
        Literal["all", "volleybox", "website"],
        typer.Option("--source", "-s", help="Source à interroger (all, volleybox, website)."),
    ] = "all",
    limit: Annotated[
        int | None,
        typer.Option("--limit", "-l", min=1, help="Nombre maximal de clubs à traiter."),
    ] = None,
    refresh: Annotated[
        bool,
        typer.Option("--refresh", help="Forcer le rafraîchissement du cache Volleybox."),
    ] = False,
    no_details: Annotated[
        bool,
        typer.Option("--no-details", help="Désactiver la vérification croisée des pages Volleybox ambiguës."),
    ] = False,
    only_missing: Annotated[
        bool,
        typer.Option("--only-missing", help="Ne traiter que les clubs sans logo ou manquants."),
    ] = False,
    force_verified: Annotated[
        bool,
        typer.Option("--force-verified", help="Réévaluer même les clubs déjà validés ou rejetés."),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Simuler le matching sans modifier la base ni télécharger d'images."),
    ] = False,
    url: Annotated[
        str | None,
        typer.Option("--url", help="URL SQLAlchemy cible."),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Afficher au format JSON.")] = False,
) -> None:
    """Enrichir les logos de clubs depuis Volleybox et les sites officiels FFVB."""
    engine = get_engine(url)
    try:
        init_database(engine)
        with (
            DatabaseSession(engine) as session,
            track_facet_progress(
                console,
                phase_labels={
                    "cache_restore": "Cache auxiliaire clubs",
                    "volleybox_match": "Matching Volleybox",
                    "volleybox_details": "Fiches Volleybox ambiguës",
                    "probe_and_download": "Sites web & téléchargements",
                },
                disable=json_output,
            ) as (_progress, tracker),
        ):
            svc = ClubLogoService(session)
            chosen_source: LogoSourceFilter = source
            report = svc.sync(
                source=chosen_source,
                limit=limit,
                refresh=refresh,
                fetch_details=not no_details,
                only_missing=only_missing,
                force_verified=force_verified,
                dry_run=dry_run,
                on_progress=tracker.callback,
            )

        if json_output:
            console.print_json(json.dumps(asdict(report), ensure_ascii=False))
            return

        tbl = Table(box=box.SIMPLE_HEAVY, expand=True)
        tbl.add_column("Métrique", style="bold cyan")
        tbl.add_column("Valeur", justify="right", style="green")
        tbl.add_row("Source", report.source)
        tbl.add_row("Mode", "Simulation (--dry-run)" if report.dry_run else "Persistance active")
        tbl.add_row("Durée", format_duration(report.duration_s))
        tbl.add_row("Clubs en base", f"{report.total_clubs:,}")
        tbl.add_row("Restaurés du cache auxiliaire", f"{report.restored_from_cache:,}")
        tbl.add_row("Clubs traités", f"{report.processed:,}")
        tbl.add_row("Ignorés (verrouillés/existants)", f"{report.skipped_locked:,}")
        tbl.add_row("Sites web servis depuis cache", f"{report.website_cache_hits:,}")
        tbl.add_row("Matchs automatiques (AUTO)", f"{report.auto_matched:,}")
        tbl.add_row("À vérifier manuellement (REVIEW)", f"{report.needs_review:,}")
        tbl.add_row("Sans correspondance (MISSING)", f"{report.missing:,}")
        if report.download_failures:
            tbl.add_row("Échecs téléchargement/validation", f"{report.download_failures:,}")
        if report.by_source:
            tbl.add_row(
                "Répartition par source",
                ", ".join(f"{k}: {v:,}" for k, v in sorted(report.by_source.items())),
            )
        console.print(Panel(tbl, title="[bold cyan]🖼️ Collecte des logos clubs terminée[/bold cyan]", box=box.ROUNDED))
    finally:
        if url is not None:
            engine.dispose()


@logos_app.command("test")
def logos_test(
    query: Annotated[
        str,
        typer.Argument(help="ID club, code FFVB (ex: 0061234) ou nom/ville à tester."),
    ],
    live: Annotated[
        bool,
        typer.Option("--live/--no-live", help="Interroger aussi le site web officiel du club en direct."),
    ] = True,
    url: Annotated[
        str | None,
        typer.Option("--url", help="URL SQLAlchemy cible."),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Afficher au format JSON.")] = False,
) -> None:
    """Tester en direct le matching et l'extraction de logos sur un ou plusieurs clubs."""
    engine = get_engine(url)
    try:
        with DatabaseSession(engine) as session:
            svc = ClubLogoService(session)
            results = svc.test_club(query, live=live)

        if json_output:
            console.print_json(json.dumps(results, ensure_ascii=False))
            return

        if not results:
            console.print(f"[yellow]Aucun club trouvé pour '{query}'.[/yellow]")
            raise typer.Exit(code=1)

        for item in results:
            tbl = Table(box=box.SIMPLE_HEAVY, expand=True)
            tbl.add_column("#", style="dim", width=3)
            tbl.add_column("Source", style="cyan")
            tbl.add_column("Confiance", justify="right")
            tbl.add_column("Détails / Raison")
            tbl.add_column("URL")

            for idx, cand in enumerate(item["candidates"], start=1):
                ext = (
                    f"{cand['external_name']} ({cand['external_city']})"
                    if cand.get("external_name")
                    else cand.get("kind", "")
                )
                tbl.add_row(
                    str(idx),
                    str(cand["source"]),
                    f"{float(cand['confidence']) * 100:.0f}%",
                    f"{ext} · {cand['reason']}".strip(" ·"),
                    str(cand["url"])[:80],
                )
            if not item["candidates"]:
                tbl.add_row("—", "—", "—", "Aucun candidat trouvé", "—")

            meta = item["image_meta"]
            meta_txt = f"{meta['width']}x{meta['height']} {meta['mime']}" if meta else "non téléchargée"
            header = (
                f"[bold]{item['name']}[/bold] ({item['code_ffvb']}) · "
                f"{item['city'] or '—'} ({item['department'] or '—'})\n"
                f"Statut prédit : [bold green]{item['predicted_status']}[/bold green] · "
                f"Statut actuel : {item['current_status'] or '—'} · Image : {meta_txt}"
            )
            console.print(Panel(tbl, title=header, box=box.ROUNDED))
    finally:
        if url is not None:
            engine.dispose()


@logos_app.command("status")
def logos_status(
    url: Annotated[
        str | None,
        typer.Option("--url", help="URL SQLAlchemy cible."),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Afficher au format JSON.")] = False,
) -> None:
    """Afficher la couverture actuelle des logos de clubs par statut, source et échelon."""
    engine = get_engine(url)
    try:
        with DatabaseSession(engine) as session:
            svc = ClubLogoService(session)
            summary = svc.status_summary()

        if json_output:
            console.print_json(json.dumps(summary, ensure_ascii=False))
            return

        tbl = Table(box=box.SIMPLE_HEAVY, expand=True)
        tbl.add_column("Catégorie", style="bold cyan")
        tbl.add_column("Détail", justify="right", style="green")
        tbl.add_row("Total clubs", f"{summary['total_clubs']:,}")
        for st in ("VERIFIED", "IMPROVABLE", "AUTO", "REVIEW", "REJECTED", "MISSING"):
            cnt = summary["by_status"].get(st, 0)
            pct = (cnt / summary["total_clubs"] * 100.0) if summary["total_clubs"] else 0.0
            tbl.add_row(f"Statut {st}", f"{cnt:,} ({pct:.1f}%)")
        if summary["by_source"]:
            tbl.add_row(
                "Sources actives",
                ", ".join(f"{k}: {v:,}" for k, v in sorted(summary["by_source"].items())),
            )
        cache_info = cast(dict[str, Any], summary.get("cache") or {})
        if cache_info.get("enabled"):
            clubs_total = int(cache_info.get("clubs_total") or 0)
            website_probes = int(cache_info.get("website_probes") or 0)
            tbl.add_row(
                "Cache auxiliaire clubs",
                f"{clubs_total:,} clubs · {website_probes:,} sites",
            )

        ech_tbl = Table(box=box.SIMPLE_HEAVY, expand=True)
        ech_tbl.add_column("Échelon max", style="bold cyan")
        ech_tbl.add_column("Clubs", justify="right")
        ech_tbl.add_column("Avec logo (AUTO+VERIF+AMÉLIOR.)", justify="right", style="green")
        ech_tbl.add_column("À vérifier (REVIEW)", justify="right", style="yellow")
        for ech in ("NATIONAL", "REGIONAL", "DEPARTEMENTAL", "SANS_COMPETITION"):
            b = summary["by_echelon"].get(ech)
            if not b:
                continue
            pct = (b["with_logo"] / b["total"] * 100.0) if b["total"] else 0.0
            ech_tbl.add_row(ech, f"{b['total']:,}", f"{b['with_logo']:,} ({pct:.1f}%)", f"{b['review']:,}")

        console.print(Panel(tbl, title="[bold cyan]📊 Couverture globale des logos[/bold cyan]", box=box.ROUNDED))
        console.print(Panel(ech_tbl, title="[bold cyan]🏆 Couverture par échelon FFVB[/bold cyan]", box=box.ROUNDED))
    finally:
        if url is not None:
            engine.dispose()


@logos_app.command("optimize")
def logos_optimize(
    remove_bg: Annotated[
        bool,
        typer.Option("--remove-bg/--no-remove-bg", help="Activer l'effacement sûr des fonds uniformes."),
    ] = True,
    limit: Annotated[
        int | None,
        typer.Option("--limit", "-l", min=1, help="Nombre maximal de logos à optimiser."),
    ] = None,
    url: Annotated[
        str | None,
        typer.Option("--url", help="URL SQLAlchemy cible."),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Afficher au format JSON.")] = False,
) -> None:
    """Redimensionner, recadrer et nettoyer l'arrière-plan des logos déjà téléchargés."""
    engine = get_engine(url)
    try:
        with DatabaseSession(engine) as session:
            svc = ClubLogoService(session)
            stats = svc.optimize_existing_logos(remove_bg=remove_bg, limit=limit)

        if json_output:
            console.print_json(json.dumps(stats, ensure_ascii=False))
            return

        before_kb = stats["bytes_before"] / 1024.0
        after_kb = stats["bytes_after"] / 1024.0
        tbl = Table(box=box.SIMPLE_HEAVY, expand=True)
        tbl.add_column("Métrique", style="bold cyan")
        tbl.add_column("Valeur", justify="right", style="green")
        tbl.add_row("Logos optimisés", f"{stats['processed']:,}")
        tbl.add_row("Avec transparence", f"{stats['alpha_count']:,}")
        tbl.add_row("Taille avant", f"{before_kb:,.1f} Ko")
        tbl.add_row("Taille après", f"{after_kb:,.1f} Ko")
        console.print(Panel(tbl, title="[bold cyan]✨ Optimisation des logos terminée[/bold cyan]", box=box.ROUNDED))
    finally:
        if url is not None:
            engine.dispose()


@logos_app.command("review")
def logos_review(
    host: Annotated[
        str,
        typer.Option("--host", "-h", help="Adresse d'écoute du studio de vérification."),
    ] = settings.web_host,
    port: Annotated[
        int,
        typer.Option("--port", "-p", min=1, max=65535, help="Port d'écoute HTTP (défaut : 8090)."),
    ] = 8090,
    url: Annotated[
        str | None,
        typer.Option("--url", help="URL SQLAlchemy cible."),
    ] = None,
    open_browser: Annotated[
        bool,
        typer.Option("--open", help="Ouvrir automatiquement le studio dans le navigateur."),
    ] = False,
    reload: Annotated[
        bool,
        typer.Option("--reload", help="Activer le rechargement automatique (développement)."),
    ] = False,
) -> None:
    """Lancer l'interface dédiée et autonome de vérification des logos de clubs."""
    if url:
        os.environ["SPYKE_DATABASE_URL"] = url

    target_db = database_url()
    display_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
    studio_url = f"http://{display_host}:{port}"

    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", justify="right")
    grid.add_column()
    grid.add_row("Studio Logos :", f"[bold green]{studio_url}[/bold green]")
    grid.add_row("Écoute :", f"{host}:{port}")
    grid.add_row("Base :", target_db)
    grid.add_row("Raccourcis :", "F Plein écran · V Validé · A Améliorable · D Incertain · X Rejeter · 1-8 Candidat")
    console.print(Panel(grid, title="[bold cyan]✓ Spyke Logos Studio (interface dédiée)[/bold cyan]", box=box.ROUNDED))

    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(studio_url)).start()

    if reload:
        uvicorn.run(
            "spyke.web.logos_app:create_logos_app",
            factory=True,
            host=host,
            port=port,
            reload=True,
            log_level="info",
        )
    else:
        from spyke.web.logos_app import create_logos_app

        app_instance = create_logos_app(database_url=target_db)
        uvicorn.run(
            app_instance,
            host=host,
            port=port,
            log_level="info",
        )
