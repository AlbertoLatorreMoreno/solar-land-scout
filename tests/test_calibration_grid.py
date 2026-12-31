"""Alternativas al descarte de los 10 km: medida, elección y confirmación (datos inventados)."""

from __future__ import annotations

import json

import pytest

from solar_agent import calibration as cal
from solar_agent import calibration_grid as grid
from solar_agent.geo import shapes
from solar_agent.geo.grid import parse_lines

LAT = 37.0
KM_LAT = 1000 / shapes.M_PER_DEG  # un kilómetro en grados de latitud
# Una línea recta de oeste a este por LAT, de lon -5,0 a -4,0.
LINES = parse_lines(
    [{"geometry": {"type": "LineString", "coordinates": [[-5.0, LAT], [-4.0, LAT]]}}]
)


def row(cfg, i, label, *, far=True, area=None, line=False, natura=False, others=80.0, **extra):
    """Fila puntuada: lejos o cerca de la red, con o sin línea al lado."""
    base = {"score": others, "hard_fail": False, "needs_review": False}
    crit = {k: dict(base) for k in cal.CRITERIA.values()}
    crit["grid_distance"].update(score=0.0 if far else 90.0, hard_fail=far)
    if natura:
        crit["protected_area"].update(score=0.0, hard_fail=True)
    r = {
        "id": f"p{i}",
        "label": label,
        "group": "plant" if label else "rustic",
        "cell": str(i % 5),
        "lat": LAT + (2 if line else 60) * KM_LAT,
        "lon": -4.5,
        "criteria": crit,
        "missing": [],
        **extra,
    }
    if label:
        r["area_ha"] = area or 40.0
    s, weights = cal.row_scenario(r), cal.current_weights(cfg)
    return {**r, "score": s.total(weights), "verdict": s.verdict(weights, cfg)}


@pytest.fixture
def rows(cfg):
    """4 plantas lejanas (2 pequeñas, 2 con línea, una de ellas en Red Natura) y 6 puntos."""
    data = [
        row(cfg, 0, 1, area=5),
        row(cfg, 1, 1, area=5, line=True),
        row(cfg, 2, 1, line=True, natura=True),
        row(cfg, 3, 1),
        *(row(cfg, 10 + i, 0, line=i < 2) for i in range(6)),
        *(row(cfg, 20 + i, 1, far=False, area=5 if i < 2 else 40) for i in range(4)),
        *(row(cfg, 30 + i, 0, far=False, others=60) for i in range(2)),
    ]
    assert [r["verdict"] for r in data[:10]] == ["DESCARTAR"] * 10
    return data


def test_cada_opcion_libera_a_quien_dice(cfg, rows):
    m = grid.measure(rows, LINES, cfg, n_boot=20)
    assert m["discarded_now"] == {"random": 6, "plants": 4}
    meet = {k: (o["plants_meet"], o["random_meet"]) for k, o in m["options"].items()}
    assert m["share_small_plants"] == 0.5  # 4 de 8
    assert meet == {
        "A": (4, [6, 6, 6]),
        "B": (2, [0, 3, 6]),
        "C": (2, [2, 2, 2]),
        "D": (3, [2, 4, 6]),
    }
    # La planta de Red Natura cumple la condición, pero la sigue descartando su propia regla.
    assert {k: o["plants_freed"] for k, o in m["options"].items()} == {
        "A": 3,
        "B": 2,
        "C": 1,
        "D": 2,
    }


def test_lo_liberado_pasa_a_revisar_nunca_a_viable(cfg):
    r = row(cfg, 0, 1, others=100.0)  # 76 puntos: sin tope sería VIABLE
    assert r["score"] >= cfg["verdict"]["viable_min_score"]
    weights = cal.current_weights(cfg)
    assert grid._after(r, True, weights, cfg)[0] == "REVISAR"
    assert grid._after(r, False, weights, cfg)[0] == "DESCARTAR"


def test_una_nota_baja_sigue_descartando(cfg):
    r = row(cfg, 0, 1, others=40.0)
    assert grid._after(r, True, cal.current_weights(cfg), cfg)[0] == "DESCARTAR"


