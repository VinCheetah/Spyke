"""Interface CLI principale pour Spyke."""

from __future__ import annotations

import logging
import sys
from time import strftime

import typer
from rich.console import Console

from spyke.cli.commands.archive_cmd import archive_app
from spyke.cli.commands.debug_cmd import debug
from spyke.cli.commands.import_cmd import import_data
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
console = Console()


@app.callback()
def _configure_cli_logging() -> None:
    """Configure la journalisation lors de l'exécution CLI."""
    configure_logging(
        level=logging.CRITICAL,
        log_file=settings.logs_dir / f"spyke_{strftime('%Y%m%d_%H%M%S')}.log",
    )


# ── Commandes et sous-applications ─────────────────────────────────────────
app.command("import")(import_data)
app.command("debug")(debug)
app.add_typer(archive_app, name="archive")


def main() -> None:
    """Point d'entrée principal du CLI."""
    configure_logging(
        level=logging.DEBUG,
        log_file=settings.logs_dir / f"spyke_{strftime('%Y%m%d_%H%M%S')}.log",
    )
    logger = logging.getLogger(__name__)
    logger.info("Spyke starting")
    app()


if __name__ == "__main__":
    main()
