"""Interface CLI principale pour Spyke."""

from __future__ import annotations

import logging
import sys

import typer

from spyke.cli.commands.archive_cmd import archive_app
from spyke.cli.commands.db_cmd import db_app
from spyke.cli.commands.geocode_cmd import geocode_app
from spyke.cli.commands.import_cmd import import_data
from spyke.cli.commands.logos_cmd import logos_app
from spyke.cli.commands.serve_cmd import serve
from spyke.cli.commands.stats_cmd import stats_app
from spyke.cli.logging_config import configure_logging
from spyke.config import settings

# Configuration console Windows UTF-8
if sys.platform == "win32":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

app = typer.Typer(
    name="spyke",
    help="Spyke — Outils pour les données volleyball FFVB",
    add_completion=False,
    no_args_is_help=True,
)


@app.callback()
def _configure_cli_logging() -> None:
    """Configure la journalisation lors de l'exécution CLI."""
    configure_logging(
        level=logging.CRITICAL,
        log_file=settings.logs_dir / "spyke.log",
    )


# ── Commandes et sous-applications ─────────────────────────────────────────
app.command("import")(import_data)
app.command("serve")(serve)
app.add_typer(archive_app, name="archive")
app.add_typer(db_app, name="db")
app.add_typer(geocode_app, name="geocode")
app.add_typer(logos_app, name="logos")
app.add_typer(stats_app, name="stats")
