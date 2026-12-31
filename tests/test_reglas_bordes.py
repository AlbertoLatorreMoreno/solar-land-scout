"""Bordes de las reglas: lo que se retiene, lo que no es firme y lo que se cuenta de ello."""

from __future__ import annotations

import json
import os

import pytest
import requests

from solar_agent import scoring
from solar_agent.dashboard import write_dashboard
from solar_agent.geo import protected
from solar_agent.models import Parcel, ViabilityResult
from solar_agent.scoring import evaluate_parcel, grid_criterion, score_surface
from webapp import build_data


def _parcel(**kw) -> Parcel:
    base = dict(id="t", title="T", lat=37.03, lon=-4.62, size_m2=150_000, coord_precision="exacta")
    return Parcel(**{**base, **kw})


@pytest.mark.parametrize(
    ("ha", "verdict"), [(0.9, "DESCARTAR"), (1.0, "REVISAR"), (1.9, "REVISAR"), (2.0, "VIABLE")]
)
def test_por_debajo_del_minimo_no_hay_viable(cfg, fake_geo, ha, verdict):
    res = evaluate_parcel(_parcel(size_m2=ha * 10_000), cfg)
    assert res.overall_score >= 70 and res.verdict == verdict


def _pobre(geo):
    """Regular en todo lo que depende del punto, pero sin ningún descarte."""
    geo.slope["slope_pct"] = 24.0
    geo.protected.update(nearby=True, name="Sierra")
    geo.context["urban_km"] = 11.0


@pytest.mark.parametrize(
    "extra", [{"fallback": True, "source": "OpenStreetMap"}, {"near_line_error": "caído"}]
)
def test_una_red_sin_datos_firmes_no_descarta_por_nota(cfg, fake_geo, extra):
    _pobre(fake_geo)
    fake_geo.grid.update(substation_km=None, **extra)
    res = evaluate_parcel(_parcel(size_m2=30_000), cfg)
    assert res.overall_score < 45 and res.verdict == "REVISAR"


def test_el_descarte_por_nota_dice_por_que(cfg, fake_geo):
    _pobre(fake_geo)
    fake_geo.grid.update(substation_km=12.0, near_line_km=3.0)
    res = evaluate_parcel(_parcel(size_m2=30_000), cfg)
    assert res.verdict == "DESCARTAR"
    assert any("puntuación" in n.lower() and "45" in n for n in res.notes)


@pytest.fixture
def solo_osm(cfg, fake_geo, monkeypatch):
    """Ni la EEA ni la Junta contestan; OpenStreetMap devuelve lo que se le diga."""
    found = []

    def down(*a, **k):
        raise requests.ConnectionError("caído")

    monkeypatch.setattr(protected, "http_get", down)
    monkeypatch.setattr(protected, "overpass_query", lambda q, c: {"elements": found})
    monkeypatch.setattr(scoring, "get_protected", protected.get_protected)
    return found


def test_osm_no_sabe_si_se_esta_dentro_y_no_hay_viable(cfg, solo_osm):
    # El borde de un parque de 20 km pasa a menos de 1 km: el punto puede estar dentro.
    solo_osm.append({"center": {"lat": 37.12, "lon": -4.62}, "tags": {"name": "Parque"}})
    assert evaluate_parcel(_parcel(), cfg).verdict == "REVISAR"


def test_osm_no_descarta_por_dentro_de_red_natura(cfg, fake_geo, solo_osm):
    # Solo se sabe dónde está el centro de la caja del espacio, aquí a 10 m del punto.
    solo_osm.append({"center": {"lat": 37.0301, "lon": -4.62}, "tags": {"name": "Parque"}})
    assert evaluate_parcel(_parcel(), cfg).verdict == "REVISAR"
    # Tampoco lo que las versiones anteriores dejaron guardado como «dentro».
    fake_geo.protected.update(inside=True, nearby=True, source=protected.OSM_SOURCE)
    c = scoring.score_protected(_parcel(), cfg, fake_geo.protected)
    assert c.needs_review and not c.hard_fail and "DENTRO" not in c.detail


@pytest.mark.parametrize("near", [True, False])
def test_con_osm_elegido_tampoco_hay_viable(cfg, solo_osm, near):
    cfg["providers"]["protected"] = "osm"
    if near:
        solo_osm.append({"center": {"lat": 37.12, "lon": -4.62}, "tags": {"name": "Parque"}})
    assert evaluate_parcel(_parcel(), cfg).verdict == "REVISAR"


