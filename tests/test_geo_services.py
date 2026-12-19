"""Overpass (espejos), contexto OSM y geocodificación — sin red."""

from __future__ import annotations

import pytest
import requests

from solar_agent import geo
from solar_agent.geo import context, geocode
from solar_agent.geo import overpass_query as run_overpass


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
            "center": {"lat": 37.0, "lon": -4.001},
        },
        {"tags": {"place": "village", "name": "Pueblo"}, "lat": 37.02, "lon": -4.0},
        {
            "tags": {"highway": "track", "name": "Cordel de Ronda"},
            "center": {"lat": 37.0, "lon": -4.002},
        },
    ]
    ctx = context.parse_context(37.0, -4.0, els)
    assert ctx["ok"] is True
    assert ctx["river_km"] == pytest.approx(0.089, abs=0.01)
    assert ctx["urban_name"] == "Pueblo"
    assert ctx["via_name"] == "Cordel de Ronda"  # el arroyo NO es vía pecuaria
    assert 150 <= ctx["via_m"] <= 200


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
