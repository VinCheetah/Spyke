"""Sous-commandes CLI ``spyke geocode`` pour géocoder adresses, clubs et gymnases."""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import Annotated, Literal

import typer
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from sqlalchemy import func, select

from spyke.application.geocoding import GeocodeTarget, GeocodingService
from spyke.cli.shared.progress import format_duration, track_facet_progress
from spyke.infrastructure.database.models.models import AddressModel, VenueModel
from spyke.infrastructure.database.session import DatabaseSession, get_engine, init_database

console = Console()

geocode_app = typer.Typer(
    name="geocode",
    help="Géocoder les adresses, clubs et gymnases (latitude/longitude) pour la carte interactive.",
    no_args_is_help=True,
)


@geocode_app.command("run")
def geocode_run(
    target: Annotated[
        Literal["all", "venues", "clubs", "entities"],
        typer.Option("--target", "-t", help="Cible à géocoder (all, venues, clubs, entities)."),
    ] = "all",
    force: Annotated[
        bool,
        typer.Option("--force", "-f", help="Recalculer même si des coordonnées existent déjà."),
    ] = False,
    retry_failed: Annotated[
        bool,
        typer.Option("--retry-failed", help="Réessayer les adresses précédemment en échec dans le cache auxiliaire."),
    ] = False,
    limit: Annotated[
        int | None,
        typer.Option("--limit", "-l", min=1, help="Nombre maximal d'adresses/gymnases à traiter."),
    ] = None,
    nominatim: Annotated[
        bool,
        typer.Option("--nominatim", help="Activer le fallback Nominatim (DOM-TOM/COM hors BAN)."),
    ] = False,
    url: Annotated[
        str | None,
        typer.Option("--url", help="URL SQLAlchemy cible."),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Afficher au format JSON.")] = False,
) -> None:
    """Géocoder les adresses et gymnases via le cache auxiliaire et l'API Base Adresse Nationale (BAN)."""
    engine = get_engine(url)
    try:
        init_database(engine)
        with (
            DatabaseSession(engine) as session,
            track_facet_progress(
                console,
                phase_labels={
                    "cache_restore": "Cache auxiliaire géo",
                    "ban_street": "BAN rues (CP strict)",
                    "ban_street_relaxed": "BAN rues (CP souple)",
                    "ban_city": "BAN communes (CP strict)",
                    "ban_city_relaxed": "BAN communes (CP souple)",
                    "nominatim": "Nominatim adresses",
                    "ban_venues": "BAN salles",
                    "ban_venues_city": "BAN communes salles",
                    "nominatim_venues": "Nominatim salles",
                },
                disable=json_output,
            ) as (_progress, tracker),
        ):
            svc = GeocodingService(session)
            chosen_target: GeocodeTarget = target
            report = svc.geocode(
                target=chosen_target,
                force=force,
                retry_failed=retry_failed,
                limit=limit,
                use_nominatim_fallback=nominatim,
                on_progress=tracker.callback,
            )

        if json_output:
            console.print_json(json.dumps(asdict(report), ensure_ascii=False))
            return

        tbl = Table(box=box.SIMPLE_HEAVY, expand=True)
        tbl.add_column("Métrique", style="bold cyan")
        tbl.add_column("Valeur", justify="right", style="green")
        tbl.add_row("Cible", report.target)
        tbl.add_row("Durée", format_duration(report.duration_s))
        tbl.add_row("Adresses traitées", f"{report.addresses_attempted:,}")
        tbl.add_row("Adresses géocodées (total)", f"{report.addresses_geocoded:,}")
        tbl.add_row("  dont restaurées du cache", f"{report.addresses_restored_from_cache:,}")
        tbl.add_row("Adresses ignorées (échecs en cache)", f"{report.addresses_skipped_cached_fail:,}")
        tbl.add_row("Adresses en échec", f"{report.addresses_failed:,}")
        tbl.add_row("Gymnases synchronisés (depuis adresse)", f"{report.venues_synced_from_address:,}")
        tbl.add_row("Gymnases restaurés du cache", f"{report.venues_restored_from_cache:,}")
        tbl.add_row("Gymnases géocodés directement", f"{report.venues_geocoded_directly:,}")
        if report.by_precision:
            tbl.add_row(
                "Précision",
                ", ".join(f"{k}: {v:,}" for k, v in sorted(report.by_precision.items())),
            )
        console.print(Panel(tbl, title="[bold cyan]📍 Géocodage terminé[/bold cyan]", box=box.ROUNDED))
    finally:
        if url is not None:
            engine.dispose()


@geocode_app.command("status")
def geocode_status(
    url: Annotated[str | None, typer.Option("--url", help="URL SQLAlchemy cible.")] = None,
) -> None:
    """Afficher la couverture géographique actuelle (latitude/longitude) des adresses et gymnases."""
    engine = get_engine(url)
    try:
        with DatabaseSession(engine) as session:
            addr_total = int(session.scalar(select(func.count(AddressModel.id))) or 0)
            addr_geo = int(
                session.scalar(
                    select(func.count(AddressModel.id)).where(
                        AddressModel.latitude.is_not(None), AddressModel.longitude.is_not(None)
                    )
                )
                or 0
            )
            venue_total = int(session.scalar(select(func.count(VenueModel.id))) or 0)
            venue_geo = int(
                session.scalar(
                    select(func.count(VenueModel.id)).where(
                        VenueModel.latitude.is_not(None), VenueModel.longitude.is_not(None)
                    )
                )
                or 0
            )
            cache_stats = GeocodingService(session).cache_store.stats()

        tbl = Table(box=box.SIMPLE_HEAVY, expand=True)
        tbl.add_column("Ressource", style="bold cyan")
        tbl.add_column("Total", justify="right")
        tbl.add_column("Géocodées", justify="right", style="green")
        tbl.add_column("Couverture", justify="right")
        addr_pct = f"{(addr_geo / addr_total * 100):.1f}%" if addr_total else "—"
        venue_pct = f"{(venue_geo / venue_total * 100):.1f}%" if venue_total else "—"
        tbl.add_row("Adresses", f"{addr_total:,}", f"{addr_geo:,}", addr_pct)
        tbl.add_row("Gymnases", f"{venue_total:,}", f"{venue_geo:,}", venue_pct)
        if cache_stats.get("enabled"):
            tbl.add_row(
                "Cache auxiliaire (OK / échecs)",
                f"{cache_stats['geocode_ok'] + cache_stats['geocode_failed']:,}",
                f"{cache_stats['geocode_ok']:,}",
                str(cache_stats.get("path") or ""),
            )
        console.print(Panel(tbl, title="[bold cyan]🗺 Couverture Géographique[/bold cyan]", box=box.ROUNDED))
    finally:
        if url is not None:
            engine.dispose()
