"""Carga de configuración.

Orden de prioridad de la configuración:

1. la ruta pasada explícitamente (``--config`` en la CLI);
2. la variable de entorno ``SOLAR_AGENT_CONFIG``;
3. ``solar_agent/config.yaml``, incluida en el paquete.

Al cargarla también se lee un ``.env`` (si existe, buscado desde el directorio
de trabajo): es donde va la clave opcional ``ANTHROPIC_API_KEY``.
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from dotenv import find_dotenv, load_dotenv

PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG = PACKAGE_DIR / "config.yaml"
CONFIG_ENV_VAR = "SOLAR_AGENT_CONFIG"


def config_path(path: str | os.PathLike | None = None) -> Path:
    """Ruta de la configuración que se usará (ver prioridad en el módulo)."""
    if path:
        return Path(path)
    env = os.getenv(CONFIG_ENV_VAR)
    return Path(env) if env else DEFAULT_CONFIG


def load_config(path: str | os.PathLike | None = None) -> dict:
    """Carga la configuración YAML como diccionario (y el ``.env`` si existe)."""
    load_dotenv(find_dotenv(usecwd=True))
    with open(config_path(path), encoding="utf-8") as f:
        return yaml.safe_load(f)
