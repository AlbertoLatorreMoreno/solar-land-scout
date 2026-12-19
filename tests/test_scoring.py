"""Motor de puntuación: criterios, reglas de descarte y veredicto (sin red)."""

from __future__ import annotations

import pytest

from solar_agent.models import Parcel, from_source_label
from solar_agent.scoring import (
    evaluate_parcel,
    refine_with_geolocation,
    score_flood,
    score_slope,
)


def _parcel(**kw) -> Parcel:
    base = dict(id="t1", title="Parcela test", lat=37.03, lon=-4.62, size_m2=150_000)
    base.update(kw)
    return Parcel(**base)


def test_parcela_ideal_es_viable(cfg, fake_geo):
    res = evaluate_parcel(_parcel(), cfg)
    assert res.verdict == "VIABLE"
    assert res.overall_score >= cfg["verdict"]["viable_min_score"]
    assert res.potential_mw == 7.5  # 15 ha / 2 ha/MW
    assert len(res.criteria) == 7


def test_dentro_de_red_natura_descarta(cfg, fake_geo):
    fake_geo.protected.update(inside=True, nearby=True, name="Laguna", code="ES0000033")
    res = evaluate_parcel(_parcel(), cfg)
    assert res.verdict == "DESCARTAR"
    assert any("Descarte automático por Espacios protegidos" in n for n in res.notes)


def test_subestacion_demasiado_lejos_descarta(cfg, fake_geo):
    fake_geo.grid["substation_km"] = 12.0  # > max_km (10)
    res = evaluate_parcel(_parcel(), cfg)
    assert res.verdict == "DESCARTAR"
    grid = next(c for c in res.criteria if c.name == "Conexión a red")
    assert grid.hard_fail and grid.score == 0


def test_superficie_insuficiente_descarta(cfg, fake_geo):
    res = evaluate_parcel(_parcel(size_m2=5_000), cfg)  # 0,5 ha
    assert res.verdict == "DESCARTAR"


def test_inundabilidad_sin_datos_no_es_riesgo_bajo(cfg, fake_geo):
    """Regresión: un fallo de Overpass puntuaba 100 («sin cauces»)."""
    fake_geo.context = {"ok": False, "error": "timeout"}
    flood = score_flood(_parcel(), cfg, fake_geo.slope, fake_geo.context)
    assert flood.score == 50.0
    assert flood.detail.startswith("No disponible")


def test_viable_con_datos_incompletos_queda_en_revisar(cfg, fake_geo):
    fake_geo.context = {"ok": False, "error": "timeout"}  # sin acceso ni inundabilidad
    res = evaluate_parcel(_parcel(), cfg)
    assert res.overall_score >= cfg["verdict"]["viable_min_score"]
    assert res.verdict == "REVISAR"
    assert any("datos incompletos" in n for n in res.notes)


def test_datos_incompletos_se_puede_desactivar(cfg, fake_geo):
    cfg["verdict"]["require_complete_data"] = False
    fake_geo.context = {"ok": False, "error": "timeout"}
    assert evaluate_parcel(_parcel(), cfg).verdict == "VIABLE"


def test_cauce_cercano_en_llano_sugiere_inundabilidad(cfg, fake_geo):
    fake_geo.context["river_km"] = 0.1  # 100 m
    fake_geo.slope["slope_pct"] = 1.0
    flood = score_flood(_parcel(), cfg, fake_geo.slope, fake_geo.context)
    assert flood.score == 15.0
    assert "SNCZI" in flood.detail


@pytest.mark.parametrize(
    ("slope", "low", "high", "hard"),
    [
        (3.0, 100, 100, False),  # óptima
        (10.0, 70, 100, False),  # aceptable
        (20.0, 30, 70, False),  # sobrecoste
        (28.0, 0, 30, False),  # sobrecoste alto
        (35.0, 0, 0, True),  # inviable
    ],
)
def test_tramos_de_pendiente(cfg, slope, low, high, hard):
    c = score_slope({"ok": True, "slope_pct": slope, "elevation_m": 100}, cfg)
    assert low <= c.score <= high
    assert c.hard_fail is hard


def test_pendiente_en_tramo_de_sobrecoste_anade_aviso(cfg, fake_geo):
    fake_geo.slope["slope_pct"] = 20.0
    res = evaluate_parcel(_parcel(), cfg)
    assert any("sobrecoste" in n for n in res.notes)


def test_aviso_de_nucleo_a_menos_de_3_km(cfg, fake_geo):
    fake_geo.context["urban_km"] = 1.2
    res = evaluate_parcel(_parcel(), cfg)
    assert any("Instrucción 1/2025" in n for n in res.notes)


def test_coordenada_exacta_no_se_relocaliza(cfg, fake_geo, monkeypatch):
    from solar_agent import scoring

    def boom(*a, **kw):  # no debe llamarse
        raise AssertionError("no debería geolocalizar una coordenada exacta")

    monkeypatch.setattr(scoring, "geolocate_listing", boom)
    res = evaluate_parcel(_parcel(coord_precision="exacta"), cfg)
    assert refine_with_geolocation(res, cfg) is res
    assert not any(n.startswith("📍") for n in res.notes)


def test_sin_datos_de_anuncio_avisa_sin_gramatica_rota(cfg, fake_geo):
    res = refine_with_geolocation(evaluate_parcel(_parcel(source="manual"), cfg), cfg)
    note = next(n for n in res.notes if n.startswith("📍"))
    assert "del anuncio" in note and "de el" not in note


@pytest.mark.parametrize(
    ("src", "expected"),
    [
        ("manual", "del anuncio"),
        ("idealista", "de Idealista"),
        ("subastas-boe", "de la subasta (BOE)"),
        ("demo", "del ejemplo"),
        ("", "del anuncio"),
    ],
)
def test_from_source_label(src, expected):
    assert from_source_label(src) == expected


def test_sin_superficie_no_puede_ser_viable(cfg, fake_geo):
    """Regresión: sin superficie (p. ej. una subasta sin m²) salía VIABLE 88."""
    res = evaluate_parcel(_parcel(size_m2=None), cfg)
    surface = next(c for c in res.criteria if c.name == "Superficie")
    assert surface.detail.startswith("No disponible")
    assert res.verdict == "REVISAR"


def test_via_pecuaria_sale_del_contexto_sin_otra_consulta(cfg, fake_geo, monkeypatch):
    from solar_agent import scoring

    calls = []

    def ctx(lat, lon, cfg):
        calls.append((lat, lon))
        return {**fake_geo.context, "via_m": 120, "via_name": "Cordel de Ronda"}

    monkeypatch.setattr(scoring, "get_context", ctx)
    res = evaluate_parcel(_parcel(), cfg)
    assert len(calls) == 1  # una sola consulta de contexto por parcela
    assert any("Cordel de Ronda" in n and "REVPA" in n for n in res.notes)
