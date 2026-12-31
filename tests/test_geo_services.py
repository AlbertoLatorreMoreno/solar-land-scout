"""Overpass (espejos), contexto OSM y geocodificación — sin red."""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
import requests

from solar_agent import geo
from solar_agent.geo import context, geocode, terrain
from solar_agent.geo import overpass_query as run_overpass
from solar_agent.geo.cache import put_json
from solar_agent.models import Parcel
from solar_agent.scoring import evaluate_parcel


class FakeResponse:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code = status
        self._payload = payload
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        if self._payload is None:
            raise ValueError("no JSON")
        return self._payload


class FakeSession:
    """Sesión que responde según el espejo y registra el orden de llamadas."""

    def __init__(self, responses: dict):
        self.responses = responses
        self.calls: list[str] = []

    def post(self, url, data=None, timeout=None):
        self.calls.append(url)
        r = self.responses[url]
        if isinstance(r, Exception):
            raise r
        return r


@pytest.fixture
def mirrors(cfg, monkeypatch):
    urls = ["https://a/api", "https://b/api", "https://c/api"]
    cfg["apis"]["overpass_mirrors"] = urls
    monkeypatch.setattr(geo, "_MIRROR_FAILS", {})
    monkeypatch.setattr(geo, "_MIRROR_OK", set())
    monkeypatch.setattr(geo, "_MIRROR_DEAD", set())
    monkeypatch.setattr(geo.time, "sleep", lambda s: None)
    return urls


def _use_session(monkeypatch, session):
    monkeypatch.setattr(geo, "get_session", lambda cfg: session)


def test_overpass_html_de_error_cuenta_como_fallo(cfg, mirrors, monkeypatch):
    """Algunos espejos rotos responden 200 con una página HTML de error."""
    html = "<html><p>Error: runtime error: open64 ... osm3s_osm_base</p></html>"
    session = FakeSession(
        {
            mirrors[0]: FakeResponse(200, None, html),
            mirrors[1]: FakeResponse(200, {"elements": [{"id": 1}]}),
            mirrors[2]: FakeResponse(200, {"elements": []}),
        }
    )
    _use_session(monkeypatch, session)
    data = run_overpass("[out:json];", cfg)
    assert data == {"elements": [{"id": 1}]}
    assert session.calls == mirrors[:2]


def test_espejo_que_falla_baja_en_la_cola(cfg, mirrors, monkeypatch):
    session = FakeSession(
        {
            mirrors[0]: requests.Timeout("timeout"),
            mirrors[1]: FakeResponse(200, {"elements": []}),
            mirrors[2]: FakeResponse(200, {"elements": []}),
        }
    )
    _use_session(monkeypatch, session)
    run_overpass("q1", cfg)
    session.calls.clear()
    run_overpass("q2", cfg)  # el espejo lento ya no va primero
    assert session.calls == [mirrors[1]]


def test_overpass_agota_reintentos_y_lanza(cfg, mirrors, monkeypatch):
    session = FakeSession({u: FakeResponse(504) for u in mirrors})
    _use_session(monkeypatch, session)
    with pytest.raises(geo.OverpassError):
        run_overpass("q", cfg)


def test_parse_context_distingue_cauces_nucleos_y_vias():
    els = [
        {
            "tags": {"waterway": "stream", "name": "Arroyo de la Cañada"},
            "geometry": [{"lat": 36.99, "lon": -4.001}, {"lat": 37.05, "lon": -4.001}],
        },
        {"tags": {"place": "village", "name": "Pueblo"}, "lat": 37.02, "lon": -4.0},
        {
            "tags": {"highway": "track", "name": "Cordel de Ronda"},
            "geometry": [None, {"lat": 36.99, "lon": -4.002}, {"lat": 37.01, "lon": -4.002}],
        },
    ]
    ctx = context.parse_context(37.0, -4.0, els)
    assert ctx["ok"] is True
    assert ctx["river_km"] == pytest.approx(0.089, abs=0.01)
    assert ctx["urban_name"] == "Pueblo"
    assert ctx["via_name"] == "Cordel de Ronda"  # el arroyo NO es vía pecuaria
    assert 150 <= ctx["via_m"] <= 200


def _stream(points):
    geom = [p and {"lat": p[0], "lon": p[1]} for p in points]
    return {"type": "way", "tags": {"waterway": "river"}, "geometry": geom}


def test_la_distancia_al_rio_es_a_su_trazado_y_no_al_centro_de_su_caja():
    """Un río de 20 km que pasa a ~89 m tiene el centro de su caja a ~7 km."""
    river = _stream([(37.1, -4.001), (36.98, -4.001), (36.92, -3.90)])
    assert context.parse_context(37.0, -4.0, [river])["river_km"] == pytest.approx(0.089, abs=0.001)


