"""Líneas eléctricas oficiales: cuándo evitan el descarte por lejanía (sin red, datos inventados)."""

from __future__ import annotations

import pytest

from solar_agent import scoring
from solar_agent.geo import cache, grid, shapes
from solar_agent.models import Parcel
from solar_agent.scoring import evaluate_parcel, grid_criterion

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


# ── Sin datos fiables de la red no hay VIABLE ───────────────────


@pytest.fixture
def osm(monkeypatch):
    """OpenStreetMap: subestaciones a los kilómetros que se digan al norte; ``None``, caído."""
    state = {"km": []}

    def overpass_query(query, cfg):
        if state["km"] is None:
            raise RuntimeError("Overpass caído")
        lat, lon = (float(x) for x in query.split("around:")[1].split(")")[0].split(",")[1:])
        return {"elements": [{"lat": lat + km * KM_LAT, "lon": lon} for km in state["km"]]}

    monkeypatch.setattr(grid, "overpass_query", overpass_query)
    return state


@pytest.fixture
def engine(cfg, fake_geo, layers, osm, monkeypatch):
    """El motor entero sobre una parcela ideal, con la red de verdad (``get_grid``)."""
    monkeypatch.setattr(scoring, "get_grid", grid.get_grid)

    def evaluate(lat=LAT, lon=LON):
        p = Parcel(
            id="t1", title="Parcela test", lat=lat, lon=lon, size_m2=150_000,
            coord_precision="exacta",
        )  # fmt: skip
        res = evaluate_parcel(p, cfg)
        return res, next(c for c in res.criteria if c.name == "Conexión a red")

    return evaluate


OFFICIAL_DOWN = "MIEA:subestaciones"


def test_ninguna_subestacion_en_el_radio_es_estar_lejos(engine, layers):
    layers[1].add(OFFICIAL_DOWN)
    res, c = engine()  # las líneas sí contestan, y la de prueba pasa al lado
    assert res.verdict == "REVISAR" and c.needs_review and c.score == 0
    assert "más de 20 km" in c.detail
    assert any("está a más de 20 km" in n for n in res.notes)


def test_con_el_oficial_caido_ni_lejos_de_todo_se_descarta(engine, layers):
    layers[1].add(OFFICIAL_DOWN)
    res, c = engine(LAT + 8 * KM_LAT)
    assert res.verdict == "REVISAR" and not c.hard_fail and c.value is None


def test_una_linea_de_osm_no_hace_de_subestacion(cfg):
    res = {"ok": True, "substation_km": None, "powerline_km": 0.5, "source": "OSM"}
    c = grid_criterion(res, cfg)
    assert c.hard_fail and c.score == 0 and "más de 20 km" in c.detail


def test_con_osm_elegido_ninguna_subestacion_tambien_descarta(cfg, layers, osm):
    cfg["providers"]["grid"] = "osm"
    assert _score(cfg, 0).hard_fail


def test_el_respaldo_no_se_guarda_como_oficial(cfg, layers, osm):
    asked, down = layers
    down.add(OFFICIAL_DOWN)
    osm["km"] = [2.0]
    assert "OpenStreetMap" in _score(cfg, 0).source
    down.clear()
    assert "oficial" in _score(cfg, 0).source  # en cuanto vuelve el servicio, manda


def test_un_respaldo_ya_guardado_como_oficial_no_vale(cfg, layers):
    key = f"grid:official:{LAT:.5f}:{LON:.5f}"
    cache.put_json(
        cfg, key, {"ok": True, "substation_km": None, "source": "OpenStreetMap (respaldo)"}
    )
    assert "oficial" in _score(cfg, 0).source


@pytest.mark.parametrize(
    ("lat", "lon"),
    [(38.42, -6.42), (37.98, -1.13), (38.99, -1.86)],  # Zafra, Murcia y Albacete
)
@pytest.mark.parametrize("km", [[1.0], [14.0], [], None])
def test_fuera_de_andalucia_manda_el_respaldo_y_no_hay_veredicto_firme(
    engine, layers, osm, lat, lon, km
):
    osm["km"] = km
    res, c = engine(lat, lon)
    assert res.verdict == "REVISAR" and not c.hard_fail
    assert "fuera de Andalucía" in c.detail
    assert "oficial)" not in c.source
    assert OFFICIAL_DOWN not in layers[0]  # ni se mira el catálogo andaluz
    if km:
        assert c.value == km[0]
        assert any("catálogo oficial" in n for n in res.notes)


