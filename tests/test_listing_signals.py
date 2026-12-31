"""Lo que trae la ficha de un portal además del texto: punto, planos y vecinas (sin red)."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from test_verifier import FakeClaude, claude_json

from solar_agent import evidence as ev
from solar_agent import listing_signals as ls
from solar_agent.agents import Listing, clues
from solar_agent.agents.tools import Toolbox
from solar_agent.geo import catastro_atom as atom
from solar_agent.geo import plan_shape as ps
from solar_agent.models import Parcel
from solar_agent.sources.manual import load_csv
from solar_agent.verification import _by_evidence

Image = pytest.importorskip("PIL.Image")
ImageDraw = pytest.importorskip("PIL.ImageDraw")

X, Y = atom.to_utm(37.0, -5.0, 30)
GOLD = "41016A00400056"
# Una finca en L, que no se parece a ningún rectángulo.
ELE = [(0, 0), (120, 0), (120, 40), (45, 40), (45, 110), (0, 110)]


def _cad(ref: str, pts) -> atom.CadParcel:
    ring = [(X + x, Y + y) for x, y in pts]
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    area = abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(pts, pts[1:] + pts[:1], strict=True)))
    mid = (sum(xs) / len(xs), sum(ys) / len(ys))
    return atom.CadParcel(ref, area / 2, [ring], *mid, (min(xs), min(ys), max(xs), max(ys)))


def _box(x, y, w, h):
    return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]


@pytest.fixture
def muni():
    """La L (nº 56) entre las 10, 11, 12 y 13, y 60 rectángulos lejos."""
    parcels = [
        _cad(GOLD, ELE),
        _cad("41016A00400010", _box(-60, 0, 59, 110)),
        _cad("41016A00400011", _box(0, -70, 120, 69)),
        _cad("41016A00400012", _box(128, 0, 60, 40)),  # al otro lado de un camino de 8 m
        _cad("41016A00400013", _box(46, 41, 74, 69)),
        _cad("41016A00409001", _box(121, 0, 6, 110)),
    ]
    for i in range(60):
        x, y = 900 + 130 * (i % 10), 900 + 90 * (i // 10)
        parcels.append(_cad(f"41016A005{100 + i:05d}", _box(x, y, 90 + i, 50)))
    return atom.Municipality("41016", 30, {p.ref: p for p in parcels})


def _plan(pts=ELE, fill=(28, 86, 155), outline=None, size=(600, 500)) -> bytes:
    """Captura con la finca marcada, un rótulo encima y las líneas de otras parcelas."""
    im = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(im)
    for k in range(0, size[0], 90):
        d.line([(k, 0), (k + 60, size[1])], fill=(120, 120, 120))
    d.polygon([(200 + 2 * x, 350 - 2 * y) for x, y in pts], fill=fill, outline=outline, width=4)
    d.text((230, 300), "idealista", fill=(190, 190, 190))
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def mundo(monkeypatch, muni):
    monkeypatch.setattr(ev, "resolve_municipality", lambda cfg, p, m: ("41016" if m else None, m))
    monkeypatch.setattr(ev, "municipality_parcels", lambda cfg, code: muni)
    monkeypatch.setattr(ev, "nga_search", lambda cfg, name, m: [])
    monkeypatch.setattr(ev, "nominatim_candidates", lambda cfg, q, limit=5: [])
    monkeypatch.setattr(ev, "cadastral_ref_details", lambda ref, cfg: None)
    return muni


def _at(x, y):
    return atom.from_utm(X + x, Y + y, 30)


# ── Forma ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "style",
    [
        {},  # rellena de azul
        {"fill": (255, 128, 128)},
        {"fill": (205, 255, 205)},  # el verde pálido de las fichas del Catastro
        {"fill": None, "outline": (20, 40, 230)},  # solo el borde
    ],
)
def test_la_forma_del_plano_senala_la_parcela(muni, style):
    scores = ps.shape_scores(muni, ps.highlighted_shapes(_plan(**style)))
    best = sorted(scores, key=scores.get, reverse=True)
    assert best[0] == GOLD and scores[GOLD] >= 0.85 and scores[best[1]] < 0.8


@pytest.mark.parametrize(
    "plan",
    [
        _plan(fill=None),  # sin nada marcado
        _plan(fill=(90, 90, 90)),  # gris: un croquis o una distribución de vivienda
        _plan(_box(0, 0, 120, 60)),  # un rectángulo no distingue ninguna finca
        _plan(_box(-200, -200, 600, 500)),  # el color llena la imagen
    ],
)
def test_planos_que_no_dicen_nada(plan):
    assert ps.highlighted_shapes(plan) == []


def test_contorno_trazado_en_negro(muni):
    """Lo que guardan los portales al dibujar la finca: una línea sobre cuadrícula gris."""
    im = Image.new("RGB", (900, 700), "white")
    d = ImageDraw.Draw(im)
    for k in range(0, 900, 12):
        d.line([(k, 0), (k, 700)], fill=(200, 200, 200))
        d.line([(0, k), (900, k)], fill=(200, 200, 200))
    line = [(300 + 2 * x, 450 - 2 * y) for x, y in ELE]
    d.line([*line, line[0]], fill=(10, 10, 20), width=3)
    out = io.BytesIO()
    im.save(out, "PNG")
    scores = ps.shape_scores(muni, ps.highlighted_shapes(out.getvalue()))
    assert max(scores, key=scores.get) == GOLD and scores[GOLD] >= 0.9
    d.rectangle([20, 20, 120, 90], outline=(0, 0, 0), width=3)  # algo más dibujado: no es eso
    out = io.BytesIO()
    im.save(out, "PNG")
    assert ps.highlighted_shapes(out.getvalue()) == []


def test_un_plano_ilegible_se_omite(cfg, tmp_path):
    (tmp_path / "roto.png").write_bytes(b"no es una imagen")
    (tmp_path / "bueno.png").write_bytes(_plan())
    plans = [str(tmp_path / n) for n in ("roto.png", "falta.png", "bueno.png")]
    assert len(ps.plan_shapes(plans, cfg)) >= 1
    cfg["verifier"] = {**cfg.get("verifier", {}), "plan_shape": False}
    assert ps.plan_shapes(plans, cfg) == []


# ── Punto ────────────────────────────────────────────────────────────


def test_distancia_al_punto(muni):
    d = ls.point_distances(muni, *_at(20, 90))  # en el brazo de la L
    assert d[GOLD] == 0 and d["41016A00400013"] == pytest.approx(26, abs=1)
    assert "41016A00409001" not in d and "41016A00500159" not in d  # un camino; a más de 1 km
    assert ls.point_distances(muni, *_at(80, 80))[GOLD] > 0  # en el hueco de la L
    assert [ls.point_level(v) for v in (0, 30, 200, 900, None)] == list(ls.LEVELS["punto"])


def test_el_punto_oculto_solo_da_la_zona(muni):
    level = ls.signal_levels(muni, ls.Signals(_at(0, 0), ls.POINT_AREA))
    assert level(GOLD) == {"zona": "<=1000"} and level("41016A00500159")["zona"] == "<=5000"
    assert not ls.Signals(_at(0, 0), "")  # sin precisión declarada no se usa


def test_un_punto_en_otro_sitio_no_cuenta(muni):
    assert ls.signal_levels(muni, ls.Signals(_at(50_000, 0), ls.POINT_EXACT))(GOLD) == {}


# ── Vecinas ──────────────────────────────────────────────────────────


def test_las_vecinas_del_plano_senalan_la_parcela(muni):
    assert ls.numbers_around(muni, GOLD) == {10, 11, 12, 13}  # también al cruzar el camino
    scores = ls.neighbour_scores(muni, ls.PlanNumbers("", [56], [10, 11, 12, 99]))
    assert max(scores, key=scores.get) == GOLD and scores[GOLD] == pytest.approx(0.8)
    assert ls.neighbour_scores(muni, ls.PlanNumbers("", [], [10, 11])) == {}  # pocos números


def test_lectura_de_planos_limpia():
    answer = {
        "planos": [
            {"poligono": "004", "dentro": ["56"], "vecinas": ["010", "11", "56", "x", "12.5", "0"]},
            {"poligono": "?", "dentro": [], "vecinas": []},
            {"poligono": "4", "dentro": [], "vecinas": [str(n) for n in range(1, 90)]},
            "nada",
        ]
    }
    assert clues.read_plans(answer) == [ls.PlanNumbers("4", [56], [10, 11])]
    assert clues.read_plans({"planos": "nada"}) == []


# ── La ficha con las pruebas del anuncio ─────────────────────────────


def _locate(cfg, **kw):
    return ev.locate("Finca rústica en venta.", "Bollullos", "Sevilla", cfg, **kw)


@pytest.mark.parametrize("con_cat", [False, True])
def test_punto_y_forma_juntos_bastan(cfg, mundo, monkeypatch, tmp_path, con_cat):
    if con_cat:  # con la descarga CAT la preselección es otra
        card = {"names": ["LA VEGA"], "paraje": "LA VEGA", "crops": [], "buildings": []}
        cat = {ref: card for ref in mundo.parcels}
        monkeypatch.setattr(ev, "cat_municipality", lambda cfg, code: cat)
    (tmp_path / "p.png").write_bytes(_plan())
    res = _locate(cfg, area_m2=7950, point=_at(20, 90), point_kind="exacto",
                  plans=[str(tmp_path / "p.png")])  # fmt: skip
    top = res["ranking"][0]
    assert res["status"] == "aceptada" and top["ref"] == GOLD
    assert any("punto" in t for t in ev.explain(top)) and any("forma" in t for t in ev.explain(top))


def test_un_punto_equivocado_no_basta(cfg, mundo):
    """El punto cae en otra finca, de superficie muy distinta: a mano, si la superficie no es idéntica."""
    res = _locate(cfg, area_m2=7960, point=_at(945, 920), point_kind="exacto")
    assert res["status"] == "ambigua"


def test_la_forma_no_basta_contra_la_superficie_y_el_punto(cfg, mundo, tmp_path):
    """Un lote del que el plano enseña una parcela: vale si está donde dice el anuncio."""
    (tmp_path / "p.png").write_bytes(_plan())
    cfg["verifier"] = {**cfg.get("verifier", {}), "accept_p": 0.2}
    kw = {"area_m2": 400_000, "plans": [str(tmp_path / "p.png")], "point_kind": "exacto"}
    near, far = (_locate(cfg, point=p, **kw) for p in (_at(20, 90), _at(1400, 1400)))
    assert near["ranking"][0]["ref"] == far["ranking"][0]["ref"] == GOLD
    assert near["status"] == "aceptada" and far["status"] == "ambigua"
    assert not ls.contradicted({"superficie": ">50%", "nombre": "todo"})  # sin datos de portal


def test_el_punto_oculto_ordena_pero_no_acepta(cfg, mundo):
    """Sale del mismo paraje que cita el texto: no puede ser lo que decida, si la superficie no es idéntica."""
    kw = {"point": _at(20, 90), "point_kind": "oculto"}
    alone = _locate(cfg, area_m2=7960)["ranking"][0]
    both = _locate(cfg, area_m2=7960, **kw)["ranking"][0]
    assert alone["ref"] == both["ref"] == GOLD and alone["p"] < both["p"]
    cfg["verifier"] = {**cfg.get("verifier", {}), "accept_p": (alone["p"] + both["p"]) / 2}
    assert _locate(cfg, area_m2=7960, **kw)["status"] == "ambigua"  # solo llega con la zona
    cfg["verifier"]["accept_p"] = alone["p"] - 0.01
    assert _locate(cfg, area_m2=7960, **kw)["status"] == "aceptada"  # llegaba sin ella


def test_sin_punto_ni_planos_no_cambia_nada(cfg, mundo):
    row = _locate(cfg, area_m2=7950)["ranking"][0]
    assert not set(row["levels"]) & set(ls.FEATURES)


def test_la_verificacion_pasa_el_punto_y_los_planos(cfg, monkeypatch):
    cfg["verifier"] = {**cfg.get("verifier", {}), "evidence": True}
    seen = {}
    monkeypatch.setattr(ev, "locate", lambda *a, **kw: seen.update(kw) or {"status": "ambigua"})
    p = Parcel("1", "Finca", 37.0, -5.0, municipality="Bollullos", plans=["p"], point_kind="exacto")
    assert _by_evidence(p, cfg) and seen["point"] == (37.0, -5.0) and seen["plans"] == ["p"]
    seen.clear()
    p = Parcel("1", "Finca", 37.0, -5.0, municipality="Bollullos", description="Olivar")
    assert _by_evidence(p, cfg) and seen["point"] is None  # el centro del pueblo no es una pista
    p.description = "Olivar en 37.0123, -5.0456"  # las coordenadas escritas, sí
    assert _by_evidence(p, cfg) and seen["point"] == (37.0123, -5.0456)
    assert seen["point_kind"] == "exacto"


def test_reverificar_usa_el_punto_del_anuncio_no_el_ya_movido(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parent.parent / "webapp"))
    import server

    path = tmp_path / "a.csv"
    path.write_text("id,lat,lon,punto\n1,37.5,-5.5,exacto\n2,,,exacto\n", encoding="utf-8")
    monkeypatch.setattr(server, "EXTRA_CSVS", [str(path)])
    prop = {"id": "1", "title": "Finca", "lat": 36.0, "lon": -4.0}  # ya movida a una parcela
    p = server._parcel_from_prop(prop, server._csv_extras("1"))
    assert (p.lat, p.lon, p.point_kind) == (37.5, -5.5, "exacto")
    p = server._parcel_from_prop({**prop, "id": "2"}, server._csv_extras("2"))
    assert (p.lat, p.lon, p.point_kind) == (36.0, -4.0, "")  # sin punto en el CSV no hay pista


# ── Fincas de varias parcelas que el anuncio no cita ─────────────────

CUNA = [(121, 0), (260, 0), (121, 90)]  # pegada a la L por la derecha
QUILLA = [(0, -1), (120, -1), (85, -70), (25, -110)]  # y por debajo
TRIO = {GOLD: ELE, "41016A00400057": CUNA, "41016A00400058": QUILLA}
TOTAL = 7950 + 6255 + 7910  # m²: 22.115


def _trio(**more) -> atom.Municipality:
    """Tres parcelas pegadas de formas distintas, y 60 rectángulos lejos."""
    shapes = {**TRIO, **{f"41016A004{n[1:]:0>5}": pts for n, pts in more.items()}}
    for i in range(60):
        x, y = 900 + 130 * (i % 10), 900 + 90 * (i // 10)
        shapes[f"41016A005{100 + i:05d}"] = _box(x, y, 90 + i, 50)
    return atom.Municipality("41016", 30, {r: _cad(r, pts) for r, pts in shapes.items()})


def _shape(*pts) -> list[int]:
    return [ps.outline([list(p) for p in pts])]


def _group(muni, plans, area=TOTAL, numbers=()):
    return ls.plan_group(muni, ls.Signals(shapes=plans, numbers=list(numbers)), area, 0.05)


UNO_POR_PARCELA = [_shape(ELE), _shape(CUNA), _shape(QUILLA)]


def test_un_plano_por_parcela(cfg, mundo, monkeypatch, tmp_path):
    """Como el anuncio de Gualchos: tres planos, cada uno con una parcela, sin citar ninguna."""
    monkeypatch.setattr(ev, "municipality_parcels", lambda cfg, code: _trio())
    plans = []
    for i, pts in enumerate(TRIO.values()):
        (tmp_path / f"{i}.png").write_bytes(_plan(pts, size=(800, 700)))
        plans.append(str(tmp_path / f"{i}.png"))
    for area in (TOTAL, 1.04 * TOTAL):  # la ficha y el texto no siempre dicen lo mismo
        res = _locate(cfg, area_m2=area, plans=plans)
        assert res["status"] == "aceptada" and res["group_from"] == "planos"
        assert res["group"] == [GOLD, "41016A00400058", "41016A00400057"]  # de mayor a menor
        assert [r["ref"] for r in res["ranking"][:3]] == res["group"]
    for area, some in ((1.2 * TOTAL, plans), (TOTAL, plans[:2])):  # no suman; falta un plano
        res = _locate(cfg, area_m2=area, plans=some)
        assert res["status"] == "ambigua" and "group" not in res


def test_las_parcelas_tienen_que_estar_pegadas():
    muni = _trio()
    assert len(_group(muni, UNO_POR_PARCELA)) == 3
    muni.parcels["41016A00400057"] = _cad("41016A00400057", [(x + 100, y) for x, y in CUNA])
    muni = atom.Municipality("41016", 30, muni.parcels)
    assert _group(muni, UNO_POR_PARCELA) == []


def test_una_gemela_al_lado_impide_decidir():
    """Dos bancales casi iguales: el plano no dice cuál es, aunque uno se parezca algo más."""
    turned = [(-1, 0), (-140, 0), (-1, 90)]  # la misma cuña, del revés: no se parece
    assert len(_group(_trio(n70=turned), UNO_POR_PARCELA)) == 3
    twin = [(-140, 0), (-1, 0), (-140, 100)]
    assert _group(_trio(n70=twin), UNO_POR_PARCELA) == []


def test_si_una_sola_ya_mide_lo_anunciado_no_es_un_grupo():
    tiny = {**TRIO, "41016A00400059": [(-13, 0), (-1, 0), (-1, 20)]}  # una caseta de 120 m²
    muni = atom.Municipality("41016", 30, {r: _cad(r, pts) for r, pts in tiny.items()})
    plans = [_shape(ELE), _shape(tiny["41016A00400059"])]
    assert _group(muni, plans, area=7950) == []
    two = [_shape(ELE), _shape(QUILLA)]
    assert _group(muni, two, area=7950 + 7910) == [GOLD, "41016A00400058"]


def test_un_plano_con_todas_y_los_numeros_del_agente():
    muni, whole = _trio(n60=[(-60, 0), (-1, 0), (-1, 15)]), [_shape(*TRIO.values())]
    read = [ls.PlanNumbers("4", [56, 57, 58])]
    assert set(_group(muni, whole, numbers=read)) == set(TRIO)
    assert _group(muni, whole) == []  # sin los números no se sabe cuáles son
    assert _group(muni, [], numbers=read) == []  # ni bastan los números: el agente se equivoca
    assert _group(muni, [_shape(ELE)], numbers=read) == []  # el plano enseña otra cosa
    # Una vecina pequeña leída de más (442 m²): la suma cuadra con ella y sin ella.
    assert _group(muni, whole, numbers=[ls.PlanNumbers("4", [56, 57, 58, 60])]) == []
    assert _group(muni, whole, numbers=[ls.PlanNumbers("", [56, 57, 58])]) == []  # sin polígono


def test_numeros_de_mas_no_estorban_si_hay_un_plano_por_parcela():
    muni = _trio(n60=[(-60, 0), (-1, 0), (-1, 15)])
    read = [ls.PlanNumbers("4", [56, 60]), ls.PlanNumbers("4", [57]), ls.PlanNumbers("4", [58])]
    assert set(_group(muni, UNO_POR_PARCELA, numbers=read)) == set(TRIO)


def test_el_grupo_de_los_planos_no_contradice_lo_que_ya_se_sabe():
    refs = list(TRIO)
    d = ev.Dossier("ok", [ev.Candidate(r, 1.0) for r in [*refs, "otra"]], plan_group=refs)
    assert ev._plans_agree(d, "") and ev._plans_agree(d, GOLD) and not ev._plans_agree(d, "otra")
    d.candidates[0].direct = "explicita"  # el texto cita una de las tres
    assert ev._plans_agree(d, "")
    d.candidates[-1].direct = "explicita"  # …y otra que no está en los planos
    assert not ev._plans_agree(d, "")


# ── Lo que ve el agente ──────────────────────────────────────────────


def test_los_planos_van_primero_y_grandes(cfg, tmp_path):
    for name, size in (("foto", (2400, 1200)), ("plano", (1500, 1200))):
        Image.new("RGB", size).save(tmp_path / f"{name}.png")
    foto, plano = str(tmp_path / "foto.png"), str(tmp_path / "plano.png")
    sizes = [Image.open(io.BytesIO(b)).size for b, _ in Toolbox(cfg).photos([foto] * 6, [plano])]
    assert sizes == [(1500, 1200)]
    sizes = [Image.open(io.BytesIO(b)).size for b, _ in Toolbox(cfg).photos([foto] * 6)]
    assert sizes == [(1024, 512)] * 4


def test_el_agente_lee_los_planos_y_decide_el_codigo(cfg):
    listing = Listing("Finca.", "Bollullos", "Sevilla", images=["f.jpg"], plans=["p.png"])
    cfg["verifier"] = {**cfg.get("verifier", {}), "plan_model": "sonnet"}
    answer = {"pistas": [], "planos": [{"poligono": "4", "dentro": ["56"], "vecinas": ["10"]}]}
    fake = FakeClaude(claude_json(answer), tools=("fotos_anuncio",))
    out = clues.propose_hints(listing, cfg, (), runner=fake)
    call = fake.calls[0]
    assert out["hints"].plans == [ls.PlanNumbers("4", [56], [10])]
    assert out["hints"].weak == ["00400056"] and not out["hints"].direct  # leído en una imagen
    assert call["cmd"][call["cmd"].index("--model") + 1] == "sonnet"
    assert json.loads(call["env"]["SOLAR_PLANOS"]) == [str(Path("p.png").resolve())]
    assert "Planos del anuncio: 1" in call["prompt"]


def test_no_se_gasta_en_planos_sin_nada_que_leer(cfg, tmp_path):
    """Croquis, rellenos y distribuciones de vivienda: el agente ve las fotos de siempre."""
    (tmp_path / "croquis.png").write_bytes(_plan(fill=None, outline=(0, 0, 0)))
    (tmp_path / "catastro.png").write_bytes(_plan())
    croquis, catastro = str(tmp_path / "croquis.png"), str(tmp_path / "catastro.png")
    assert ps.with_color([croquis, catastro, "falta.png"], cfg) == [catastro, "falta.png"]
    fake = FakeClaude(claude_json({"pistas": []}))
    listing = Listing("Finca.", "Bollullos", "Sevilla", images=["f.jpg"], plans=[croquis])
    clues.propose_hints(listing, cfg, (), runner=fake)
    assert "Fotos del anuncio: 1" in fake.calls[0]["prompt"]


def test_sin_planos_el_agente_recibe_lo_de_siempre(cfg):
    fake = FakeClaude(claude_json({"pistas": [], "planos": [{"dentro": ["1"], "vecinas": []}]}))
    out = clues.propose_hints(Listing("Finca.", "Bollullos", "Sevilla"), cfg, (), runner=fake)
    cmd = fake.calls[0]["cmd"]
    assert not out["hints"] and json.loads(cmd[cmd.index("--json-schema") + 1]) == clues.SCHEMA


def test_columnas_nuevas_del_csv(tmp_path):
    path = tmp_path / "a.csv"
    path.write_text(
        "id,lat,lon,fotos,planos,punto\n1,37,-5,a.jpg;b.jpg,p.png,EXACT\n2,37,-5,,,\n",
        encoding="utf-8",
    )
    a, b = load_csv(str(path))
    assert (a.images, a.plans, a.point_kind) == (["a.jpg", "b.jpg"], ["p.png"], "exacto")
    assert (b.images, b.plans, b.point_kind) == ([], [], "")