def test_el_trazado_recortado_no_une_los_tramos_ni_cierra_los_extremos():
    # Dos ramas al norte y al sur: el hueco (null) y el cierre pasarían por el punto.
    cut = _stream([(37.004, -4.01), (37.004, -4.0), None, None, (36.996, -4.0), (36.996, -4.01)])
    assert context.parse_context(37.0, -4.0, [cut])["river_km"] == pytest.approx(0.445, abs=0.002)
    # Todo fuera de la caja, o un elemento sin geometría: no hay distancia, y no falla.
    empty = [_stream([None, None]), {"type": "way", "tags": {"waterway": "river"}}]
    assert context.parse_context(37.0, -4.0, empty)["river_km"] is None


def test_la_consulta_pide_el_trazado_recortado_a_una_caja_mayor_que_el_radio():
    q = context.build_context_query(37.0, -4.0, 20000)
    boxes = re.findall(r"out tags geom\(([^)]*)\) \d+;", q)
    assert len(boxes) == 2 and "center" not in q
    for box, radius in zip(boxes, (context.RIVER_RADIUS_M, context.VIAS_RADIUS_M), strict=True):
        s, w, n, e = map(float, box.split(","))
        assert geo.haversine_km(37.0, -4.0, s, -4.0) * 1000 > radius
        assert geo.haversine_km(37.0, -4.0, n, -4.0) * 1000 > radius
        assert geo.haversine_km(37.0, -4.0, 37.0, w) * 1000 > radius
        assert geo.haversine_km(37.0, -4.0, 37.0, e) * 1000 > radius


def test_lo_guardado_con_la_distancia_al_centro_no_se_reutiliza(cfg, monkeypatch):
    old = {"ok": True, "river_km": 7.0, "urban_km": 1.0, "urban_name": "", "via_m": None}
    context._cache.put_json(cfg, "context:v3:37.00000:-4.00000", old)
    river = _stream([(37.1, -4.001), (36.9, -4.001)])
    monkeypatch.setattr(context, "overpass_query", lambda q, c: {"elements": [river]})
    assert context.get_context(37.0, -4.0, cfg)["river_km"] < 0.1


def test_contexto_sin_red_devuelve_ok_false(cfg, monkeypatch):
    def fail(query, cfg):
        raise geo.OverpassError("caído")

    monkeypatch.setattr(context, "overpass_query", fail)
    assert context.get_context(37.0, -4.0, cfg)["ok"] is False
    assert context.get_vias_pecuarias(37.0, -4.0, cfg)["ok"] is False


def test_candidatos_de_toponimo():
    cands = geocode.topo_candidates(
        "Terreno en Los Cerrajones s/n, Alora", "Finca en PINARES SAN ANTON junto a Alora", "Alora"
    )
    assert cands[0] == "Cerrajones"
    assert "Pinares San Anton" in cands


def test_regex_de_overpass_insensible_a_tildes():
    rx = geocode.osm_name_regex("Pinares San Anton")
    assert rx == "p[ií][nñ][aá]r[eé]s.*s[aá][nñ].*[aá][nñ]t[oó][nñ]"


def test_normaliza_municipios():
    assert geocode.normalize_muni("Álora") == geocode.normalize_muni("alora")
    assert geocode.normalize_muni("Vélez-Málaga") == "velezmalaga"


def test_geocode_rechaza_homonimos_de_otro_municipio(cfg, monkeypatch):
    """El paraje encontrado en otro municipio no vale: se cae al centro."""
    anchor, paraje = (37.02, -4.56), (37.05, -4.50)
    monkeypatch.setattr(
        geocode,
        "nominatim_search",
        lambda cfg, q: anchor if q.startswith("Antequera") else paraje,
    )
    monkeypatch.setattr(geocode, "overpass_place", lambda cfg, name, anc: None)
    monkeypatch.setattr(geocode, "reverse_municipality", lambda cfg, lat, lon: "Almogía")
    lat, lon, level = geocode.geocode(cfg, "Terreno en Fuente Amarga, Antequera", "Antequera")
    assert (lat, lon, level) == (*anchor, "municipio")


def test_geocode_acepta_paraje_del_mismo_municipio(cfg, monkeypatch):
    anchor, paraje = (37.02, -4.56), (37.05, -4.50)
    monkeypatch.setattr(
        geocode,
        "nominatim_search",
        lambda cfg, q: anchor if q.startswith("Antequera") else paraje,
    )
    monkeypatch.setattr(geocode, "reverse_municipality", lambda cfg, lat, lon: "Antequera")
    assert geocode.geocode(cfg, "Terreno en Fuente Amarga, Antequera", "Antequera") == (
        *paraje,
        "paraje",
    )


