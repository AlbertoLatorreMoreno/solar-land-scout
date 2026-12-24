"""Si el Catastro no contesta: ni «no existe» ni conclusiones; se usan las descargas locales."""

from __future__ import annotations

import pytest
import requests
from test_catastro_atom import _parcel as gml_parcel
from test_evidence import X, Y
from test_verification import _parcel, _row, ficha  # noqa: F401
from test_verifier import FakeClaude, claude_json

from solar_agent import verification as ver
from solar_agent.agents.tools import Toolbox
from solar_agent.geo import catastro_atom as atom
from solar_agent.geo import catastro_local as local
from solar_agent.geo import geolocate as gl
from solar_agent.scoring import evaluate_parcel

REF = "41016A00400056"


@pytest.fixture
def caido(monkeypatch):
    """Todas las consultas al servicio web fallan por el límite."""

    def http_get(url, params, cfg, **kw):
        raise requests.HTTPError("403")

    monkeypatch.setattr(gl, "http_get", http_get)
    monkeypatch.setattr(gl, "_limit_until", [0.0])


@pytest.fixture
def descargas(monkeypatch):
    zone, parcels = atom.parse_gml("<F>" + gml_parcel(REF, X, Y, X + 100, Y + 50) + "</F>")
    muni = atom.Municipality("41016", zone, parcels)
    monkeypatch.setattr(local, "municipality_parcels", lambda c, code: {"41016": muni}.get(code))
    monkeypatch.setattr(local, "find_municipality", lambda c, p, m: "41016")
    monkeypatch.setattr(
        local, "atom_municipalities", lambda c, p: {"41016": {"nombre": "BOLLULLOS"}}
    )
    return muni


@pytest.fixture
def sin_descargas(monkeypatch):
    monkeypatch.setattr(local, "municipality_parcels", lambda c, code: None)
    monkeypatch.setattr(local, "find_municipality", lambda c, p, m: None)


@pytest.mark.parametrize("lat, lon", [(36.72, -4.42), (37.9, -6.1), (37.5, -2.0)])
def test_coordenadas_ida_y_vuelta(lat, lon):
    for zone in (29, 30):
        got = atom.from_utm(*atom.to_utm(lat, lon, zone), zone)
        assert got == pytest.approx((lat, lon), abs=1e-7)


def test_valida_con_las_descargas(cfg, caido, descargas):
    v = ver.validate_location(REF, municipality="Bollullos", surface_m2=5_000, cfg=cfg)
    assert v["ok"] and v["cls"] == "RU" and v["surface_m2"] == 5_000
    assert atom.to_utm(v["lat"], v["lon"], descargas.zone) == pytest.approx((X + 50, Y + 25), abs=1)
    # Con la web caída, lo que no está en las descargas no «no existe»: no se sabe.
    v = ver.validate_location("41016A00400999", municipality="Bollullos", cfg=cfg)
    assert not v["ok"] and v["unavailable"] and v["checks"]["exists"] is None


def test_con_la_descarga_cat_no_se_pregunta_a_la_web(cfg, descargas, monkeypatch):
    monkeypatch.setattr(ver, "has_cat", lambda ref, c: ref == REF)
    for f in ("cadastral_ref_details", "cadastral_ref_to_coords"):
        monkeypatch.setattr(ver, f, lambda *a: pytest.fail("no hace falta la web"))
    assert ver.validate_location(REF, municipality="Bollullos", cfg=cfg)["ok"]
    options = ver._shortlist({"status": "ambigua", "ranking": [_row(REF, 0.5)]}, cfg, "Bollullos")
    assert options[0]["lat"] == pytest.approx(37.3, abs=1)


def test_las_herramientas_dicen_que_no_contesta(cfg, caido, sin_descargas):
    box = Toolbox(cfg)
    for out in (
        box.parcel(REF),
        box.polygon_parcel("Sevilla", "Bollullos", "4", "56"),
        box.nearby(37.3, -6.1),
    ):
        assert not out["found"] and "NO significa que la parcela no exista" in out["error"]
    assert all(c["error"] for c in box.calls)


def test_las_herramientas_usan_las_descargas(cfg, caido, descargas):
    box = Toolbox(cfg)
    assert box.parcel(REF)["municipio"] == "BOLLULLOS"
    got = box.polygon_parcel("Sevilla", "Bollullos", "4", "56")
    assert got == {"found": True, "ref_catastral": REF}


def test_una_propuesta_sin_comprobar_no_es_un_rechazo(cfg, fake_geo, caido, sin_descargas, ficha):  # noqa: F811
    ficha["res"] = {"status": "aceptada", "ranking": [_row(REF, 0.95)], "p_none": 0.0}
    r = ver.verify_result(evaluate_parcel(_parcel(), cfg), cfg)
    v = r.verification
    assert v["status"] != "rechazada" and v["error_kind"] == "catastro" and r.provisional
    assert v["ref_catastral"] == REF and "no contesta" in r.notes[-1]


def test_no_se_gasta_el_agente_si_no_puede_buscar(cfg, fake_geo, caido, sin_descargas, monkeypatch):
    monkeypatch.setattr(ver, "catastro_limited", lambda: True)
    monkeypatch.setattr(ver, "_by_evidence", lambda *a, **k: None)
    monkeypatch.setattr(ver, "_cascade", lambda *a: None)
    fake = FakeClaude(claude_json({"ref_catastral": None}))
    v = ver.verify_result(
        evaluate_parcel(_parcel(), cfg), cfg, use_agent=True, runner=fake
    ).verification
    assert v["status"] == "error" and v["error_kind"] == "catastro" and not fake.calls


def test_si_un_servicio_corta_los_demas_no_preguntan(cfg, monkeypatch):
    calls = []

    def http_get(url, params, cfg):
        calls.append(url)
        r = requests.Response()
        r.status_code, r._content = 403, b"Ha superado el limite de peticiones por hora"
        raise requests.HTTPError("403", response=r)

    monkeypatch.setattr(gl, "http_get", http_get)
    monkeypatch.setattr(gl, "_limit_until", [0.0])
    before = gl.service_failures()
    assert gl.cadastral_ref_to_coords(REF, cfg) is None and gl.catastro_limited()
    assert gl.cadastral_ref_details(REF, cfg) is None
    assert gl.poligono_parcela_to_ref("SEVILLA", "BOLLULLOS", "4", "56", cfg) is None
    assert gl.parcels_near(37.3, -6.1, cfg) == []
    assert len(calls) == 1 and gl.service_failures() == before + 4
