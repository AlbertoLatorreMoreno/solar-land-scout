"""Líneas eléctricas oficiales: cuándo evitan el descarte por lejanía (sin red, datos inventados)."""

from __future__ import annotations

import pytest

from solar_agent.geo import grid, shapes
from solar_agent.scoring import grid_criterion

LAT, LON = 37.0, -4.5
KM_LAT = 1000 / shapes.M_PER_DEG  # un kilómetro en grados de latitud


def _feature(coords, kind="LineString"):
    return {"geometry": {"type": kind, "coordinates": coords}}


# Una línea recta de oeste a este por LAT, de lon -5,0 a -4,0.
EAST_WEST = [_feature([[-5.0, LAT], [-4.0, LAT]])]


def test_distancia_a_una_linea():
    lines = grid.parse_lines(EAST_WEST)
    assert grid.line_km(LAT + 3 * KM_LAT, LON, lines, 5) == pytest.approx(3.0, abs=0.01)
    assert grid.line_km(LAT + 6 * KM_LAT, LON, lines, 5) is None


def test_una_linea_no_se_cierra_en_recto():
    # Trazado en «U»: el punto está junto a la recta que uniría sus extremos, no junto a la línea.
    u = [[-5.0, 37.0], [-5.0, 36.0], [-4.0, 36.0], [-4.0, 37.0]]
    lines = grid.parse_lines([_feature([u], "MultiLineString")])
    assert grid.line_km(37.0, LON, lines, 5) is None
    assert grid.line_km(36.0, LON, lines, 5) == pytest.approx(0.0, abs=0.01)


@pytest.fixture
def layers(cfg, monkeypatch, tmp_path):
    """El WFS oficial con una subestación en LAT y una línea; anota qué capas se piden."""
    cfg["apis"]["cache_dir"] = str(tmp_path)
    asked, down = [], set()

    class Reply:
        def __init__(self, features):
            self.features = features

        def json(self):
            return {"features": self.features}

    def http_get(url, params, cfg):
        layer = params["typeNames"]
        asked.append(layer)
        if layer in down:
            raise RuntimeError("servicio caído")
        if layer == "MIEA:LineasElect":
            return Reply(EAST_WEST)
        return Reply([{**_feature([-4.5, 36.8], "Point"), "properties": {"NOMBRE": "SE Prueba"}}])

    monkeypatch.setattr(grid, "http_get", http_get)
    return asked, down


def _score(cfg, km_north_of_line):
    return grid_criterion(grid.get_grid(LAT + km_north_of_line * KM_LAT, LON, cfg), cfg)


def test_lejos_de_todo_descarta(cfg, layers):
    c = _score(cfg, 8)  # a 30 km de la subestación y a 8 de la línea
    assert c.hard_fail and not c.needs_review and c.score == 0


def test_con_una_linea_cerca_no_descarta(cfg, layers):
    c = _score(cfg, 3)
    assert not c.hard_fail and c.needs_review and c.score == 0
    assert "hay una línea de 50-400 kV a 3.0 km" in c.detail


def test_si_no_se_pueden_mirar_las_lineas_no_descarta(cfg, layers):
    asked, down = layers
    down.add("MIEA:LineasElect")
    c = _score(cfg, 8)
    assert not c.hard_fail and c.needs_review and "no se ha podido comprobar" in c.detail
    down.clear()
    assert _score(cfg, 8).hard_fail  # el fallo no se guarda: en cuanto responde, se mira


def test_las_lineas_se_piden_una_vez_y_solo_si_hacen_falta(cfg, layers):
    asked, _ = layers
    assert not _score(cfg, -20).needs_review  # a 2 km de la subestación
    assert "MIEA:LineasElect" not in asked
    _score(cfg, 3), _score(cfg, 4)
    assert asked.count("MIEA:LineasElect") == 1


def test_con_osm_no_se_miran_las_lineas_oficiales(cfg, layers, monkeypatch):
    cfg["providers"]["grid"] = "osm"
    monkeypatch.setattr(
        grid, "_osm_grid", lambda *a: {"ok": True, "substation_km": 12.0, "source": "OSM"}
    )
    assert _score(cfg, 3).hard_fail and layers[0] == []