def test_espejo_que_ya_funciono_sigue_primero_tras_un_fallo_suelto(cfg, mirrors, monkeypatch):
    """Un 504 suelto del único espejo sano no debe mandarlo detrás de los rotos."""
    ok = FakeResponse(200, {"elements": []})
    session = FakeSession(
        {
            mirrors[0]: FakeResponse(200, None, "<html>runtime error</html>"),
            mirrors[1]: ok,
            mirrors[2]: FakeResponse(200, None, "<html>runtime error</html>"),
        }
    )
    _use_session(monkeypatch, session)
    run_overpass("q1", cfg)  # a falla, b funciona
    session.responses[mirrors[1]] = FakeResponse(504)
    with pytest.raises(geo.OverpassError):
        run_overpass("q2", cfg)  # b da un 504 suelto; a y c siguen rotos
    session.responses[mirrors[1]] = ok
    session.calls.clear()
    run_overpass("q3", cfg)
    assert session.calls[0] == mirrors[1]  # b sigue siendo el primero


def test_espejo_que_cuelga_no_se_vuelve_a_esperar(cfg, mirrors, monkeypatch):
    """Un espejo que agota el timeout se aparta el resto de la ejecución."""
    session = FakeSession(
        {
            mirrors[0]: FakeResponse(504),
            mirrors[1]: requests.Timeout("cuelga"),
            mirrors[2]: FakeResponse(200, {"elements": []}),
        }
    )
    _use_session(monkeypatch, session)
    run_overpass("q1", cfg)  # a 504, b cuelga, c responde
    session.responses[mirrors[2]] = FakeResponse(504)
    session.calls.clear()
    with pytest.raises(geo.OverpassError):
        run_overpass("q2", cfg)
    assert mirrors[1] not in session.calls  # no se vuelve a esperar al que cuelga


class FakeNominatim:
    """Nominatim de mentira: una respuesta por dirección (JSON o un fallo) y la cuenta."""

    def __init__(self, search=None, reverse=None):
        self.answers = {"search": search, "reverse": reverse}
        self.calls: list[str] = []

    def get(self, url, params=None, timeout=None):
        kind = "reverse" if "reverse" in url else "search"
        self.calls.append(kind)
        answer = self.answers[kind]
        if isinstance(answer, Exception):
            raise answer
        return FakeResponse(200, answer, "<html>mantenimiento</html>")


@pytest.fixture
def nominatim(monkeypatch):
    fake = FakeNominatim()
    monkeypatch.setattr(geocode, "get_session", lambda cfg: fake)
    monkeypatch.setattr(geocode, "_throttle_nominatim", lambda: None)
    return fake


SEVILLA = (37.39, -5.99)


@pytest.mark.parametrize(
    "answer",
    [
        requests.ConnectionError("caído"),
        None,  # una página HTML con código 200
        [],
        {"error": "Unable to geocode"},
        {"address": {}},
        {"address": {"county": "Écija", "state": "Andalucía"}},  # la comarca no es el municipio
    ],
)
def test_sin_municipio_de_nominatim_no_se_sabe_y_se_vuelve_a_preguntar(cfg, nominatim, answer):
    nominatim.answers["reverse"] = answer
    assert geocode.same_municipality(cfg, *SEVILLA, "Álora") is None
    assert geocode.same_municipality(cfg, *SEVILLA, "Écija") is None
    nominatim.answers["reverse"] = {"address": {"city": "Sevilla"}}
    assert geocode.same_municipality(cfg, *SEVILLA, "Álora") is False
    assert geocode.same_municipality(cfg, *SEVILLA, "Sevilla") is True
    assert len(nominatim.calls) == 3  # la buena sí se guarda


def test_un_municipio_vacio_guardado_por_la_regla_antigua_no_vale(cfg, nominatim):
    put_json(cfg, f"revmuni:{SEVILLA[0]:.4f}:{SEVILLA[1]:.4f}", "")
    nominatim.answers["reverse"] = {"address": {"city": "Sevilla"}}
    assert geocode.reverse_municipality(cfg, *SEVILLA) == "Sevilla"


def test_sin_municipio_en_el_anuncio_no_se_puede_comprobar(cfg, nominatim):
    assert geocode.same_municipality(cfg, *SEVILLA, "") is None
    assert not nominatim.calls


BAD_SEARCHES = [None, {}, {"error": "x"}, "mantenimiento", [{"display_name": "sin punto"}], ["x"]]


@pytest.mark.parametrize("answer", BAD_SEARCHES)
def test_nominatim_solo_guarda_una_lista_con_coordenadas(cfg, nominatim, answer):
    nominatim.answers["search"] = answer
    assert geocode.nominatim_search(cfg, "Uno") is None
    assert geocode.nominatim_candidates(cfg, "Uno") == []
    nominatim.answers["search"] = [{"lat": "37.1", "lon": "-4.2", "display_name": "Uno"}]
    assert geocode.nominatim_search(cfg, "Uno") == (37.1, -4.2)
    assert [c["nombre"] for c in geocode.nominatim_candidates(cfg, "Uno")] == ["Uno"]


