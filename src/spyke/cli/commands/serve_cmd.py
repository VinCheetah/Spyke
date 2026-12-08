"""Commande CLI ``spyke serve`` pour démarrer l'interface web d'exploration et d'analyse."""

from __future__ import annotations

import os
import threading
import webbrowser
from typing import Annotated

import typer
import uvicorn
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from spyke.config import settings
from spyke.infrastructure.database.session import database_url

console = Console()


def serve(
    host: Annotated[
        str,
        typer.Option("--host", "-h", help="Adresse d'écoute du serveur web."),
    ] = settings.web_host,
    port: Annotated[
        int,
        typer.Option("--port", "-p", min=1, max=65535, help="Port d'écoute HTTP."),
    ] = settings.web_port,
    url: Annotated[
        str | None,
        typer.Option("--url", help="URL SQLAlchemy cible (défaut : SPYKE_DATABASE_URL ou configuration)."),
    ] = None,
    open_browser: Annotated[
        bool,
        typer.Option("--open", help="Ouvrir automatiquement l'interface dans le navigateur."),
    ] = False,
    reload: Annotated[
        bool,
        typer.Option("--reload", help="Activer le rechargement automatique (développement)."),
    ] = False,
) -> None:
    """Lancer l'interface web interactive Spyke (exploration, carte et statistiques)."""
    if url:
        os.environ["SPYKE_DATABASE_URL"] = url

    target_db = database_url()
    display_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
    web_url = f"http://{display_host}:{port}"

    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", justify="right")
    grid.add_column()
    grid.add_row("Interface :", f"[bold green]{web_url}[/bold green]")
    grid.add_row("API Docs :", f"[dim]{web_url}/api/docs[/dim]")
    grid.add_row("Écoute :", f"{host}:{port}")
    grid.add_row("Base :", target_db)
    grid.add_row("Astuce :", "Ctrl+C pour arrêter · Raccourci recherche globale : ⌘K / Ctrl+K")
    console.print(Panel(grid, title="[bold cyan]🏐 Spyke Web Explorer[/bold cyan]", box=box.ROUNDED))

    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(web_url)).start()

    if reload:
        uvicorn.run(
            "spyke.web.app:create_app",
            factory=True,
            host=host,
            port=port,
            reload=True,
            log_level="info",
        )
    else:
        from spyke.web.app import create_app

        app_instance = create_app(database_url=target_db)
        uvicorn.run(
            app_instance,
            host=host,
            port=port,
            log_level="info",
        )
