"""Command-line interface (``ci``)."""

from __future__ import annotations

from pathlib import Path

import typer

from crypto_intel import __version__
from crypto_intel.core.config import config_hash, load_config
from crypto_intel.core.logging import bind_correlation_id, configure_logging, get_logger

app = typer.Typer(help="crypto-intel: inteligência de mercado e trading quantitativo.")
config_app = typer.Typer(help="Configuração do projeto.")
app.add_typer(config_app, name="config")

DEFAULT_CONFIG = Path("configs/base.yaml")


@app.command()
def version() -> None:
    """Mostra a versão."""
    typer.echo(__version__)


@config_app.command("check")
def config_check(path: Path = DEFAULT_CONFIG) -> None:
    """Valida a configuração e imprime o config_hash."""
    configure_logging()
    bind_correlation_id()
    cfg = load_config(path)
    get_logger("cli").info(
        "config_valid",
        path=str(path),
        config_hash=config_hash(cfg),
        capital=str(cfg.capital.capital_inicial_alocado),
        ai_enabled=cfg.ia.habilitada,
    )
