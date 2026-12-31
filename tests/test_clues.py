"""Agente de pistas: propone nombres, el código los comprueba y decide (sin red)."""

from __future__ import annotations

import asyncio
import json

import pytest
from test_catastro_atom import _parcel
from test_evidence import WEIGHTS, X, Y
from test_extract import FakeCatastro
from test_verification import _parcel as listing_parcel
from test_verification import _row, catastro, ficha  # noqa: F401  (fixtures)
from test_verifier import FakeClaude, claude_json

from solar_agent import evidence as ev
from solar_agent import verification as ver
from solar_agent.agents import Listing, clues
from solar_agent.agents import tools as tools_mod
from solar_agent.bench import clues_eval as ce
from solar_agent.bench import evidence_eval as ee
from solar_agent.bench.dataset import Case
from solar_agent.bench.runner import make_system
from solar_agent.geo import catastro_atom as atom
from solar_agent.scoring import evaluate_parcel

NAMES = (
    {"nombre": "ACEQUIA PANTANO", "tipo": "agua", "parcelas": 15},
    {"nombre": "CN VALENCINA", "tipo": "camino", "parcelas": 3},
    {"nombre": "CAMINO", "tipo": "camino", "parcelas": 60},
    {"nombre": "LOS POZUELOS", "tipo": "paraje", "parcelas": 40},
    {"nombre": "EL CHAPARRAL", "tipo": "paraje", "parcelas": 90},
)
LISTING = Listing(
    text="Olivar al sitio de los Pozuelos. Linda: este, canal del Pantano; oeste, [PERSONA].",
    municipality="Bollullos",
    province="Sevilla",
)


def _hint(kind, name, quote, origin="texto"):
    return {"tipo": kind, "nombre": name, "cita": quote, "origen": origin}


CANAL = _hint("linda_con", "ACEQUIA PANTANO", "este, canal del Pantano")


# ── Comprobación de las pistas ───────────────────────────────────────


def test_pistas_buenas_pasan_a_la_ficha():
    answer = {"pistas": [CANAL, _hint("esta_en", "Los Pozuelos", "sitio de los Pozuelos"),
                         _hint("cerca_de", "Los Pozuelos", "al sitio de los Pozuelos")]}  # fmt: skip
    hints, good, bad = clues.check_hints(answer, LISTING, NAMES)
    assert hints.ways == {"ACEQUIA PANTANO"} and hints.places == {"LOS POZUELOS"}
    assert hints.near == ["Los Pozuelos"] and len(good) == 3 and not bad


@pytest.mark.parametrize(
    ("hint", "why"),
    [
        (_hint("linda_con", "ACEQUIA PANTANO", "sur, canal del Pantano"), "cita"),  # inventada
        (_hint("linda_con", "ACEQUIA PANTANO", ""), "cita"),
        (_hint("linda_con", "ARROYO DEL CUERNO", "canal del Pantano"), "no es un camino"),
        (_hint("linda_con", "LOS POZUELOS", "canal del Pantano"), "no es un camino"),
        (_hint("esta_en", "ACEQUIA PANTANO", "canal del Pantano"), "no es un paraje"),
        (_hint("linda_con", "CAMINO", "canal del Pantano"), "no distingue"),
        (_hint("linda_con", "CN VALENCINA", "este, canal del Pantano"), "no sale de la cita"),
        (_hint("esta_en", "EL CHAPARRAL", "sitio de los Pozuelos"), "no sale de la cita"),
        (_hint("cerca_de", "Cortijo Zamarra", "canal del Pantano"), "no sale de la cita"),
        (_hint("poligono_parcela", "doce", "canal del Pantano"), "ilegibles"),
        (_hint("referencia", "41016", "canal del Pantano"), "mal formada"),
        (_hint("referencia", "41016A004000580000ZG", "canal del Pantano"), "de control"),
        (_hint("poligono_parcela", "4/56", "plano", "foto"), "no tiene"),  # sin fotos
        (_hint("parcela", "41016A00400056", "canal del Pantano"), "no válido"),
    ],
)
def test_pistas_que_no_se_sostienen_se_descartan(hint, why):
    hints, good, bad = clues.check_hints({"pistas": [hint]}, LISTING, NAMES)
    assert not hints and not good and why in bad[0]["motivo"]