def test_minimo_exigido_a_cada_opcion(cfg, rows):
    checks = {k: o["checks"] for k, o in grid.measure(rows, LINES, cfg, 20)["options"].items()}
    assert checks["A"]["recovers_enough"] and checks["A"]["plants_per_random"]  # 3 por 6
    assert not checks["C"]["recovers_enough"]  # 1 de 4


def _options(**freed_passes):
    return {
        k: dict(zip(("plants_freed", "passes"), freed_passes.get(k, (0, False)), strict=True))
        for k in grid.OPTIONS
    }


def test_la_medida_no_depende_de_la_regla_que_tenga_el_motor(cfg, rows):
    before = grid.measure(rows, LINES, cfg, n_boot=20)
    for r in rows:  # como los deja el motor cuando ya aplica la opción C
        c = r["criteria"]["grid_distance"]
        if c["hard_fail"] and r["lat"] < LAT + 5 * KM_LAT:
            c.update(hard_fail=False, needs_review=True)
            r["verdict"] = cal.row_scenario(r).verdict(cal.current_weights(cfg), cfg)
    assert any(r["verdict"] == "REVISAR" for r in rows)
    assert grid.measure(rows, LINES, cfg, n_boot=20) == before


def test_cerca_pero_sin_dato_firme_no_cuenta_como_lejos(cfg):
    r = row(cfg, 0, 1, far=False)
    r["criteria"]["grid_distance"]["needs_review"] = True  # fuera de Andalucía, o sin catálogo
    assert not grid._is_far(r)
    assert grid._after(r, False, cal.current_weights(cfg), cfg)[0] == "REVISAR"


def test_la_alternativa_solo_toca_lo_no_estudiado(cfg):
    unstudied, dry = row(cfg, 0, 1, far=False), row(cfg, 1, 1, far=False)
    unstudied["criteria"]["flood"]["score"] = None
    unstudied["score"] = 0.0  # para ver que se vuelve a calcular
    alt, same = grid.with_alternative([unstudied, dry], cfg)
    assert alt["criteria"]["flood"]["score"] == 90.0 and same == dry
    w = cal.current_weights(cfg)
    good = w["grid_distance"] + w["flood"]  # con 90 puntos; los demás criterios, con 80
    assert alt["score"] == pytest.approx(90 * good + 80 * (1 - good), abs=0.051)
    assert alt["verdict"] == "VIABLE"
    assert unstudied["criteria"]["flood"]["score"] is None  # la fila original no cambia


def test_gana_la_que_recupera_mas_y_a_igualdad_la_mas_sencilla():
    assert grid.choose(_options(B=(16, True), C=(18, True), D=(20, False))) == "C"
    assert grid.choose(_options(C=(18, True), D=(18, True))) == "C"
    assert grid.choose(_options(A=(27, False))) is None


# ── Sitios reservados ──────────────────────────────────────────────────────


def _source(*official) -> cal.Sources:
    square = [(-5.0, 37.0), (-4.99, 37.0), (-4.99, 37.01), (-5.0, 37.01), (-5.0, 37.0)]
    plant = {"lat": 37.005, "lon": -4.995, "rings": [square], "bbox": shapes.bbox([square])}
    sites = [
        {"lat": lat, "lon": -4.995, "name": name, "mw": mw, "tech": "Fotovoltaica"}
        for lat, name, mw in official
    ]
    return cal.Sources(provinces={}, plants=[plant], official=sites)


def test_reservados_lejos_de_lo_conocido_y_sin_repetir():
    src = _source(
        (37.005, "dentro de una planta conocida", 5.0),
        (37.010 + 0.5 * KM_LAT, "a 500 m de ella", 5.0),
        (37.10, "pequeña de un grupo", 2.0),
        (37.10 + 0.4 * KM_LAT, "la mayor del grupo", 9.0),
        (37.20, "CUBIERTA NAVE LOGÍSTICA", 1.5),
        (37.30, "por debajo de 1 MW", 0.4),
    )
    got = {s["name"]: s["roof"] for s in grid.reserved_sites(src)}
    assert got == {"la mayor del grupo": False, "CUBIERTA NAVE LOGÍSTICA": True}


