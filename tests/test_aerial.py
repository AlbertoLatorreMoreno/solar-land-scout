"""La foto aérea de las finalistas: dos miradas a ciegas que solo señalan (sin red)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from test_extract import FakeCatastro
from test_verification import _parcel, _row, catastro, ficha  # noqa: F401  (fixtures)
from test_verifier import FakeClaude, claude_json

from solar_agent import verification as ver
from solar_agent.agents import AgentError, Listing, aerial, clues
from solar_agent.agents.tools import Toolbox
from solar_agent.scoring import evaluate_parcel

Image = pytest.importorskip("PIL.Image")
REFS = ["99999A001000%02d" % n for n in range(1, 13)]
LISTING = Listing(text="Cereal junto a la vía del tren, 3,5 hectáreas.", municipality="Villaltiva")


def _square(x):
    return SimpleNamespace(rings=[[(x, 0), (x + 100, 0), (x + 100, 100), (x, 100), (x, 0)]])


@pytest.fixture
def ign(cfg, monkeypatch, tmp_path):
    """Un municipio con doce parcelas; cada foto es de un gris distinto."""
    cfg["apis"]["cache_dir"] = str(tmp_path)
    parcels = {ref: _square(1_000 * i) for i, ref in enumerate([*REFS, FakeCatastro.REF])}
    muni = SimpleNamespace(zone=30, parcels=parcels)
    monkeypatch.setattr(aerial, "municipality_parcels", lambda cfg, code: muni)
    asked = []

    def photo(cfg, zone, box, size, layer=""):
        asked.append(box)
        return Image.new("RGB", size, (round((box[0] + 50) / 1_000) * 15 + 20,) * 3)

    monkeypatch.setattr(aerial, "orthophoto", photo)
    return asked


class Looker(FakeClaude):
    """Un agente que reconoce en las láminas la parcela que busca, por su gris."""

    def __init__(self, picks, tools=("fotos_anuncio",), cfg=None):
        super().__init__("", tools=tools)
        self.picks, self.cfg, self.orders = list(picks), cfg, []

    def __call__(self, cmd, prompt, *, cwd, timeout):
        super().__call__(cmd, prompt, cwd=cwd, timeout=timeout)
        ref, p = self.picks[len(self.calls) - 1]
        sheets = json.loads(self.calls[-1]["env"]["SOLAR_PLANOS"])
        greys = []
        for data, _ in Toolbox(self.cfg).photos([], sheets):  # por donde los ve el agente
            im = _open(data)
            for i in range(5):
                x, y = (i % 3) * 440 + 215, (i // 3) * 465 + 32 + 215
                greys.append(im.getpixel((x, y))[0])
        known = [*REFS, FakeCatastro.REF]
        order = [known[round((g - 20) / 15)] for g in greys if g < 245]
        self.orders.append(order)
        rows = [{"letra": "ninguna", "p": round(1 - p, 2)}]
        if ref:
            rows.append({"letra": aerial.LETTERS[order.index(ref)], "p": p})
        out = claude_json({"probabilidades": rows, "detalles": "cereal  y vía\ndel tren"})
        return 0, out, ""


def _open(data):
    import io

    return Image.open(io.BytesIO(data)).convert("RGB")


def _rows(refs=REFS):
    return [{"ref": r} for r in refs]


def test_las_dos_miradas_coinciden(cfg, ign):
    look = Looker([(REFS[6], 0.9), (REFS[6], 0.8)], cfg=cfg)
    out = aerial.point_out(LISTING, _rows(), cfg, runner=look)
    assert out["ref"] == REFS[6] and out["detail"] == "cereal y vía del tren"
    assert out["usage"].runs == 2
    assert len(ign) == 10  # las diez primeras, y una foto por parcela para las dos miradas
    assert look.orders[0] != look.orders[1] and sorted(look.orders[0]) == REFS[:10]


def test_el_agente_no_ve_referencias_ni_superficies(cfg, ign):
    look = Looker([(REFS[6], 0.9), (REFS[6], 0.9)], cfg=cfg)
    aerial.point_out(LISTING, _rows(), cfg, runner=look)
    call = look.calls[0]
    assert "99999A" not in call["prompt"] and "3,5" not in call["prompt"]
    assert "vía del tren" in call["prompt"]
    assert call["cmd"][call["cmd"].index("--model") + 1] == cfg["verifier"]["aerial_model"]
    assert call["cmd"][call["cmd"].index("--allowedTools") + 1].endswith("fotos_anuncio")


@pytest.mark.parametrize(
    ("picks", "launches"),
    [
        ([(REFS[1], 0.9), (REFS[2], 0.9)], 2),  # cada una dice una
        ([(REFS[1], 0.9), (REFS[1], 0.79)], 2),
        ([(REFS[1], 0.79), (REFS[1], 0.9)], 1),  # la segunda ya no puede cambiar nada
        ([("", 0.1)], 1),
    ],
)
def test_sin_acuerdo_no_se_senala_ninguna(cfg, ign, picks, launches):
    look = Looker(picks, cfg=cfg)
    out = aerial.point_out(LISTING, _rows(), cfg, runner=look)
    assert out["ref"] == "" and out["detail"] == "" and out["usage"].runs == launches


def test_si_no_ha_mirado_las_fotos_no_cuenta(cfg, ign):
    look = Looker([(REFS[1], 0.9), (REFS[1], 0.9)], tools=(), cfg=cfg)
    assert aerial.point_out(LISTING, _rows(), cfg, runner=look)["ref"] == ""


def test_sin_con_que_mirar_no_se_lanza(cfg, ign, monkeypatch):
    def launched(*a, **k):
        raise AssertionError("no hacía falta lanzar el agente")

    assert aerial.point_out(LISTING, _rows(REFS[:1]), cfg, runner=launched) is None
    roads = [REFS[0], "99999A00109001"]
    assert aerial.point_out(LISTING, _rows(roads), cfg, runner=launched) is None
    assert aerial.point_out(Listing(text=" "), _rows(), cfg, runner=launched) is None
    off = {**cfg, "verifier": {**cfg["verifier"], "aerial": False}}
    assert aerial.point_out(LISTING, _rows(), off, runner=launched) is None

    def down(*a, **k):
        raise OSError("sin red")

    monkeypatch.setattr(aerial, "orthophoto", down)
    assert aerial.point_out(LISTING, _rows(), cfg, runner=launched) is None


def test_las_urbanas_no_se_miran(cfg, ign):
    look = Looker([("", 0.1)], cfg=cfg)
    aerial.point_out(LISTING, _rows(["4567801UF7646N", *REFS[:2]]), cfg, runner=look)
    assert sorted(look.orders[0]) == REFS[:2]


def test_las_dos_miradas_nunca_llevan_el_mismo_orden(cfg, ign):
    look = Looker([(REFS[0], 0.9), (REFS[0], 0.9)], cfg=cfg)
    assert aerial.point_out(LISTING, _rows(REFS[:2]), cfg, runner=look)["ref"] == REFS[0]
    assert look.orders[0] == look.orders[1][::-1]


def test_el_agente_abre_las_laminas_este_donde_este_la_cache(cfg, tmp_path, monkeypatch):
    home = tmp_path / "casa"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    cfg["apis"]["cache_dir"] = str(home / "cache")
    folder = aerial.sheets_folder(cfg) / "x"
    folder.mkdir(parents=True)
    photos = {r: Image.new("RGB", (430, 430)) for r in REFS[:2]}
    sheets = aerial._sheets(photos, REFS[:2], folder)
    assert len(Toolbox(cfg).photos([], sheets)) == 1
    (home / "otra.jpg").write_bytes(b"x")  # lo que hay al lado de la caché sigue cerrado
    assert not Toolbox(cfg).photos([], [str(home / "otra.jpg")])


@pytest.mark.parametrize(
    ("text", "hidden"),
    [
        ("finca de 3,5 hectáreas", "3,5"),
        ("finca de tres hectáreas y media de olivar", "media"),
        ("mide 35 000 m2 en llano", "35"),
        ("mide 35.000 mts en llano", "35"),
        ("tiene 10 fanegas", "10"),
        ("3 ha 45 a 12 ca de secano", "45"),
        ("veinticinco áreas y cuarenta centiáreas", "cuarenta"),
        ("Superficie: 35.000. Con pozo", "35"),
    ],
)
def test_superficies_que_se_tapan(text, hidden):
    assert hidden not in aerial._AREA.sub("[superficie]", text)


@pytest.mark.parametrize(
    "text",
    [
        "a 300 metros de la vía del tren",
        "dos casas y una nave",
        "500 olivos",
        "a 3 km",
        "y casa",
        "llega y a la derecha",
        "de 500 a 600 olivos",
        "junto a un área recreativa",
        "un almacén",
    ],
)
def test_pistas_que_no_son_superficies(text):
    assert aerial._AREA.sub("[superficie]", text) == text


def test_solo_se_ensenan_las_laminas_que_caben(cfg, ign):
    none = {**cfg, "verifier": {**cfg["verifier"], "max_plans": 0}}
    assert aerial.point_out(LISTING, _rows(), none, runner=None) is None
    small = {**cfg, "verifier": {**cfg["verifier"], "max_plans": 1}}
    look = Looker([("", 0.1)], cfg=small)
    aerial.point_out(LISTING, _rows(), small, runner=look)
    assert sorted(look.orders[0]) == REFS[:5]


@pytest.mark.parametrize(
    "rows",
    [
        None,
        "A",
        [],
        ["A"],
        [{"letra": "A", "p": 0.9}],  # falta el resto
        [{"letra": "A", "p": 0.9}, {"letra": "A", "p": 0.1}],
        [{"letra": "D", "p": 0.9}, {"letra": "ninguna", "p": 0.1}],  # no hay D
        [{"letra": "AB", "p": 0.9}, {"letra": "ninguna", "p": 0.1}],
        [{"letra": "", "p": 0.9}, {"letra": "ninguna", "p": 0.1}],
        [{"letra": "A", "p": "0.9"}, {"letra": "ninguna", "p": 0.1}],
        [{"letra": "A", "p": True}, {"letra": "ninguna", "p": 0.0}],
        [{"letra": "A", "p": float("nan")}, {"letra": "ninguna", "p": 0.1}],
        [{"letra": "A", "p": 0.1}, {"letra": "Ninguna", "p": 0.9}],
    ],
)
def test_una_respuesta_rota_no_senala(rows):
    assert aerial.read_answer({"probabilidades": rows}, REFS[:3]) == ("", 0.0)


def test_respuesta_buena():
    rows = [{"letra": "b", "p": 0.85}, {"letra": "ninguna", "p": 0.15}]
    assert aerial.read_answer({"probabilidades": rows}, REFS[:3]) == (REFS[1], 0.85)


# ── En el flujo de verificación ──────────────────────────────────────


@pytest.fixture
def ambigua(cfg, fake_geo, catastro, ficha, ign, monkeypatch):  # noqa: F811
    monkeypatch.setattr(clues, "municipality_names", lambda *a: ({"nombre": "X", "tipo": "agua"},))
    empty = {
        "hints": None, "accepted": [], "rejected": [], "status": "ok", "model": "m",
        "usage": {"turns": 1}, "tool_calls": [],
    }  # fmt: skip
    monkeypatch.setattr(clues, "propose_hints", lambda *a, **k: empty)
    rows = [_row(r, 0.5 / (i + 1)) for i, r in enumerate([*REFS[:4], FakeCatastro.REF])]
    ficha["res"] = {"status": "ambigua", "ranking": rows, "p_none": 0.1}
    return evaluate_parcel(_parcel(), cfg)


def test_la_senalada_sale_la_primera_pero_sigue_ambigua(cfg, ambigua):
    ref = FakeCatastro.REF  # la quinta: sin la foto no estaría entre las tres que se enseñan
    look = Looker([(ref, 0.95), (ref, 0.95)], cfg=cfg)
    r = ver.verify_result(ambigua, cfg, use_agent=True, runner=look)
    v = r.verification
    assert v["status"] == "ambigua" and r.provisional and not r.parcel.ref_catastral
    assert [c["ref"] for c in v["candidates"]] == [ref, *REFS[:3]]  # no echa a ninguna
    assert v["candidates"][0]["evidence"][0] == "foto aérea: cereal y vía del tren"
    assert v["aerial"]["ref"] == ref and v["usage"]["agent_runs"] == 2 and v["usage"]["turns"] == 11
    assert f"La foto aérea señala {ref}" in r.notes[-1]
    json.dumps(v)


def test_sin_senal_todo_queda_como_estaba(cfg, ambigua):
    r = ver.verify_result(ambigua, cfg, use_agent=True, runner=Looker([("", 0.1)], cfg=cfg))
    assert [c["ref"] for c in r.verification["candidates"]] == REFS[:3]
    assert "foto aérea" not in r.notes[-1]


def test_si_falla_quedan_las_candidatas(cfg, ambigua):
    def broken(*a, **k):
        raise AgentError("usage_limit", "límite")

    v = ver.verify_result(ambigua, cfg, use_agent=True, runner=broken).verification
    assert v["status"] == "ambigua" and len(v["candidates"]) == 3
    assert v["aerial"] == {"error_kind": "usage_limit"} and "error_kind" not in v


def test_ningun_otro_fallo_pierde_las_candidatas(cfg, ambigua, monkeypatch):
    def full(*a):
        raise OSError("disco lleno")

    monkeypatch.setattr(aerial, "_sheets", full)
    v = ver.verify_result(ambigua, cfg, use_agent=True).verification
    assert v["status"] == "ambigua" and len(v["candidates"]) == 3 and "aerial" not in v


def test_sin_limite_no_se_insiste_con_las_demas(cfg, ambigua, ign, monkeypatch):
    monkeypatch.setattr(ver, "select_candidates", lambda results, *a: results)
    launched = []

    def broken(*a, **k):
        launched.append(1)
        raise AgentError("usage_limit", "límite")

    ads = [ambigua, evaluate_parcel(_parcel(id="p2", size_m2=51_230), cfg)]
    out = ver.verify_candidates(ads, cfg, use_agent=True, runner=broken)
    assert len(launched) == 1 and [r.verification["status"] for r in out] == ["ambigua"] * 2


def test_sin_el_texto_del_anuncio_no_se_mira(cfg, ambigua, ign):
    ambigua.parcel.description, ambigua.parcel.plans = "", ["plano.png"]
    ver.verify_result(ambigua, cfg, use_agent=True)
    assert not ign


def test_sin_agente_no_se_mira(cfg, ambigua, ign):
    v = ver.verify_result(ambigua, cfg).verification
    assert v["status"] == "ambigua" and not ign