def test_lo_leido_en_una_foto_pesa_como_lo_que_lee_el_ocr():
    listing = Listing(LISTING.text, "Bollullos", "Sevilla", images=["plano.jpg"])
    answer = {"pistas": [_hint("poligono_parcela", "Pol. 4 / 56", "rótulo del plano", "foto"),
                         _hint("referencia", "41016A004000560000ZG", "cartel", "foto"),
                         _hint("referencia", "41016A00400057", "cartel", "foto")]}  # fmt: skip
    hints, _, bad = clues.check_hints(answer, listing, NAMES)
    assert not bad and not hints.direct  # nunca como si lo citara el texto
    assert hints.refs == ["41016A00400056"]  # con letras de control
    assert hints.weak == ["00400056", "00400057"]  # sin ellas


def test_un_numero_del_texto_tiene_que_estar_en_la_cita():
    listing = Listing("Es la parcela 56 del polígono 4, en regadío.", "Bollullos", "Sevilla")
    quote = "parcela 56 del polígono 4"
    answer = {"pistas": [_hint("poligono_parcela", "4/56", quote),
                         _hint("poligono_parcela", "4/57", quote),
                         _hint("referencia", "41016A004000560000ZG", quote)]}  # fmt: skip
    hints, _, bad = clues.check_hints(answer, listing, NAMES)
    assert hints.direct == [("4", "56", False)] and not hints.refs
    assert all("no sale" in b["motivo"] for b in bad) and len(bad) == 2


@pytest.mark.parametrize(
    ("name", "quote", "why"),
    [
        ("4/57", "la parcela 57 del polígono 4", "lindero"),
        ("4/58", "junto a la parcela 58 del polígono 4", "lindero"),
        ("56/4", "parcela 56 del polígono 4", "otro polígono"),
        ("4/56", "parcela 56 del polígono 4, linda", ""),  # la cita coge parte del lindero
    ],
)
def test_la_parcela_de_un_lindero_o_leida_al_reves_no_es_una_pista(name, quote, why):
    text = "Es la parcela 56 del polígono 4, linda al sur con la parcela 57 del polígono 4. "
    listing = Listing(f"{text}Está junto a la parcela 58 del polígono 4.", "Bollullos", "Sevilla")
    answer = {"pistas": [_hint("poligono_parcela", name, quote)]}
    hints, _, bad = clues.check_hints(answer, listing, NAMES)
    assert bool(hints.direct) is not bool(why)
    assert not why or why in bad[0]["motivo"]


def test_la_referencia_de_un_lindero_no_es_una_pista():
    ref = "41016A004000560000ZG"
    answer = {"pistas": [_hint("referencia", ref, f"referencia {ref}")]}
    for text, refs in (
        (f"Con referencia {ref}.", [ref[:14]]),
        (f"Linda con referencia {ref}.", []),
    ):
        assert (
            clues.check_hints(answer, Listing(text, "Bollullos", "Sevilla"), NAMES)[0].refs == refs
        )


def test_respuestas_raras_no_rompen():
    for answer in ({}, {"pistas": None}, {"pistas": ["x", {}, {"tipo": None}]}):
        assert not clues.check_hints(answer, LISTING, NAMES)[0]
    many = {"pistas": [CANAL] * 30}
    assert len(clues.check_hints(many, LISTING, NAMES)[1]) == clues.MAX_HINTS


def test_nombres_parecidos():
    got = [n["nombre"] for n in clues.similar_names(NAMES, LISTING.text)]
    assert set(got) == {"ACEQUIA PANTANO", "LOS POZUELOS"}  # «CAMINO» a secas, nunca
    assert clues.similar_names(NAMES, "camino de Valensina")[0]["nombre"] == "CN VALENCINA"
    assert clues.similar_names(NAMES, "camino de Valencina", skip="Valencina") == []


# ── El agente ────────────────────────────────────────────────────────


