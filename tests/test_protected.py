"""Red Natura 2000 en la capa de la Junta, y cuándo responde por la EEA (sin red, espacios
inventados)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from solar_agent.geo import cache, protected, shapes
from solar_agent.geo.region import in_andalusia

LAT, LON = 37.0, -4.5
KM_LAT = 1000 / shapes.M_PER_DEG  # un kilómetro en grados de latitud


def _square(lat, lon, half_km):
    d = half_km * KM_LAT
    return [[lon - d, lat - d], [lon + d, lat - d], [lon + d, lat + d], [lon - d, lat + d], [lon - d, lat - d]]  # fmt: skip


def _area(figure, *rings, code="ES0000000", name="SIERRA INVENTADA", kind="Polygon"):
    coords = list(rings) if kind == "Polygon" else [[r] for r in rings]
    props = {"CODIGOEURO": code, "NOMBRE": name, "FIGURA": figure}
    return {"properties": props, "geometry": {"type": kind, "coordinates": coords}}


# Un cuadrado de 20 km de lado con un hueco de 6 km en el centro.
RING, HOLE = _square(LAT, LON, 10), _square(LAT, LON, 3)


@pytest.fixture
def junta(cfg, monkeypatch, tmp_path):
    """La capa de la Junta como proveedor; anota las descargas. ``layer`` es lo que responde."""
    cfg["apis"]["cache_dir"] = str(tmp_path)
    cfg["providers"]["protected"] = "junta"
    monkeypatch.setattr(protected, "overpass_query", lambda *a: pytest.fail("ha usado Overpass"))
    layer, asked = [_area("ZEC", RING, HOLE)], []

    class Reply:
        def json(self):
            return {"features": layer}

    def http_get(url, params, cfg, **kw):
        asked.append(params["typeNames"])
        return Reply()

    monkeypatch.setattr(protected, "http_get", http_get)
    return layer, asked


@pytest.mark.parametrize(
    ("km_al_norte", "inside", "nearby"),
    [
        (5, True, True),  # dentro
        (10.6, False, True),  # a 600 m del borde
        (12, False, False),  # a 2 km
        (2.5, False, True),  # en el hueco, a 500 m del espacio
        (0, False, False),  # en el centro del hueco, a 3 km
    ],
)
def test_dentro_cerca_o_nada(cfg, junta, km_al_norte, inside, nearby):
    got = protected.get_protected(LAT + km_al_norte * KM_LAT, LON, cfg)
    assert (got["ok"], got["inside"], got["nearby"]) == (True, inside, nearby)
    assert got["code"] == ("ES0000000" if nearby else "")
    assert "Junta de Andalucía" in got["source"]


def test_si_esta_en_dos_manda_el_que_lo_contiene(cfg, junta):
    junta[0].insert(0, _area("ZEPA", _square(LAT + 5.5 * KM_LAT, LON, 0.2), code="ES1111111"))
    assert protected.get_protected(LAT + 5 * KM_LAT, LON, cfg)["code"] == "ES0000000"


def test_dos_figuras_con_el_mismo_contorno_son_un_espacio():
    zepa, zec = _area("ZEPA", RING), _area("ZEC", RING)
    other = _area("LIC", _square(LAT + 1, LON, 1), _square(LAT + 2, LON, 1), kind="MultiPolygon")
    areas = protected.parse_areas([zepa, zec, other])
    assert [a["type"] for a in areas] == ["ZEPA + LIC/ZEC", "LIC/ZEC (Hábitats)"]
    assert [len(a["rings"]) for a in areas] == [1, 2]


def test_la_capa_se_descarga_una_sola_vez(cfg, junta, monkeypatch):
    for km in (0, 5, 12):
        protected.get_protected(LAT + km * KM_LAT, LON, cfg)
    monkeypatch.setattr(protected, "_junta_areas", None)  # otra ejecución: la lee del disco
    assert protected.get_protected(LAT + 6 * KM_LAT, LON, cfg)["inside"]
    assert junta[1] == ["ms:RedNatura2000"]


def test_una_capa_vacia_no_es_terreno_libre(cfg, junta):
    junta[0].clear()
    got = protected.get_protected(LAT, LON, cfg)
    assert not got["ok"] and "vacía" in got["error"]


# ── Cuando la EEA no responde ────────────────────────────────────

FUERA = (38.9, -6.0)  # en Badajoz


class Servers:
    """La EEA rechaza, la Junta tiene la capa de ``junta`` y OSM no ve nada, salvo que se diga."""

    def __init__(self, layer):
        self.asked, self.layer, self.osm, self.eea, self.now = [], layer, [], None, 1000.0

    def http_get(self, url, params, cfg, **kw):
        name = "EEA" if "eea" in url else "Junta"
        self.asked.append(name)
        reply = {"features": self.layer} if name == "Junta" else self.eea
        if reply is None or self.layer is None:
            raise OSError("403 Client Error: Forbidden")
        return SimpleNamespace(json=lambda: reply)

    def overpass(self, query, cfg):
        self.asked.append("OSM")
        return {"elements": self.osm}


@pytest.fixture
def servers(cfg, junta, monkeypatch):
    cfg["providers"]["protected"] = "official"
    s = Servers(junta[0])
    monkeypatch.setattr(protected, "http_get", s.http_get)
    monkeypatch.setattr(protected, "overpass_query", s.overpass)
    monkeypatch.setattr(protected, "time", SimpleNamespace(time=lambda: s.now))
    return s


@pytest.mark.parametrize(("km", "inside", "nearby"), [(5, True, True), (10.6, False, True), (12, False, False)])  # fmt: skip
def test_sin_la_eea_responde_la_junta(cfg, servers, km, inside, nearby):
    got = protected.get_protected(LAT + km * KM_LAT, LON, cfg)
    assert (got["ok"], got["inside"], got["nearby"]) == (True, inside, nearby)
    assert "Junta de Andalucía" in got["source"]
    assert servers.asked == ["EEA", "Junta"]


def test_no_se_insiste_a_quien_no_responde(cfg, servers):
    for km in (0, 5, 12):
        protected.get_protected(LAT + km * KM_LAT, LON, cfg)
    assert servers.asked == ["EEA", "Junta"]
    servers.now += 601  # diez minutos después se le vuelve a preguntar
    protected.get_protected(LAT + 6 * KM_LAT, LON, cfg)
    assert servers.asked == ["EEA", "Junta", "EEA"]


def test_lo_que_dice_la_junta_queda_guardado(cfg, servers):
    first = protected.get_protected(LAT + 5 * KM_LAT, LON, cfg)
    servers.now += 601
    assert protected.get_protected(LAT + 5 * KM_LAT, LON, cfg) == first
    assert servers.asked == ["EEA", "Junta"]


def test_fuera_de_andalucia_la_capa_no_prueba_que_este_limpio(cfg, servers):
    got = protected.get_protected(*FUERA, cfg)
    assert not got["ok"] and servers.asked == ["EEA", "Junta", "OSM"]
    # Pero si un espacio andaluz llega hasta allí, sí lo sabe.
    servers.layer.append(_area("ZEC", _square(FUERA[0] + 1, FUERA[1], 2), code="ES2222222"))
    protected._junta_areas = protected.parse_areas(servers.layer)
    assert protected.get_protected(FUERA[0] + 1, FUERA[1], cfg)["code"] == "ES2222222"


def test_osm_avisa_pero_no_se_guarda_como_oficial(cfg, servers):
    servers.osm = [{"center": {"lat": 38.91, "lon": -6.0}, "tags": {"name": "Parque Inventado"}}]
    got = protected.get_protected(*FUERA, cfg)
    assert got["nearby"] and got["name"] == "Parque Inventado"
    assert cache.get_json(cfg, "protected:official:38.90000:-6.00000:1000", 30) is None
    servers.now += 601
    servers.eea = {"features": []}  # la EEA vuelve
    assert "EEA" in protected.get_protected(*FUERA, cfg)["source"]


def test_no_vale_lo_que_osm_dejo_guardado_como_oficial(cfg, servers):
    key = f"protected:official:{LAT + 5 * KM_LAT:.5f}:{LON:.5f}:1000"
    old = {"ok": True, "inside": False, "nearby": False, "source": "OpenStreetMap (respaldo)"}
    cache.put_json(cfg, key, old)
    assert protected.get_protected(LAT + 5 * KM_LAT, LON, cfg)["inside"]


def test_si_tampoco_baja_la_capa_nada_sale_limpio(cfg, servers):
    servers.layer = None
    for km in (5, 12):
        assert not protected.get_protected(LAT + km * KM_LAT, LON, cfg)["ok"]
    assert servers.asked == ["EEA", "Junta", "OSM", "OSM"]  # la descarga no se repite


def test_sin_respaldo_solo_vale_la_eea(cfg, servers):
    assert not protected.get_protected(LAT, LON, cfg, fallback=False)["ok"]
    assert servers.asked == ["EEA"]


@pytest.mark.parametrize(
    ("lat", "lon", "expected"),
    [
        (36.66, -4.76, True),  # Coín
        (38.27, -5.42, True),  # Fuente Obejuna, a 10 km de Badajoz
        (37.96, -2.44, True),  # Puebla de Don Fadrique
        (36.01, -5.61, True),  # Tarifa
        (37.35, -1.67, True),  # San Juan de los Terreros, a 4 km de Murcia
        (37.97, -7.22, False),  # Rosal de la Frontera, a menos de 1 km de Portugal
        (38.24, -6.01, False),  # Llerena (Badajoz)
        (38.41, -4.30, False),  # Fuencaliente (Ciudad Real)
        (37.56, -1.81, False),  # Puerto Lumbreras (Murcia)
        (35.89, -5.32, False),  # Ceuta
    ],
)
def test_en_andalucia_y_lejos_de_la_frontera(lat, lon, expected):
    assert in_andalusia(lat, lon) is expected


def test_con_la_junta_elegida_fuera_de_andalucia_tampoco_esta_limpio(cfg, junta):
    old = {"ok": True, "inside": False, "nearby": False, "source": "Junta de Andalucía"}
    cache.put_json(cfg, f"protected:junta:{FUERA[0]:.5f}:{FUERA[1]:.5f}:1000", old)
    got = protected.get_protected(*FUERA, cfg)
    assert not got["ok"] and "Andalucía" in got["error"]


@pytest.mark.parametrize("reply", [{}, {"status": "error", "code": 500}])
def test_la_eea_sin_la_lista_de_espacios_no_dice_que_este_limpio(cfg, servers, reply):
    servers.eea = reply
    assert not protected.get_protected(LAT, LON, cfg, fallback=False)["ok"]
    servers.now += 601
    servers.eea = {"features": [{"attributes": {"SITENAME": "Sierra Inventada"}}]}
    assert protected.get_protected(LAT, LON, cfg)["inside"]  # no quedó guardado