def test_fuera_de_andalucia_tampoco_se_descarta_por_nota(cfg, engine, osm):
    cfg["verdict"]["review_min_score"] = 99
    osm["km"] = [14.0]
    assert engine(38.42, -6.42)[0].verdict == "REVISAR"


def test_fuera_de_andalucia_no_vale_lo_guardado_como_oficial(cfg, layers, osm):
    lat, lon = 38.42, -6.42
    old = {"ok": True, "substation_km": 50.0, "source": "Agencia Andaluza de la Energía (oficial)"}
    cache.put_json(cfg, f"grid:official:{lat:.5f}:{lon:.5f}", old)
    osm["km"] = [3.0]
    assert grid.get_grid(lat, lon, cfg)["substation_km"] == 3.0


# Rosal de la Frontera: es Andalucía, pero tan junto a Portugal que region.py no lo asegura.
ROSAL = (37.97, -7.22)


def test_en_la_franja_vale_lo_mas_cercano_que_se_conozca(cfg, layers, osm):
    official = grid.haversine_km(*ROSAL, 36.8, -4.5)
    for km, expected in (([3.0], 3.0), ([], official), (None, official)):
        osm["km"] = km
        cache._path(cfg, f"grid:osm:v2:{ROSAL[0]:.5f}:{ROSAL[1]:.5f}").unlink(missing_ok=True)
        res = grid.get_grid(*ROSAL, cfg)
        assert res["substation_km"] == pytest.approx(expected, abs=0.01)
        c = grid_criterion(res, cfg)
        assert c.needs_review and not c.hard_fail


def test_fuera_de_andalucia_sin_dato_no_es_viable_ni_admitiendo_huecos(cfg, engine, osm):
    cfg["verdict"]["require_complete_data"] = False
    cfg["verdict"]["viable_min_score"] = 60
    osm["km"] = None
    res, c = engine(38.42, -6.42)
    assert res.overall_score >= 60 and res.verdict == "REVISAR" and c.needs_review
    assert any("catálogo oficial" in n for n in res.notes)


# ── Cerca de la frontera, dentro de Andalucía ───────────────────

# Al norte de Aracena: dentro del contorno, a unos 7 km de él y a más de 200 de la oficial.
NEAR_BORDER = (37.95, -6.60)


@pytest.mark.parametrize(
    ("km", "firm", "value"),
    [
        ([3.0], False, 3.0),  # al otro lado hay una más cerca
        ([12.0], False, 12.0),  # y aunque también pase de 10 km
        (None, False, None),  # OSM no contesta: no se sabe
        ([], True, None),  # OSM tampoco ve ninguna: el dato oficial vale
    ],
)
def test_cerca_de_la_frontera_se_mira_al_otro_lado(engine, osm, km, firm, value):
    osm["km"] = km
    res, c = engine(*NEAR_BORDER)
    official = round(grid.haversine_km(*NEAR_BORDER, 36.8, -4.5), 1)
    assert c.value == (value or official)
    assert (c.hard_fail, c.needs_review) == (firm, not firm)
    assert res.verdict == ("DESCARTAR" if firm else "REVISAR")


def test_lejos_de_la_frontera_no_se_pregunta_a_osm(cfg, layers, monkeypatch):
    monkeypatch.setattr(grid, "overpass_query", lambda *a: pytest.fail("ha usado Overpass"))
    assert _score(cfg, 8).hard_fail
    lat, lon = NEAR_BORDER  # ni junto a ella si la oficial está a menos de 10 km
    near = {"ok": True, "substation_km": 9.0, "source": grid.OFFICIAL_SOURCE}
    cache.put_json(cfg, f"grid:official:{lat:.5f}:{lon:.5f}", near)
    assert grid.get_grid(lat, lon, cfg) == near