def test_el_agente_no_ve_parcelas_ni_probabilidades(cfg):
    fake = FakeClaude(claude_json({"pistas": [CANAL]}), tools=("nombres_oficiales",))
    out = clues.propose_hints(LISTING, cfg, NAMES, runner=fake)
    assert out["hints"].ways == {"ACEQUIA PANTANO"} and out["usage"]["turns"] == 5
    call = fake.calls[0]
    assert "agua · ACEQUIA PANTANO · 15" in call["prompt"]
    assert "CHAPARRAL" not in call["prompt"] and "%" not in call["prompt"]
    allowed = call["cmd"][call["cmd"].index("--allowedTools") + 1]
    assert allowed == "mcp__solar__nombres_oficiales"  # sin fotos, sin buscar parcelas
    schema = json.loads(call["cmd"][call["cmd"].index("--json-schema") + 1])
    assert schema == clues.SCHEMA


def test_el_servidor_recibe_la_carpeta_del_cat_absoluta(cfg, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cfg["apis"]["catastro_cat_dir"] = "privado/cat"
    fake = FakeClaude(claude_json({"pistas": []}))
    clues.propose_hints(LISTING, cfg, NAMES, runner=fake)
    assert fake.calls[0]["env"]["SOLAR_CAT_DIR"] == str((tmp_path / "privado/cat").resolve())


def test_herramienta_nombres_oficiales(cfg, monkeypatch):
    pytest.importorskip("mcp")
    from mcp import Client

    from solar_agent.agents.mcp_server import build_server

    monkeypatch.setattr(clues, "municipality_names", lambda cfg, m, p: NAMES if m else ())

    async def go(**args):
        async with Client(build_server(tools_mod.Toolbox(cfg))) as client:
            res = await client.call_tool("nombres_oficiales", args)
            return json.loads(res.content[0].text)

    got = asyncio.run(go(municipio="Bollullos", provincia="Sevilla", buscar="el Pantano"))
    assert got["nombres"][0]["nombre"] == "ACEQUIA PANTANO"
    assert not asyncio.run(go(municipio="", provincia="", buscar="el Pantano"))["found"]


# ── Linderos con nombre en la ficha ──────────────────────────────────

GOLD, TWIN, CANAL_REF = "41016A00400056", "41016A00400057", "41016A00409001"


@pytest.fixture
def mundo(monkeypatch):
    """Dos fincas gemelas; solo una toca la ACEQUIA PANTANO."""
    parts = [
        _parcel(GOLD, X, Y, X + 100, Y + 50),
        _parcel(CANAL_REF, X + 100, Y - 50, X + 110, Y + 50),
        _parcel(TWIN, X - 300, Y, X - 200, Y + 50),
    ]
    for i in range(40):
        x0, y0 = X - 400 + 60 * (i % 8), Y + 200 + 60 * (i // 8)
        parts.append(_parcel(f"41016A004{100 + i:05d}", x0, y0, x0 + 50, y0 + 30))
    zone, parcels = atom.parse_gml("<F>" + "".join(parts) + "</F>")
    muni = atom.Municipality("41016", zone, parcels)
    cat = {
        r: {
            "names": ["ACEQUIA PANTANO" if r == CANAL_REF else "EL CHAPARRAL"],
            "crops": ["OLIVOS SECANO"],
            "buildings": [],
        }
        for r in parcels
    }
    monkeypatch.setattr(ev, "resolve_municipality", lambda cfg, p, m: ("41016", m))
    monkeypatch.setattr(ee, "find_municipality", lambda cfg, p, m: "41016")
    for mod in (ev, ee):
        monkeypatch.setattr(mod, "municipality_parcels", lambda cfg, code: muni)
        monkeypatch.setattr(mod, "cat_municipality", lambda cfg, code: cat)
    monkeypatch.setattr(ev, "nga_search", lambda cfg, name, m: [])
    monkeypatch.setattr(ev, "nominatim_candidates", lambda cfg, q, limit=5: [])
    monkeypatch.setattr(ev, "cadastral_ref_details", lambda *a: pytest.fail("no hace falta la web"))
    return cat


W = {**WEIGHTS, "m": {**WEIGHTS["m"], "vecino": {"si": 0.6, "no": 0.4}}}
TEXT = "Olivar de 50 áreas en la Zamarra. Linda: este, {}; oeste, [PERSONA]."


def _locate(text, cfg, **kw):
    return ev.locate(text, "BOLLULLOS", "Sevilla", cfg, weights=W, **kw)


def test_tocar_el_camino_que_nombra_el_texto_decide(cfg, mundo):
    res = _locate(TEXT.format("acequia Pantano"), cfg)
    assert res["status"] == "aceptada" and res["ranking"][0]["ref"] == GOLD
    assert res["ranking"][0]["levels"]["vecino"] == "si"
    assert "toca el camino" in " ".join(ev.explain(res["ranking"][0]))


def test_la_pista_del_agente_resuelve_lo_que_las_reglas_no_ven(cfg, mundo):
    text = TEXT.format("el canal del embalse")  # sin ninguna palabra en común
    before = _locate(text, cfg)
    assert before["status"] == "ambigua" and "vecino" not in before["ranking"][0]["levels"]
    after = _locate(text, cfg, hints=ev.Hints(ways={"ACEQUIA PANTANO"}))
    assert after["status"] == "aceptada" and after["ranking"][0]["ref"] == GOLD


def test_un_paraje_del_agente_no_basta_si_lo_comparten_todas(cfg, mundo):
    text = TEXT.format("el canal del embalse")
    res = _locate(text, cfg, hints=ev.Hints(places={"EL CHAPARRAL"}))
    assert res["status"] == "ambigua" and res["ranking"][0]["levels"]["paraje"] == "dentro"


def test_el_paraje_cuenta_por_distancia(cfg, mundo):
    """La finca se llama de otra manera, pero está pegada al paraje del texto."""
    for ref, d in mundo.items():
        if ref not in (GOLD, TWIN, CANAL_REF):
            d["names"] = ["LOS LLANOS"]
    mundo[TWIN]["names"] = ["ZAMARRA"]
    mundo[GOLD]["names"] = ["DEHESA VIEJA"]
    muni = ev.municipality_parcels(cfg, "41016")
    clues_ = ev.read_clues("Olivar en la Zamarra", "BOLLULLOS")
    _, levels = ev.parcel_levels(clues_, muni, {"nga": [], "osm": []}, mundo)
    assert levels(TWIN)["paraje"] == "dentro" and "nombre" not in levels(TWIN)
    assert levels(GOLD)["paraje"] == "<=1000"  # a 300 m, y se llama de otra manera
    # Si ninguna parcela lleva el nombre, no hay distancia que medir ni nada que decir.
    clues_ = ev.read_clues("Olivar en el Encinarejo", "BOLLULLOS")
    _, levels = ev.parcel_levels(clues_, muni, {"nga": [], "osm": []}, mundo)
    assert not {"paraje", "nombre"} & set(levels(GOLD))


@pytest.mark.parametrize(
    ("dist", "level"),
    [(0.0, "dentro"), (120.0, "<=250"), (900.0, "<=1000"), (1999.0, "<=2000"), (None, ">2000")],
)
def test_niveles_de_distancia_al_paraje(dist, level):
    assert ev.place_level(dist) == level and level in ev.LEVELS["paraje"]


def test_la_preseleccion_no_deja_fuera_a_la_que_mejor_encaja(cfg, mundo):
    """Superficie muy distinta, pero es la única que toca el camino del texto."""
    text = "Olivar de 15 áreas en la Zamarra. Linda: este, acequia Pantano; oeste, [PERSONA]."
    muni = ev.municipality_parcels(cfg, "41016")
    d = ev.shortlist(
        ev.read_clues(text, "BOLLULLOS"), muni, {"nga": [], "osm": []}, size=3, cat=mundo
    )
    assert GOLD in [c.ref for c in d.candidates]


@pytest.mark.parametrize(
    ("name", "words", "expected"),
    [
        ("AYO DEL PINAR", {"PINAR"}, True),
        ("CNO PINAR ALTILLO", {"PINAR"}, False),  # falta una palabra propia
        ("CAMINO DE SERVICIO", {"CAMINO", "SERVICIO"}, False),  # genérico
        ("ARROYO", {"ARROYO"}, False),
    ],
)
def test_nombres_de_caminos(name, words, expected):
    assert ev.way_named([name], words) is expected


# ── En el flujo de verificación ──────────────────────────────────────


@pytest.fixture
def con_nombres(monkeypatch):
    names = ({"nombre": "ARROYO TALEGON", "tipo": "agua", "parcelas": 4},)
    monkeypatch.setattr(clues, "municipality_names", lambda *a: names)
    return FakeClaude(
        claude_json({"pistas": [_hint("linda_con", "ARROYO TALEGON", "paraje Talegón")]}),
        tools=("nombres_oficiales",),
    )


def test_las_pistas_rehacen_la_ficha_y_decide_el_codigo(
    cfg, fake_geo, catastro, ficha, con_nombres  # noqa: F811
):  # fmt: skip
    ref = FakeCatastro.REF
    ficha["res"] = {"status": "ambigua", "ranking": [_row(ref, 0.4)], "p_none": 0.5}
    ficha["with_hints"] = {"status": "aceptada", "ranking": [_row(ref, 0.95)], "p_none": 0.01}
    r = evaluate_parcel(listing_parcel(size_m2=30_000), cfg)
    v = ver.verify_result(r, cfg, use_agent=True, runner=con_nombres).verification
    assert v["status"] == "verificada" and v["method"] == "pistas" and v["confidence"] == "95%"
    assert "«paraje Talegón» → ARROYO TALEGON" in v["evidence"][-1]
    assert ficha["hints"].ways == {"ARROYO TALEGON"} and v["usage"]["turns"] == 5
    json.dumps(v)


def test_las_pistas_tambien_fuera_de_la_provincia_configurada(
    cfg, fake_geo, catastro, ficha, con_nombres, monkeypatch  # noqa: F811
):  # fmt: skip
    names = clues.municipality_names()
    monkeypatch.setattr(clues, "municipality_names", lambda c, m, p: () if p else names)
    amb = {"status": "ambigua", "ranking": [_row(FakeCatastro.REF, 0.5)], "p_none": 0.4}
    ficha.update(res=amb, with_hints=amb)
    cfg["geolocate"]["province"] = "Málaga"
    r = evaluate_parcel(listing_parcel(), cfg)
    v = ver.verify_result(r, cfg, use_agent=True, runner=con_nombres).verification
    assert v["method"] == "pistas" and len(con_nombres.calls) == 1


def test_si_sigue_ambigua_se_guardan_candidatas_y_consumo(
    cfg, fake_geo, catastro, ficha, con_nombres  # noqa: F811
):  # fmt: skip
    amb = {"status": "ambigua", "ranking": [_row(FakeCatastro.REF, 0.5)], "p_none": 0.4}
    ficha.update(res=amb, with_hints=amb)
    r = ver.verify_result(
        evaluate_parcel(listing_parcel(), cfg), cfg, use_agent=True, runner=con_nombres
    )
    v = r.verification
    assert v["status"] == "ambigua" and v["method"] == "pistas" and r.provisional
    assert v["candidates"][0]["ref"] == FakeCatastro.REF and v["usage"]["turns"] == 5


def test_si_el_agente_falla_queda_lo_que_sabia_la_ficha(
    cfg, fake_geo, catastro, ficha, con_nombres  # noqa: F811
):  # fmt: skip
    ficha["res"] = {"status": "ambigua", "ranking": [_row(FakeCatastro.REF, 0.5)], "p_none": 0.4}
    broken = FakeClaude("Claude usage limit reached", code=1)
    r = ver.verify_result(
        evaluate_parcel(listing_parcel(), cfg), cfg, use_agent=True, runner=broken
    )
    v = r.verification
    assert v["status"] == "ambigua" and v["error_kind"] == "usage_limit" and v["candidates"]


# ── Benchmark ────────────────────────────────────────────────────────


VIEJO = "ACEQUIA PANTANO VIEJO"  # las reglas piden todas las palabras; el agente, no
NAMES_VIEJO = ({"nombre": VIEJO, "tipo": "agua", "parcelas": 15}, *NAMES[1:])


@pytest.fixture
def mundo_viejo(mundo):
    mundo[CANAL_REF]["names"] = [VIEJO]
    return mundo


def _lot(cid="L1", muni="BOLLULLOS"):
    return Case(id=cid, url="", tags={"split": "dev"},
                gold={"ref_catastral": GOLD, "is_rustic": True},
                input={"text": TEXT.format("canal del Pantano"), "municipality": muni,
                       "province": "Sevilla"})  # fmt: skip


def test_sistema_pistas_solo_llama_al_agente_si_hace_falta(cfg, mundo_viejo, monkeypatch):
    monkeypatch.setattr(ev, "default_weights", lambda: W)
    monkeypatch.setattr(clues, "municipality_names", lambda *a: NAMES_VIEJO)
    fake = FakeClaude(claude_json({"pistas": []}))
    lot = _lot().listing
    lot.text = TEXT.format("acequia Pantano Viejo")
    facts, trace = make_system("pistas:haiku", runner=fake).run(lot, cfg)
    assert facts.ref_catastral == GOLD and not fake.calls  # las reglas ya lo casan
    lot.text = TEXT.format("el canal del Pantano")
    fake.stdout = claude_json({"pistas": [_hint("linda_con", VIEJO, "el canal del Pantano")]})
    facts, trace = make_system("pistas:haiku", runner=fake).run(lot, cfg)
    assert facts.ref_catastral == GOLD and trace.usage.runs == 1
    assert facts.provenance["ref_catastral"] == "pistas"


def test_la_medida_guarda_se_reanuda_y_para_sin_suscripcion(
    cfg, mundo_viejo, monkeypatch, tmp_path
):
    monkeypatch.setattr(ce, "municipality_names", lambda *a: NAMES_VIEJO)
    lots = [_lot("L1"), _lot("L2")]
    for lot in lots:
        lot.input["text"] = TEXT.format("el canal del Pantano")
    path = tmp_path / "pistas.jsonl"
    limit = FakeClaude("Claude usage limit reached", code=1)
    assert ce.ask_agent(lots, cfg, path, workers=1, runner=limit) == {} and len(limit.calls) == 1
    hint = _hint("linda_con", VIEJO, "el canal del Pantano")
    fake = FakeClaude(claude_json({"pistas": [hint]}))
    got = ce.ask_agent(lots[:1], cfg, path, workers=1, runner=fake)
    assert got["L1"]["hints"].ways == {VIEJO}
    ce.ask_agent(lots, cfg, path, workers=1, runner=fake)
    assert len(fake.calls) == 2  # L1 no se repite


def test_comparacion_de_reglas_y_agente(cfg, mundo_viejo, monkeypatch, tmp_path):
    monkeypatch.setattr(ce, "municipality_names", lambda *a: NAMES_VIEJO)
    lots = [_lot(f"L{i}", f"PUEBLO {i}") for i in range(4)]
    for lot in lots:
        lot.input["text"] = TEXT.format("el canal del Pantano")
    recs = ee.build_dossiers(lots, cfg, procs=1)
    ee.save_dossiers(recs, tmp_path / "fichas.jsonl")
    monkeypatch.setattr(ee, "ProcessPoolExecutor", lambda n: pytest.fail("en serie"))
    build = ee.build_dossiers
    monkeypatch.setattr(ee, "build_dossiers", lambda *a, **k: build(*a, **{**k, "procs": 1}))
    hint = _hint("linda_con", VIEJO, "el canal del Pantano")
    fake = FakeClaude(claude_json({"pistas": [hint]}))
    run_dir = ce.run_clues(lots, cfg, tmp_path, tmp_path / "out", workers=1, runner=fake)
    after = ee.load_dossiers(run_dir / "fichas.jsonl")
    assert all(r["gold_cand"].levels["vecino"] == "si" for r in after)
    md = (run_dir / "resumen.md").read_text(encoding="utf-8")
    assert "agente en 4" in md and "Pistas aceptadas: 4" in md
