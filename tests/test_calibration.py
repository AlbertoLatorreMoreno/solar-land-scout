"""Calibración: geometría, estadística, muestreo y análisis (sin red)."""

from __future__ import annotations

import math
import random

import pytest

from solar_agent import calibration as cal
from solar_agent import scoring, stats
from solar_agent.geo import landcover, shapes
from solar_agent.geo.grid import parse_lines, with_near_line
from solar_agent.models import Parcel

# ── Geometría ──────────────────────────────────────────────────────────────

SQUARE = [(-5.0, 37.0), (-4.99, 37.0), (-4.99, 37.01), (-5.0, 37.01), (-5.0, 37.0)]


def test_area_de_un_cuadrado_conocido():
    side_x = 0.01 * shapes.M_PER_DEG * math.cos(math.radians(37.005))
    side_y = 0.01 * shapes.M_PER_DEG
    assert shapes.polygon_area_ha([SQUARE]) == pytest.approx(side_x * side_y / 1e4, rel=1e-3)


def test_area_resta_los_huecos():
    hole = [(-4.998, 37.002), (-4.992, 37.002), (-4.992, 37.008), (-4.998, 37.008)]
    full = shapes.polygon_area_ha([SQUARE])
    assert shapes.polygon_area_ha([SQUARE], [hole]) == pytest.approx(full * (1 - 0.36), rel=1e-3)


def test_une_tramos_de_un_multipoligono_aunque_vengan_invertidos():
    a = [(-5.0, 37.0), (-4.99, 37.0), (-4.99, 37.01)]
    b = [(-5.0, 37.0), (-5.0, 37.01), (-4.99, 37.01)]  # mismo sentido que «a»: invertido
    rings = shapes.assemble_rings([a, b])
    assert len(rings) == 1 and rings[0][0] == rings[0][-1]
    assert shapes.polygon_area_ha(rings) == pytest.approx(shapes.polygon_area_ha([SQUARE]))


def test_tramo_que_no_cierra_se_descarta():
    assert shapes.assemble_rings([[(-5.0, 37.0), (-4.99, 37.0), (-4.99, 37.01)]]) == []


def test_punto_en_poligono_con_hueco():
    hole = [(-4.998, 37.002), (-4.992, 37.002), (-4.992, 37.008), (-4.998, 37.008)]
    rings = [SQUARE, hole]
    assert shapes.point_in_rings(-4.999, 37.001, rings)
    assert not shapes.point_in_rings(-4.995, 37.005, rings)  # dentro del hueco
    assert not shapes.point_in_rings(-4.98, 37.005, rings)


def test_punto_interior_de_un_poligono_en_l():
    # En una «L» el centroide cae fuera: debe devolver un punto dentro.
    ell = [
        (0.0, 0.0),
        (0.01, 0.0),
        (0.01, 0.001),
        (0.001, 0.001),
        (0.001, 0.01),
        (0.0, 0.01),
        (0.0, 0.0),
    ]
    c = shapes.ring_centroid(ell)
    assert not shapes.point_in_rings(*c, [ell])
    p = shapes.interior_point([ell])
    assert shapes.point_in_rings(*p, [ell])


def test_distancia_a_poligono():
    assert shapes.distance_to_polygon_m(-4.995, 37.005, [SQUARE]) == 0.0
    lon = -4.99 + 1000 / (shapes.M_PER_DEG * math.cos(math.radians(37.005)))
    assert shapes.distance_to_polygon_m(lon, 37.005, [SQUARE]) == pytest.approx(1000, rel=1e-3)


def test_punto_aleatorio_reproducible_y_dentro():
    a = shapes.random_point_in([SQUARE], random.Random("x"))
    b = shapes.random_point_in([SQUARE], random.Random("x"))
    assert a == b and shapes.point_in_rings(*a, [SQUARE])


# ── Estadística ────────────────────────────────────────────────────────────


def test_auc_casos_limite_y_empates():
    assert stats.auc([3, 4], [1, 2]) == 1.0
    assert stats.auc([1, 2], [3, 4]) == 0.0
    assert stats.auc([1, 1], [1, 1]) == 0.5
    # 3 gana 3 pares; 2 empata dos (½ + ½) y gana uno; 1 gana uno → 6 de 9.
    assert stats.auc([1, 2, 3], [2, 2, 0]) == pytest.approx(6 / 9)
    assert math.isnan(stats.auc([], [1]))


