"""Motor de puntuación: criterios, reglas de descarte y veredicto (sin red)."""

from __future__ import annotations

import pytest

from solar_agent import report
from solar_agent.models import Parcel, from_source_label
from solar_agent.scoring import (
    evaluate_parcel,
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


def test_lejos_de_subestacion_con_linea_cerca_queda_en_revisar(cfg, fake_geo):
    cfg["verdict"]["viable_min_score"] = 60  # por alta que sea la nota, no pasa de REVISAR
    fake_geo.grid.update(substation_km=12.0, near_line_km=3.2)
    res = evaluate_parcel(_parcel(), cfg)
    assert res.overall_score >= 60 and res.verdict == "REVISAR"
    assert any("está a 12.0 km" in n and "distribuidora" in n for n in res.notes)
    assert not any("Descarte automático" in n for n in res.notes)


def test_superficie_insuficiente_descarta(cfg, fake_geo):
    res = evaluate_parcel(_parcel(size_m2=5_000), cfg)  # 0,5 ha
    assert res.verdict == "DESCARTAR"


DOWN = {"ok": False, "error": "timeout"}


@pytest.mark.parametrize("part", ["slope", "grid", "protected", "flood"])
def test_sin_un_dato_que_puede_descartar_no_hay_viable(cfg, fake_geo, part):
    setattr(fake_geo, part, dict(DOWN))
    res = evaluate_parcel(_parcel(), cfg)
    assert res.overall_score >= cfg["verdict"]["viable_min_score"]
    assert res.verdict == "REVISAR"
    assert any("datos incompletos" in n for n in res.notes)


def test_si_el_dato_que_falta_no_cambia_el_veredicto_hay_viable(cfg, fake_geo):
    fake_geo.context = dict(DOWN)
    fake_geo.pv = dict(DOWN)
    res = evaluate_parcel(_parcel(), cfg)
    assert res.verdict == "VIABLE"
    assert any("con el peor valor esperable" in n for n in res.notes)
    assert any("Sin comprobar por falta de OpenStreetMap" in n for n in res.notes)


def test_si_el_dato_que_falta_puede_cambiar_el_veredicto_no_hay_viable(cfg, fake_geo):
    fake_geo.grid["substation_km"] = 7.0
    fake_geo.protected["nearby"] = True
    assert evaluate_parcel(_parcel(), cfg).verdict == "VIABLE"
    fake_geo.context = dict(DOWN)
    res = evaluate_parcel(_parcel(), cfg)
    assert res.overall_score >= 70 and res.verdict == "REVISAR"


@pytest.mark.parametrize("change", ["fuera", "panel"])
def test_el_minimo_de_irradiacion_solo_vale_en_andalucia_y_con_el_panel_usual(
    cfg, fake_geo, change
):
    fake_geo.pv = dict(DOWN)
    where = {"lat": 40.0, "lon": -4.0} if change == "fuera" else {}
    if change == "panel":
        cfg["plant"]["panel_tilt_deg"] = 90
    assert evaluate_parcel(_parcel(**where), cfg).verdict == "REVISAR"


def test_no_se_descarta_por_nota_si_el_dato_que_falta_podria_salvarla(cfg, fake_geo):
    fake_geo.slope["slope_pct"] = 24.0
    fake_geo.protected["nearby"] = True
    fake_geo.grid["substation_km"] = 8.5
    fake_geo.context["urban_km"] = 14.0
    small = _parcel(size_m2=20_000)  # con todos los datos, 46 puntos
    assert evaluate_parcel(small, cfg).verdict == "REVISAR"
    fake_geo.pv = dict(DOWN)
    res = evaluate_parcel(small, cfg)
    assert res.overall_score < 45 and res.verdict == "REVISAR"


def test_datos_incompletos_se_puede_desactivar(cfg, fake_geo):
    cfg["verdict"]["require_complete_data"] = False
    fake_geo.context = {"ok": False, "error": "timeout"}
    assert evaluate_parcel(_parcel(), cfg).verdict == "VIABLE"


# ── Inundabilidad: mapa oficial ───────────────────────────────────────────


def _flood(res):
    return next(c for c in res.criteria if c.name == "Inundabilidad")


def test_si_falla_el_mapa_de_inundacion_no_hay_viable(cfg, fake_geo):
    fake_geo.flood = {"ok": False, "error": "timeout"}
    res = evaluate_parcel(_parcel(), cfg)
    assert _flood(res).score == 50.0 and _flood(res).detail.startswith("No disponible")
    assert res.verdict == "REVISAR"


@pytest.mark.parametrize(
    ("years", "points", "verdict"), [(10, 15, "REVISAR"), (100, 15, "REVISAR"), (500, 50, "VIABLE")]
)
def test_zona_inundable_oficial(cfg, fake_geo, years, points, verdict):
    fake_geo.flood.update(years=years, depth_m=1.6)
    res = evaluate_parcel(_parcel(), cfg)
    assert _flood(res).score == points and f"{years} años" in _flood(res).detail
    assert res.overall_score >= cfg["verdict"]["viable_min_score"]  # lo frena el tope, no la nota
    assert res.verdict == verdict
    assert any("flujo preferente" in n for n in res.notes) is (verdict == "REVISAR")


def test_sin_estudiar_no_puntua_y_su_peso_se_reparte(cfg, fake_geo):
    fake_geo.flood["studied"] = False
    fake_geo.slope["slope_pct"] = 14.0  # que no sean todos 100
    res = evaluate_parcel(_parcel(), cfg)
    assert _flood(res).score is None
    names = {"Superficie": "surface", "Pendiente": "slope", "Irradiación": "irradiation"}
    names |= {"Conexión a red": "grid_distance", "Espacios protegidos": "protected_area"}
    names["Acceso / núcleos"] = "access_urban"
    rest = [(c.score, cfg["weights"][names[c.name]]) for c in res.criteria if c.name in names]
    assert len(rest) == 6
    mean = sum(s * w for s, w in rest) / sum(w for _, w in rest)
    assert res.overall_score == pytest.approx(mean, abs=0.051)
    assert res.verdict == "VIABLE"  # no estudiado no es lo mismo que un dato que ha fallado
    assert any("Nadie ha estudiado" in n for n in res.notes)


def test_un_cauce_cerca_en_llano_avisa_pero_no_puntua(cfg, fake_geo):
    fake_geo.flood["studied"] = False
    far = evaluate_parcel(_parcel(), cfg)
    fake_geo.context["river_km"] = 0.22
    near = evaluate_parcel(_parcel(), cfg)
    assert near.overall_score == far.overall_score
    assert any("cauce a 220 m" in n for n in near.notes)
    assert not any("cauce" in n for n in far.notes)


def test_un_cauce_a_menos_de_200_m_avisa_en_el_acceso_y_no_puntua(cfg, fake_geo):
    far = evaluate_parcel(_parcel(), cfg)
    fake_geo.context["river_km"] = 0.05
    near = evaluate_parcel(_parcel(), cfg)
    access = [next(c for c in r.criteria if c.name == "Acceso / núcleos") for r in (far, near)]
    assert access[0].score == access[1].score and near.overall_score == far.overall_score
    assert "cauce a 50 m" in access[1].detail and "cauce" not in access[0].detail


def test_una_configuracion_propia_anterior_tambien_avisa_del_cauce(cfg, fake_geo):
    cfg["thresholds"]["flood"] = {"river_high_m": 250, "river_med_m": 700, "flat_slope_pct": 4}
    fake_geo.flood["studied"] = False
    fake_geo.context["river_km"] = 0.22
    assert any("cauce a 220 m" in n for n in evaluate_parcel(_parcel(), cfg).notes)


def test_lo_que_no_puntua_se_muestra_como_tal(cfg, fake_geo, tmp_path, capsys):
    fake_geo.flood["studied"] = False
    res = evaluate_parcel(_parcel(), cfg)
    report.print_report([res])
    assert "no puntúa  · Sin estudiar en el mapa oficial" in capsys.readouterr().out
    report.write_csv([res], str(tmp_path / "r.csv"))
    header, row = (tmp_path / "r.csv").read_text(encoding="utf-8-sig").splitlines()
    assert dict(zip(header.split(","), row.split(","), strict=True))["Inundabilidad"] == ""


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
    fake_geo.way = None  # el inventario oficial no contesta
    res = evaluate_parcel(_parcel(), cfg)
    assert len(calls) == 1  # una sola consulta de contexto por parcela
    assert any("Cordel de Ronda" in n and "REVPA" in n for n in res.notes)