def test_osm_solo_tampoco_descarta_por_nota(cfg, fake_geo, solo_osm):
    _pobre(fake_geo)
    fake_geo.grid.update(substation_km=12.0, near_line_km=3.0)
    solo_osm.append({"center": {"lat": 37.0, "lon": -4.601}, "tags": {"name": "Parque"}})
    res = evaluate_parcel(_parcel(size_m2=30_000), cfg)
    assert res.overall_score < 45 and res.verdict == "REVISAR"


def test_sin_osm_no_se_dice_que_falten_las_vias_si_el_inventario_contesta(cfg, fake_geo):
    fake_geo.context = {"ok": False, "error": "timeout"}
    for way, said in ((None, True), ({}, False)):
        fake_geo.way = way
        res = evaluate_parcel(_parcel(), cfg)
        note = next(n for n in res.notes if "Sin comprobar por falta" in n)
        assert res.verdict == "VIABLE" and ("vías pecuarias" in note) is said


def test_con_datos_incompletos_se_dice_tambien_lo_que_la_retiene(cfg, fake_geo):
    fake_geo.flood.update(years=100, depth_m=1.0)
    fake_geo.context = {"ok": False, "error": "timeout"}
    res = evaluate_parcel(_parcel(), cfg)
    assert res.verdict == "REVISAR"
    assert any("Inundabilidad lo deja en REVISAR" in n for n in res.notes)


def test_la_que_falla_se_cuenta_en_el_dashboard(cfg, tmp_path):
    failed = ViabilityResult.not_analyzed(_parcel(title="Finca caída"), RuntimeError("x"))
    write_dashboard([failed], cfg, str(tmp_path / "d.html"))
    html = (tmp_path / "d.html").read_text(encoding="utf-8")
    assert '"SIN ANALIZAR": 1' in html and "'SIN ANALIZAR':'#" in html


def test_los_redondeos_no_contradicen_la_decision(cfg):
    detail = score_surface(_parcel(size_m2=19_900), cfg)[0].detail
    assert "1.99 ha" in detail
    assert "1.999 ha" in score_surface(_parcel(size_m2=19_990), cfg)[0].detail
    res = {"ok": True, "substation_km": 10.04, "source": "x"}
    c = grid_criterion(res, cfg)
    assert c.hard_fail and "10.04 km" in c.detail


def test_el_mar_no_tiene_flujo_preferente(cfg, fake_geo):
    fake_geo.flood.update(years=100, depth_m=1.0, sea=True)
    res = evaluate_parcel(_parcel(), cfg)
    assert res.verdict == "REVISAR"
    assert not any("flujo preferente" in n for n in res.notes)


# ── Lo afinado con el botón frente a un análisis posterior ──────

REF = "29015A00100001"
_VER = {"status": "verificada", "surface_checked": True, "ref_catastral": REF}


def _build(tmp_path, monkeypatch, saved_at, analyzed_at, ref=REF):
    monkeypatch.setattr(build_data, "DATA", str(tmp_path))
    parcel = {"id": "a", "title": "T", "lat": 37.0, "lon": -4.6, "size_m2": 9e4}
    parcel |= {"ref_catastral": ref, "coord_precision": "exacta"}
    new = {"parcel": parcel, "verdict": "REVISAR", "overall_score": 68.0, "verification": _VER}
    results = tmp_path / "results.json"
    results.write_text(json.dumps([new]), encoding="utf-8")
    os.utime(results, (analyzed_at, analyzed_at))
    old = {"verdict": "DESCARTAR", "score": 60.0, "size_m2": 9e4, "ref_catastral": REF}
    old |= {"verification": _VER, "notes": ["📍 x"]} | ({"saved_at": saved_at} if saved_at else {})
    (tmp_path / "geo_overrides.json").write_text(json.dumps({"a": old}), encoding="utf-8")
    return build_data.build_properties([str(results)], str(tmp_path / "p.local.js"))[0]


@pytest.mark.parametrize(
    ("saved_at", "verdict"), [(None, "REVISAR"), (1e9, "REVISAR"), (3e9, "DESCARTAR")]
)
def test_manda_el_analisis_mas_reciente_de_la_misma_parcela(
    tmp_path, monkeypatch, saved_at, verdict
):
    assert _build(tmp_path, monkeypatch, saved_at, 2e9)["verdict"] == verdict


def test_si_el_boton_eligio_otra_parcela_se_respeta_y_se_avisa(tmp_path, monkeypatch):
    prop = _build(tmp_path, monkeypatch, 1e9, 2e9, ref="29015A00100002")
    assert prop["verdict"] == "DESCARTAR"
    assert any("anterior al último análisis" in n for n in prop["notes"])