def test_contexto_sin_overpass(cfg):
    town = {"lat": LAT, "lon": -4.5, "tags": {"place": "town", "name": "Villa Inventada"}}
    ctx = grid.town_context(LAT + 4 * KM_LAT, -4.5, {"elements": [town]}, cfg)
    assert ctx["ok"] and ctx["urban_name"] == "Villa Inventada" and ctx["river_km"] is None
    assert ctx["urban_km"] == pytest.approx(4.0, abs=0.01)
    assert grid.town_context(LAT + 40 * KM_LAT, -4.5, {"elements": [town]}, cfg)["urban_km"] is None


@pytest.mark.parametrize(
    ("con_linea", "sin_linea", "resultado"),
    [(4, 2, "confirmada"), (1, 5, "no confirmada"), (3, 1, "no concluye")],
)
def test_confirmacion(cfg, con_linea, sin_linea, resultado):
    n = con_linea + sin_linea
    sites = [row(cfg, i, 1, line=i < con_linea, mw=20.0) for i in range(n)]
    sites += [row(cfg, 50 + i, 1, far=False, mw=20.0) for i in range(10)]
    got = grid.confirm(sites, "C", 0.1, LINES, cfg)
    assert (got["sites"], got["discarded_now"]) == (n + 10, n)
    assert (got["freed"]["C"], got["result"]) == (con_linea, resultado)


SOURCES = ("cadastral_class", "get_protected", "get_slope", "get_pv_yield", "get_flood")


def _answers(monkeypatch, **answers):
    """Los servicios responden ``ok`` salvo lo que se diga; devuelve las consultas hechas."""
    asked = []

    def service(name):
        def fn(lat, lon, cfg, **kw):
            asked.append((name, kw))
            return answers.get(name, {"ok": True})

        return fn

    for name in SOURCES:
        monkeypatch.setattr(cal, name, service(name))
    for name in ("fetch_official_substations", "fetch_official_lines"):
        monkeypatch.setattr(cal, name, lambda cfg: [])
    return asked


def test_al_primer_fallo_se_para_y_no_se_abre_nada(cfg, monkeypatch):
    sites = [{"lat": LAT + 0.1 * i, "lon": -4.5} for i in range(30)]
    asked = _answers(monkeypatch, get_protected={"ok": False, "error": "403 Forbidden"})
    with pytest.raises(SystemExit, match="siguen sin abrir.*403 Forbidden"):
        grid.download(sites, cfg)
    natura = [kw for name, kw in asked if name == "get_protected"]
    assert natura == [{"fallback": False}]  # una sola consulta, y sin recurrir a Overpass


def test_descarga_completa_pregunta_a_todos(cfg, monkeypatch):
    asked = _answers(monkeypatch)
    grid.download([{"lat": LAT, "lon": -4.5}, {"lat": LAT + 1, "lon": -4.5}], cfg)
    assert sorted({name for name, _ in asked}) == sorted(SOURCES) and len(asked) == 10


def test_sin_pvgis_no_se_le_pregunta(cfg, monkeypatch):
    asked = _answers(monkeypatch, get_pv_yield={"ok": False, "error": "parado"})
    grid.download([{"lat": LAT, "lon": -4.5}], grid.without_pvgis(cfg))
    assert "get_pv_yield" not in {name for name, _ in asked}
    assert cfg["apis"]["pvgis_base"]  # la configuración de la herramienta no cambia