def test_nominatim_guarda_el_no_encontrado(cfg, nominatim):
    nominatim.answers["search"] = []
    for _ in range(2):
        assert geocode.nominatim_search(cfg, "Uno") is None
        assert geocode.nominatim_candidates(cfg, "Uno") == []
    assert len(nominatim.calls) == 2


def test_overpass_sin_elementos_no_es_un_no_encontrado(cfg, monkeypatch):
    answers = [{"remark": "x"}, {"elements": [{"lat": 37.0, "lon": -4.0}]}]
    monkeypatch.setattr(geocode, "overpass_query", lambda q, cfg: answers.pop(0))
    assert geocode.overpass_place(cfg, "Fuente Amarga", (37.0, -4.0)) is None
    assert geocode.overpass_place(cfg, "Fuente Amarga", (37.0, -4.0)) == (37.0, -4.0)


def _paraje(monkeypatch, *, center, town):
    """Los parajes del anuncio caen siempre en el mismo punto, que está en ``town``."""
    monkeypatch.setattr(
        geocode,
        "nominatim_search",
        lambda cfg, q: center if q.startswith("Antequera,") else (37.05, -4.50),
    )
    monkeypatch.setattr(geocode, "overpass_place", lambda cfg, name, anc: (37.06, -4.51))
    monkeypatch.setattr(geocode, "reverse_municipality", lambda cfg, lat, lon: town)


AD = ("Terreno en Fuente Amarga, Cerro Uno, Antequera", "Antequera")


@pytest.mark.parametrize(
    ("center", "expected"),
    [((37.02, -4.56), (37.02, -4.56, "municipio")), (None, (None, None, "?"))],
)
def test_un_paraje_sin_comprobar_no_se_usa_y_se_dice_una_vez(
    cfg, monkeypatch, caplog, center, expected
):
    _paraje(monkeypatch, center=center, town="")
    assert geocode.geocode(cfg, *AD) == expected
    assert [r.levelname for r in caplog.records] == ["WARNING"]
    assert "Antequera" in caplog.text and "no se sabe" in caplog.text


def test_sin_el_centro_del_municipio_el_paraje_tambien_se_comprueba(cfg, monkeypatch, caplog):
    _paraje(monkeypatch, center=None, town="Almogía")
    assert geocode.geocode(cfg, *AD) == (None, None, "?")
    assert not caplog.records  # se sabe que es otro
    _paraje(monkeypatch, center=None, town="Antequera")
    assert geocode.geocode(cfg, *AD) == (37.05, -4.50, "paraje")


def test_una_via_que_cruza_la_caja_sin_vertices_esta_a_menos_del_radio(cfg, fake_geo):
    via = {"tags": {"highway": "track", "name": "Cañada Inventada"}, "geometry": [None, None]}
    ctx = context.parse_context(37.0, -4.0, [via])
    assert (ctx["via_m"], ctx["via_name"]) == (300, "Cañada Inventada")
    fake_geo.way, fake_geo.context = None, {**fake_geo.context, **ctx, "urban_km": 4.0}
    p = Parcel("t", "T", 37.03, -4.62, size_m2=150_000, coord_precision="exacta")
    notes = evaluate_parcel(p, cfg).notes
    assert any("«Cañada Inventada» a menos de 300 m (OSM)" in n for n in notes)


def test_overpass_sin_elementos_no_se_guarda_como_sin_nucleos(cfg, monkeypatch):
    replies = [{}, {"elements": [{"tags": {"place": "town"}, "lat": 37.02, "lon": -4.0}]}]
    monkeypatch.setattr(context, "overpass_query", lambda q, c: replies.pop(0))
    assert not context.get_context(37.0, -4.0, cfg)["ok"]
    assert context.get_context(37.0, -4.0, cfg)["urban_km"] == pytest.approx(2.2, abs=0.1)


@pytest.mark.parametrize("bad", [0, 4])  # un vecino, y el centro
def test_una_elevacion_que_falta_no_es_terreno_llano(cfg, monkeypatch, bad):
    elevations = [100.0] * 9
    reply = SimpleNamespace(json=lambda: {"elevation": elevations})
    monkeypatch.setattr(terrain, "http_get", lambda *a: reply)
    elevations[bad] = float("nan")
    assert not terrain.get_slope(37.0, -4.0, cfg)["ok"]
    elevations[bad] = 100.0
    assert terrain.get_slope(37.0, -4.0, cfg)["slope_pct"] == 0  # el fallo no se guardó
