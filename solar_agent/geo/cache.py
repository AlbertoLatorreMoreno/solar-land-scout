"""Caché en disco sencilla (JSON) para respuestas de APIs.

Evita repetir llamadas costosas (p.ej. el catálogo de subestaciones o
PVGIS) entre ejecuciones. Las entradas caducan según ttl_days.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path

log = logging.getLogger(__name__)


def _cache_dir(cfg: dict) -> Path:
    """Carpeta de caché: absoluta, o relativa al directorio de trabajo."""
    d = Path(cfg["apis"].get("cache_dir", ".cache")).expanduser()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path(cfg: dict, key: str) -> Path:
    h = hashlib.md5(key.encode("utf-8")).hexdigest()
    return _cache_dir(cfg) / f"{h}.json"


def get_json(cfg: dict, key: str, ttl_days: float | None = None):
    """Devuelve el valor cacheado o None si no existe / ha caducado."""
    p = _path(cfg, key)
    if not p.exists():
        return None
    if ttl_days is None:
        ttl_days = cfg["apis"].get("cache_ttl_days", 30)
    if ttl_days is not None and (time.time() - p.stat().st_mtime) > ttl_days * 86400:
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def put_json(cfg: dict, key: str, value) -> None:
    try:
        _path(cfg, key).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        log.debug("No se pudo escribir caché %s: %s", key, e)
