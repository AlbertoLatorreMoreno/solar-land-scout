"""Motor de puntuación: criterios, reglas de descarte y veredicto (sin red)."""

from __future__ import annotations

import pytest

from solar_agent.models import Parcel, from_source_label
from solar_agent.scoring import (
    evaluate_parcel,
    score_flood,
    score_slope,
    select_candidates,
)


def _parcel(**kw) -> Parcel:
    # Por defecto, coordenada exacta: así se prueba el motor con todas sus reglas.
    base = dict(
        id="t1", title="Parcela test", lat=37.03, lon=-4.62, size_m2=150_000,
        coord_precision="exacta",
    )  # fmt: skip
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


# ── Ubicación aproximada: veredicto provisional ──────────────────────


def test_con_ubicacion_aproximada_lo_que_depende_del_punto_no_descarta(cfg, fake_geo):
    fake_geo.protected.update(inside=True, name="Sierra", code="ES6170000", type="ZEC")
    res = evaluate_parcel(_parcel(coord_precision="aproximada", source="idealista"), cfg)
    prot = next(c for c in res.criteria if c.name == "Espacios protegidos")
    assert res.provisional and res.verdict == "REVISAR"
    assert prot.score == 0 and not prot.hard_fail and prot.would_discard
    assert res.notes[0].startswith("📍 Veredicto provisional") and "de Idealista" in res.notes[0]
    assert any("Descartaría por Espacios protegidos" in n for n in res.notes)


def test_la_misma_parcela_con_coordenada_exacta_si_descarta(cfg, fake_geo):
    fake_geo.protected.update(inside=True, name="Sierra", code="ES6170000", type="ZEC")
    res = evaluate_parcel(_parcel(), cfg)
    assert res.verdict == "DESCARTAR" and not res.provisional


def test_precision_desconocida_tambien_es_provisional(cfg, fake_geo):
    fake_geo.slope = {"ok": True, "slope_pct": 40.0, "elevation_m": 700.0}
    res = evaluate_parcel(_parcel(coord_precision=""), cfg)
    assert res.provisional and res.verdict == "REVISAR"


def test_superficie_insuficiente_descarta_aunque_sea_aproximada(cfg, fake_geo):
    res = evaluate_parcel(_parcel(size_m2=3_000, coord_precision="aproximada"), cfg)
    assert res.verdict == "DESCARTAR" and res.provisional


def test_puntuacion_baja_con_ubicacion_aproximada_no_descarta(cfg, fake_geo):
    # Todo lo que depende del punto, casi en cero (robusto a cambios de pesos).
    fake_geo.grid = {**fake_geo.grid, "substation_km": 9.8}
    fake_geo.slope = {"ok": True, "slope_pct": 29.5, "elevation_m": 700.0}
    fake_geo.pv = {"ok": True, "specific_yield": 1230.0, "plane_irradiation": 1600.0}
    fake_geo.protected.update(nearby=True, name="Sierra", code="ES6170000", type="ZEC")
    fake_geo.context = {**fake_geo.context, "urban_km": 30.0}
    exact = evaluate_parcel(_parcel(size_m2=25_000), cfg)
    approx = evaluate_parcel(_parcel(size_m2=25_000, coord_precision="aproximada"), cfg)
    assert exact.overall_score < cfg["verdict"]["review_min_score"]
    assert exact.verdict == "DESCARTAR" and approx.verdict == "REVISAR"


def test_suelo_urbano_segun_el_catastro_se_descarta(cfg, fake_geo):
    res = evaluate_parcel(_parcel(catastro_class="UR", ref_catastral="2906601UF7620N"), cfg)
    assert res.verdict == "DESCARTAR"
    assert "suelo urbano según el Catastro" in res.notes[0]


# ── Candidatos N1/N2 ──────────────────────────────────────────────────


def _res(pid, score, size_m2, price, verdict="REVISAR", precision="aproximada"):
    from solar_agent.models import CriterionScore, ViabilityResult

    p = _parcel(id=pid, size_m2=size_m2, price_eur=price, coord_precision=precision)
    surface = min(100.0, 50 + size_m2 / 2_000)  # basta con que crezca con la superficie
    return ViabilityResult(
        parcel=p, overall_score=score, verdict=verdict,
        criteria=[CriterionScore("Superficie", surface)],
    )  # fmt: skip


def test_candidatos_n1_n2_union_sin_relleno_y_doble(cfg):
    cfg["verifier"].update(n1=2, n2=2)
    results = [
        _res("a", 90, 20_000, 100_000),  # mejor puntuación, pequeña
        _res("b", 85, 100_000, 90_000),  # bien en las dos → doble candidato
        _res("c", 60, 100_000, 50_000),  # grande y la más barata por m²
        _res("d", 80, 20_000, 10_000),
        _res("e", 99, 200_000, 1, verdict="DESCARTAR"),  # descartada: no compite
        _res("f", 99, 200_000, 1, precision="exacta"),  # ya exacta: no hace falta
    ]
    chosen = select_candidates(results, cfg)
    assert [r.parcel.id for r in chosen] == ["a", "b", "c"]  # 3, no se rellena hasta 4
    tags = {r.parcel.id: r.candidate for r in results}
    assert tags["a"] == ["N1"] and tags["b"] == ["N1", "N2"] and tags["c"] == ["N2"]
    assert tags["d"] == [] and tags["e"] == [] and tags["f"] == []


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
