"""Fixtures compartidas: configuración aislada y APIs geográficas simuladas.

Ningún test hace peticiones de red: las funciones que consultan servicios
externos se sustituyen por dobles con respuestas controladas.
"""

from __future__ import annotations

import pytest

from solar_agent import scoring
from solar_agent.config import load_config
from solar_agent.geo import nomenclator, plan_context


@pytest.fixture(autouse=True)
def sin_nomenclator(monkeypatch):
    """El nomenclátor no contesta, salvo en los tests que ponen su propia respuesta."""

    def offline(*args, **kwargs):
        raise OSError("sin red en los tests")

    monkeypatch.setattr(nomenclator, "http_get", offline)


@pytest.fixture(autouse=True)
def sin_ortofoto(monkeypatch):
    """Tampoco contesta el IGN: sin ortofoto, el entorno de una captura aérea no cuenta."""

    def offline(*args, **kwargs):
        raise OSError("sin red en los tests")

    monkeypatch.setattr(plan_context, "orthophoto", offline)


@pytest.fixture
def cfg(tmp_path):
    """Configuración por defecto con la caché en una carpeta temporal."""
    c = load_config()
    c["apis"]["cache_dir"] = str(tmp_path / "cache")
    c["apis"]["catastro_cat_dir"] = ""  # nada de datos privados de la máquina
    c["verifier"]["evidence"] = False  # pide red; los tests que la usan la activan
    c["geolocate"]["enable_ocr"] = False  # que haya Tesseract o no, no cambia ningún test
    return c


class FakeGeo:
    """Respuestas de las APIs geográficas para una parcela «ideal».

    Cada test modifica solo el atributo que le interesa (p. ej. ``context`` con
    ``{"ok": False}`` para simular que Overpass ha fallado).
    """

    def __init__(self):
        self.protected = {
            "ok": True,
            "inside": False,
            "nearby": False,
            "name": "",
            "code": "",
            "type": "",
            "source": "EEA Red Natura 2000 (oficial)",
        }
        self.context = {
            "ok": True,
            "river_km": 2.5,
            "urban_km": 4.0,
            "urban_name": "Pueblo",
            "via_m": None,
            "via_name": "",
        }
        self.slope = {"ok": True, "slope_pct": 3.0, "elevation_m": 450.0}
        self.pv = {"ok": True, "specific_yield": 1760.0, "plane_irradiation": 2200.0}
        self.grid = {
            "ok": True,
            "substation_km": 1.5,
            "substation_name": "SE TEST",
            "substation_voltage": "66 kV",
            "substation_owner": "Distribuidora",
            "powerline_km": None,
            "source": "Agencia Andaluza de la Energía (oficial)",
        }


@pytest.fixture
def fake_geo(monkeypatch):
    """Sustituye las llamadas de red del motor de puntuación por ``FakeGeo``."""
    geo = FakeGeo()
    monkeypatch.setattr(scoring, "get_protected", lambda lat, lon, cfg: geo.protected)
    monkeypatch.setattr(scoring, "get_context", lambda lat, lon, cfg: geo.context)
    monkeypatch.setattr(scoring, "get_slope", lambda lat, lon, cfg: geo.slope)
    monkeypatch.setattr(scoring, "get_pv_yield", lambda lat, lon, cfg: geo.pv)
    monkeypatch.setattr(scoring, "get_grid", lambda lat, lon, cfg: geo.grid)
    return geo