def test_irradiacion_estimada_con_los_cinco_vecinos_mas_cercanos(cfg):
    def known(km, value):
        crit = {"irradiation": {"value": value, "missing": False}}
        return {"lat": LAT + km * KM_LAT, "lon": -4.5, "criteria": crit}

    points = [known(km, v) for km, v in ((-10, 1600), (10, 1700), (-20, 1500), (20, 1800))]
    points += [known(40, 1650), known(60, 900)]  # el sexto no cuenta
    site = row(cfg, 0, 1, far=False, lat=LAT)
    site["criteria"]["irradiation"].update(score=60.0, missing=True)
    site["missing"] = ["irradiation"]
    got = grid.with_estimated_irradiation(site, points, cfg)
    assert got["criteria"]["irradiation"]["value"] == 1650
    assert got["criteria"]["irradiation"]["score"] == pytest.approx(81.0)
    assert got["missing"] == [] and got["score"] > site["score"]
    # Con el dato de PVGIS no se toca nada.
    real = row(cfg, 1, 1, far=False)
    assert grid.with_estimated_irradiation(real, points, cfg) == real


def _known(i, status, source="EEA Red Natura 2000 (oficial)"):
    """Punto de la calibración con lo que respondió la EEA; el espacio inventado va por LAT."""
    lat = {"dentro": LAT, "cercano": LAT + 1.5 * KM_LAT, "limpio": LAT + 9 * KM_LAT}[status]
    natura = {"source": source, "status": status}
    return {"id": f"p{i}", "lat": lat, "lon": -4.5, "criteria": {"protected_area": natura}}


@pytest.mark.parametrize(("errors", "agrees"), [(2, True), (3, False)])
def test_la_capa_de_la_junta_solo_vale_si_coincide_con_la_eea(cfg, errors, agrees):
    d = KM_LAT
    ring = [(-4.6, LAT - d), (-4.4, LAT - d), (-4.4, LAT + d), (-4.6, LAT + d), (-4.6, LAT - d)]
    area = {"code": "ES0", "name": "", "type": "", "rings": [ring], "box": shapes.bbox([ring])}
    rows = [_known(i, ("dentro", "cercano", "limpio")[i % 3]) for i in range(100)]
    for r in rows[:errors]:
        r["lat"] = LAT + 9 * KM_LAT if r["lat"] < LAT + 5 * KM_LAT else LAT
    rows.append(_known(100, "dentro", source="OpenStreetMap (respaldo)"))  # no es de la EEA
    got = grid.compare_natura(rows, [area], cfg)
    assert (got["points"], got["same"], got["agrees"]) == (100, 100 - errors, agrees)
    assert len(got["different"]) == errors


def test_sin_respuestas_de_la_eea_no_hay_con_que_comparar(cfg):
    rows = [_known(0, "limpio", source="Junta de Andalucía, Red Natura 2000 (oficial)")]
    with pytest.raises(SystemExit, match="no hay con qué comparar"):
        grid.compare_natura(rows, [], cfg)


def test_los_reservados_usan_la_capa_solo_si_paso_la_comparacion(cfg, tmp_path):
    with pytest.raises(SystemExit, match="no se abren"):
        grid.with_junta(cfg, tmp_path)  # sin comparar
    check = tmp_path / "natura_check.json"
    check.write_text(json.dumps({"agrees": False}), encoding="utf-8")
    with pytest.raises(SystemExit, match="no se abren"):
        grid.with_junta(cfg, tmp_path)
    check.write_text(json.dumps({"agrees": True}), encoding="utf-8")
    assert grid.with_junta(cfg, tmp_path)["providers"]["protected"] == "junta"
    assert (
        cfg["providers"]["protected"] == "official"
    )  # la configuración de la herramienta no cambia


def test_los_reservados_no_se_abren_sin_opcion_elegida_ni_dos_veces(cfg, tmp_path):
    (tmp_path / "raw").mkdir()
    (tmp_path / "raw" / "aae_lines.json").write_text("[]", encoding="utf-8")
    args = ["reserved", "--out-dir", str(tmp_path)]
    (tmp_path / "grid_options.json").write_text(json.dumps({"chosen": None}), encoding="utf-8")
    with pytest.raises(SystemExit, match="no se abren"):
        grid.main(args)
    (tmp_path / "grid_reserved.json").write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit, match="ya se usaron"):
        grid.main(args)