def test_bootstrap_por_conglomerados_reproducible():
    rng = random.Random(1)
    items = [(rng.random() + y * 0.5, y) for y in (0, 1) * 50]
    cells = [i // 10 for i in range(len(items))]  # celdas con ambas clases

    def stat(sample):
        return stats.auc_labels([s for s, _ in sample], [y for _, y in sample])

    lo, hi = stats.cluster_bootstrap(items, cells, stat, n_boot=200, seed=3)
    assert (lo, hi) == stats.cluster_bootstrap(items, cells, stat, n_boot=200, seed=3)
    assert lo <= stat(items) <= hi


def test_replicas_de_auc_identicas_a_las_del_bootstrap():
    rng = random.Random(7)
    rows = [(rng.randrange(12) / 2, rng.random() < 0.4, rng.randrange(15)) for _ in range(300)]
    scores, labels, cells = zip(*rows, strict=True)
    slow = stats.cluster_bootstrap(
        list(zip(scores, labels, strict=True)),
        cells,
        lambda sample: stats.auc_labels([s for s, _ in sample], [y for _, y in sample]),
        n_boot=200,
        seed=3,
    )
    assert stats.interval(stats.auc_replicas(scores, labels, cells, 200, 3)) == slow


def test_logistica_no_negativa_recupera_el_criterio_util():
    rng = random.Random(7)
    X, y = [], []
    for _ in range(400):
        label = rng.random() < 0.5
        good = min(1.0, max(0.0, rng.gauss(0.7 if label else 0.4, 0.15)))
        noise = rng.random()
        bad = min(1.0, max(0.0, rng.gauss(0.3 if label else 0.6, 0.15)))  # va al revés
        X.append([good, noise, bad])
        y.append(int(label))
    b0, beta = stats.fit_nonneg_logistic(X, y)
    assert beta[2] == 0.0  # no puede restar: queda en 0
    assert beta[0] > 1.0 > beta[1]
    assert stats.log_loss(X, y, b0, beta) < stats.log_loss(X, y, math.log(1), [0, 0, 0])


# ── CORINE ─────────────────────────────────────────────────────────────────


class _Resp:
    def __init__(self, payload=None, content=b""):
        self._payload = payload
        self.content = content

    def json(self):
        return self._payload


def test_corine_clases_y_cache(cfg, monkeypatch):
    calls = []

    def fake_get(url, params, cfg):
        calls.append(params)
        return _Resp({"features": [{"attributes": {"Code_18": "211"}}]})

    monkeypatch.setattr(landcover, "http_get", fake_get)
    r = landcover.get_land_cover(37.0, -5.0, cfg)
    assert r == {"ok": True, "code": "211", "source": landcover.SOURCE}
    assert landcover.get_land_cover(37.0, -5.0, cfg) == r and len(calls) == 1  # caché
    assert landcover.is_rustic("211") and landcover.is_rustic("323")
    assert not landcover.is_rustic("111") and not landcover.is_rustic("512")
    assert landcover.is_urban("112") and not landcover.is_urban("211")


def test_corine_error_no_se_cachea(cfg, monkeypatch):
    def boom(url, params, cfg):
        raise TimeoutError("sin respuesta")

    monkeypatch.setattr(landcover, "http_get", boom)
    assert landcover.get_land_cover(37.1, -5.1, cfg)["ok"] is False
    monkeypatch.setattr(landcover, "http_get", lambda u, p, c: _Resp({"features": []}))
    assert landcover.get_land_cover(37.1, -5.1, cfg) == {
        "ok": True,
        "code": None,
        "source": landcover.SOURCE,
    }


# ── Catastro y fuentes ─────────────────────────────────────────────────────

_NS = 'xmlns="http://www.catastro.meh.es/"'


def _rccoor(pc1, pc2):
    return (
        f"<consulta_coordenadas {_NS}><coordenadas><coord><pc><pc1>{pc1}</pc1>"
        f"<pc2>{pc2}</pc2></pc></coord></coordenadas></consulta_coordenadas>"
    )


def test_clase_catastral_desde_rccoor():
    assert cal.parse_rccoor(_rccoor("29015A0", "8900055"))["cls"] == "RU"
    assert cal.parse_rccoor(_rccoor("3251405", "UF7635S"))["cls"] == "UR"
    road = cal.parse_rccoor(_rccoor("29015A0", "8909001"))
    assert road["cls"] == "RU" and road["public_domain"]
    none = cal.parse_rccoor(
        f"<consulta_coordenadas {_NS}><lerr><err><cod>16</cod><des>NO HAY</des></err></lerr>"
        "</consulta_coordenadas>"
    )
    assert none == {"ok": True, "rc": None, "cls": None, "public_domain": False}
    other = cal.parse_rccoor(
        f"<consulta_coordenadas {_NS}><lerr><err><cod>5</cod><des>X</des></err></lerr>"
        "</consulta_coordenadas>"
    )
    assert other["ok"] is False


@pytest.mark.parametrize(
    ("text", "mw"), [("49,6 MW", 49.6), ("1.234,5 MW", 1234.5), ("0,2 MW", 0.2), ("", None)]
)
def test_potencia_oficial(text, mw):
    assert cal.parse_mw(text) == mw


def _geom(ring):
    return [{"lon": x, "lat": y} for x, y in ring]


def test_plantas_osm_vias_y_multipoligonos():
    raw = {
        "elements": [
            {
                "type": "way",
                "id": 1,
                "tags": {"plant:method": "photovoltaic"},
                "geometry": _geom(SQUARE),
            },
            {
                "type": "relation",
                "id": 2,
                "tags": {"plant:method": "thermal"},
                "members": [
                    {"type": "way", "role": "outer", "geometry": _geom(SQUARE[:3])},
                    {"type": "way", "role": "outer", "geometry": _geom(SQUARE[2:])},
                ],
            },
        ]
    }
    plants = cal.parse_plants(raw)
    assert [p["osm_id"] for p in plants] == ["way/1", "relation/2"]
    assert plants[0]["area_ha"] == pytest.approx(plants[1]["area_ha"])
    assert shapes.point_in_rings(plants[0]["lon"], plants[0]["lat"], plants[0]["rings"])
    assert cal.is_ground_pv(plants[0]) and not cal.is_ground_pv(plants[1])


def _sources(plants=None):
    prov_a = [(-6.0, 36.0), (-5.0, 36.0), (-5.0, 37.0), (-6.0, 37.0), (-6.0, 36.0)]
    prov_b = [(-5.0, 36.0), (-4.0, 36.0), (-4.0, 37.0), (-5.0, 37.0), (-5.0, 36.0)]
    return cal.Sources(
        provinces={"ES-SE": [prov_a], "ES-MA": [prov_b]},
        plants=plants or [],
        official=[{"lon": -4.5, "lat": 36.5, "name": "FV", "mw": 5.0, "tech": "Fotovoltaica"}],
        places=[{"lon": -4.6, "lat": 36.6, "name": "Pueblo", "place": "village"}],
    )


def test_provincia_y_margen_de_exclusion():
    plant = cal.parse_plants({"elements": [{"type": "way", "id": 9, "geometry": _geom(SQUARE)}]})
    src = _sources(plant)
    assert src.province_of(-5.5, 36.5) == "ES-SE"
    assert src.province_of(-4.5, 36.2) == "ES-MA"
    assert src.province_of(-9.0, 36.5) is None
    assert src.near_plant(-4.995, 37.005)  # dentro del polígono
    assert not src.near_plant(-5.2, 36.5)
    assert src.near_plant(-4.5, 36.505)  # a ~0,5 km de la instalación oficial ≥ 1 MW
    assert src.places_by_province["ES-MA"][0]["name"] == "Pueblo"


def test_muestreo_reproducible_por_estrato(cfg, monkeypatch):
    seen = []

    def accept(group, lat, lon, cfg):
        seen.append((lat, lon))
        return (lat > 36.5), {"catastro": "RU", "clc": "211"}

    monkeypatch.setattr(cal, "_accept", accept)
    src = _sources()
    a, rej = cal.sample_group("rustic", "ES-SE", 5, src, cfg, seed=1)
    tried = len(seen)
    b, _ = cal.sample_group("rustic", "ES-SE", 5, src, cfg, seed=1)
    c, _ = cal.sample_group("rustic", "ES-SE", 5, src, cfg, seed=2)
    assert a == b and a != c
    assert len(a) == 5 and all(p["lat"] > 36.5 and p["label"] == 0 for p in a)
    assert rej["not_rustic"] == tried - 5
    assert {p["id"] for p in a} == {f"rustic:ES-SE:{i:03d}" for i in range(5)}


def test_regla_de_decision_prerregistrada():
    assert cal.adopt_new_weights(0.03, 0.005, 7)
    assert not cal.adopt_new_weights(0.019, 0.005, 8)  # mejora pequeña
    assert not cal.adopt_new_weights(0.05, -0.01, 8)  # intervalo toca 0
    assert not cal.adopt_new_weights(0.05, 0.01, 5)  # pocas provincias


def test_reparto_por_tramos():
    table = cal.bin_table([0.5, 1.5, 3.0], [4.0, 8.0, 20.0], [1, 2, 5, 10])
    assert [b["bin"] for b in table] == ["≤ 1", "1–2", "2–5", "5–10", "> 10"]
    assert sum(b["plants"] for b in table) == pytest.approx(1.0, abs=0.01)
    assert table[0]["lift"] is None and table[2]["lift"] == 1.0


# ── Coherencia con el motor y análisis de extremo a extremo ────────────────

# Red de subestaciones cada 0,1° (~10 km): la de (37.0, -5.0) toca la planta
# de prueba (SQUARE) y es la única sospechosa de fuga.
SUBS = [
    {
        "lat": round(36.7 + 0.1 * i, 1),
        "lon": round(-5.5 + 0.1 * j, 1),
        "name": f"SE {i}-{j}",
        "voltage": "66 kV",
        "owner": "E-Distribución",
    }
    for i in range(10)
    for j in range(26)
]
# Al sur, donde no hay subestaciones, una línea de norte a sur por lon -4,5.
LINES = parse_lines(
    [{"geometry": {"type": "LineString", "coordinates": [[-4.5, 36], [-4.5, 36.6]]}}]
)


def _grid_double(lat, lon, cfg):
    return with_near_line(cal.grid_result(lat, lon, SUBS), lat, lon, LINES, cfg)


@pytest.fixture
def geo_by_point(fake_geo, monkeypatch):
    """Dobles de las APIs que responden según el punto y una red de SUBS."""
    overrides: dict = {}

    def per_point(name, default):
        def fn(lat, lon, cfg):
            return {**default, **overrides.get((round(lat, 6), round(lon, 6)), {}).get(name, {})}

        return fn

    monkeypatch.setattr(scoring, "get_slope", per_point("slope", fake_geo.slope))
    monkeypatch.setattr(scoring, "get_protected", per_point("protected", fake_geo.protected))
    monkeypatch.setattr(scoring, "get_context", per_point("context", fake_geo.context))
    monkeypatch.setattr(scoring, "get_pv_yield", per_point("pv", fake_geo.pv))
    monkeypatch.setattr(scoring, "get_flood", per_point("flood", fake_geo.flood))
    monkeypatch.setattr(scoring, "get_grid", _grid_double)
    return overrides


def test_recombinar_reproduce_al_motor(cfg, geo_by_point):
    weights, verdicts = cal.current_weights(cfg), []
    points = [(37.0 + 0.01 * i, -5.0 + 0.03 * i, s) for i, s in enumerate((1.0, 12.0, 22.0, 40.0))]
    points += [(36.4, -4.49, 1.0), (36.4, -4.0, 1.0)]  # lejos de la red, con y sin línea cerca
    for i, (lat, lon, slope) in enumerate(points):
        geo_by_point[(lat, lon)] = {"slope": {"slope_pct": slope}}
        row = cal.score_point({"id": f"p{i}", "lat": lat, "lon": lon}, cfg)
        s = cal.row_scenario(row)
        assert s.total(weights) == row["score"]
        assert s.verdict(weights, cfg) == row["verdict"]
        g, _ = cal._grid(lat, lon, SUBS, LINES, cfg)
        stored = row["criteria"]["grid_distance"]
        assert (g.score, g.hard_fail) == (stored["score"], stored["hard_fail"])
        verdicts.append(row["verdict"])
    assert verdicts[-2:] == ["REVISAR", "DESCARTAR"]


def test_grid_criterion_es_el_de_score_grid(cfg, fake_geo):
    p = Parcel(id="x", title="x", lat=37.0, lon=-5.0)
    assert scoring.score_grid(p, cfg) == scoring.grid_criterion(fake_geo.grid, cfg)


def test_subestaciones_sospechosas_de_fuga():
    near = {"lat": 37.005, "lon": -4.985, "name": "SE junto a la planta"}  # ~0,44 km al este
    far = {"lat": 37.005, "lon": -4.9, "name": "SE lejana"}
    plant = cal.parse_plants({"elements": [{"type": "way", "id": 1, "geometry": _geom(SQUARE)}]})
    assert cal.leak_suspects([near, far], plant) == [near]
    assert cal.plant_edge_km(plant[0], [near, far]) == pytest.approx(0.44, abs=0.02)


def test_las_lineas_de_una_subestacion_sospechosa_tambien_sobran():
    suspect = {"lat": 37.0, "lon": -5.0}
    to_it, passing_by, far = parse_lines(
        [
            {"geometry": {"type": "LineString", "coordinates": c}}
            for c in (
                [[-5.2, 37.0], [-5.1, 37.0], [-5.001, 37.0]],
                [[-5.0, 36.8], [-5.0, 37.0], [-5.0, 37.2]],
                [[-4.0, 37.0], [-3.9, 37.0]],
            )
        ]
    )
    assert cal.lines_to([suspect], [to_it, passing_by, far]) == [to_it]


def test_analisis_de_extremo_a_extremo(cfg, geo_by_point):
    rng = random.Random(5)
    points = []
    for n, iso in enumerate(sorted(cal.PROVINCES)):
        for k in range(6):
            label = int(k < 3)
            lat = 37.0 + rng.uniform(-0.3, 0.6)
            lon = -5.0 + rng.uniform(-0.5, 2.0)
            if k == 2:  # lejos de la red, unas veces con línea cerca y otras sin ella
                lat, lon = 36.4 + 0.01 * n, (-4.5, -3.9)[n % 2]
            lat, lon = round(lat, 6), round(lon, 6)
            slope = rng.uniform(0.5, 6) if label else rng.uniform(3, 35)
            geo_by_point[(lat, lon)] = {
                "slope": {"slope_pct": slope},
                "context": {"urban_km": rng.uniform(1, 12), "river_km": rng.uniform(0.1, 3)},
                "protected": {"inside": not label and k == 5, "nearby": not label and k == 5},
                # De todo: inundable, estudiado y seco, y sin estudiar (que no puntúa).
                "flood": {"years": 100, "depth_m": 0.7} if k in (0, 3) else {"studied": k != 1},
            }
            group = "plant" if label else "rustic"
            points.append(cal._point(group, iso, k, lon, lat, clc="211"))
    rows = [cal.score_point(p, cfg) for p in points]
    plant = cal.parse_plants(
        {"elements": [{"type": "way", "id": 1, "geometry": _geom(SQUARE)}]}
    )  # junto a «SE A»: sospechosa de fuga
    rep = cal.analyze(rows, cfg, plant, SUBS, LINES, n_boot=20)
    assert {r["verdict"] for r in rows if r["criteria"]["grid_distance"]["score"] == 0} == {
        "REVISAR",
        "DESCARTAR",
    }
    assert rep["consistency"] == {
        "score_mismatches": 0,
        "verdict_mismatches": 0,
        "grid_mismatches": 0,
    }
    assert rep["counts"]["plant"] == 24 and rep["counts"]["rustic"] == 24
    assert rep["categorical"]["flood"]["plant"] == {
        "inundable 100": 8,
        "sin estudiar": 8,
        "seco": 8,
    }
    assert rep["auc_by_criterion"]["flood"]["score_all"]["n_pos"] == 16  # solo donde puntúa
    assert rep["leakage"]["suspects"] == 1
    assert 0.5 < rep["auc"]["rustic"]["engine"]["auc"] <= 1.0
    lo = rep["lopo"]
    assert set(lo["per_province"]) == set(cal.PROVINCES)
    assert sum(lo["fitted_weights_all"].values()) == pytest.approx(
        1 - cfg["weights"]["surface"] - cfg["weights"]["flood"], abs=0.01
    )
    assert isinstance(lo["adopt"], bool)
    md = cal.render_markdown(rep, {"built": "hoy", "seed": 1, "osm_timestamps": {}})
    assert "## AUC (95 % spatial bootstrap CI)" in md and "leave-one-province-out" in md
    assert "| flood (only 16 plants and 24 rustic points have it) |" in md
    assert "| slope | " in md  # el que puntúa en todas partes no lleva la nota


# ── Precarga por lotes de Overpass ─────────────────────────────────────────


def test_consulta_por_lotes_contiene_la_del_motor_para_cada_punto(cfg):
    from solar_agent.geo import context

    pts = [(37.1, -5.2), (36.9, -4.4)]
    q = cal.batch_context_query(pts, cfg)
    assert q.startswith("[out:json][timeout:120];")
    assert q.count('make sep idx="') == 2
    for lat, lon in pts:
        single = context.build_context_query(lat, lon, context.urban_radius_m(cfg)).strip()
        body = "\n".join(single.splitlines()[1:])  # sin la cabecera [out:json]
        assert body in q


def test_reparto_de_la_salida_por_separadores():
    els = [{"id": 1}, {"type": "sep"}, {"type": "sep"}, {"id": 2}, {"id": 3}, {"type": "sep"}]
    assert cal.split_batch(els, 3) == [[{"id": 1}], [], [{"id": 2}, {"id": 3}]]
    assert cal.split_batch(els, 4) is None  # salida cortada: se repite el lote


def test_precarga_guarda_lo_mismo_que_get_context(cfg, monkeypatch):
    from solar_agent import geo
    from solar_agent.geo import context

    river = {"type": "way", "id": 7, "geometry": [{"lat": 37.1005, "lon": -5.2}]}
    town = {"type": "node", "id": 8, "lat": 37.12, "lon": -5.2, "tags": {"place": "village"}}
    river["tags"] = {"waterway": "stream"}

    def fake_overpass(query, cfg, retries=None):
        n = query.count("make sep")
        out = []
        for i in range(n):
            out += [river, town, {"type": "sep", "tags": {"idx": str(i)}}]
        return {"elements": out}

    monkeypatch.setattr(cal, "overpass_query", fake_overpass)
    monkeypatch.setattr(cal.time, "sleep", lambda s: None)
    points = [{"lat": 37.1, "lon": -5.2}, {"lat": 37.2, "lon": -5.3}, {"lat": 37.3, "lon": -5.4}]
    res = cal.prefetch_contexts(points, cfg, batch=2, mirrors=["https://m/api"])
    assert res == {"needed": 3, "points": 3, "failed_batches": 0, "dropped_points": 0}
    for p in points:
        expected = context.parse_context(p["lat"], p["lon"], [river, town])
        # get_context no sale a la red: lee lo precargado.
        monkeypatch.setattr(geo.context, "overpass_query", lambda *a, **k: 1 / 0)
        assert context.get_context(p["lat"], p["lon"], cfg) == expected
    assert cal.prefetch_contexts(points, cfg)["needed"] == 0  # ya en caché


def test_precarga_reintenta_y_abandona_lotes_rotos(cfg, monkeypatch):
    calls = []

    def broken(query, cfg, retries=None):
        calls.append(query)
        raise TimeoutError("504")

    monkeypatch.setattr(cal, "overpass_query", broken)
    monkeypatch.setattr(cal.time, "sleep", lambda s: None)
    res = cal.prefetch_contexts(
        [{"lat": 37.5, "lon": -5.5}], cfg, batch=5, mirrors=["https://m/api"], max_failures=3
    )
    assert len(calls) == 3
    assert res == {"needed": 1, "points": 0, "failed_batches": 3, "dropped_points": 1}


def test_corine_sin_la_lista_de_poligonos_no_es_fuera_de_cobertura(cfg, monkeypatch):
    replies = [{"status": "error"}, {"features": [{"attributes": {"Code_18": "211"}}]}]

    class Reply:
        def json(self):
            return replies.pop(0)

    monkeypatch.setattr(landcover, "http_get", lambda *a: Reply())
    assert not landcover.get_land_cover(37.0, -5.0, cfg)["ok"]
    assert landcover.get_land_cover(37.0, -5.0, cfg)["code"] == "211"  # no quedó guardado
