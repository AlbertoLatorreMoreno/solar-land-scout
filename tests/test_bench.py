"""Arnés del benchmark de localización: notas, oráculo y nulo, informe y dataset."""

from __future__ import annotations

import importlib
import json

import pytest
from test_extract import FakeCatastro

from solar_agent.agents import ParcelFacts
from solar_agent.agents import tools as tools_mod
from solar_agent.bench import dataset as ds
from solar_agent.bench.cli import main, select_cases
from solar_agent.bench.dataset import Case, parse_lot, polpar_in_text
from solar_agent.bench.report import bootstrap_ci, leaderboard_md, summarize, wilson, write_report
from solar_agent.bench.runner import grade, make_system, run_benchmark

GOLD = {"is_rustic": True, "surface_m2": 13671.0, "ref_catastral": FakeCatastro.REF}


def test_acertada_equivocada_o_sin_respuesta():
    assert grade(ParcelFacts(ref_catastral=FakeCatastro.REF), GOLD) == {
        "locate": "correct",
        "score": 1,
    }
    assert grade(ParcelFacts(ref_catastral="14021A00500099"), GOLD)["locate"] == "wrong"
    assert grade(ParcelFacts(), GOLD) == {"locate": "abstain", "score": 0, "review": False}
    # No responde, pero la deja entre las tres que propone revisar a mano.
    amb = ParcelFacts(candidates=["14021A00500099", FakeCatastro.REF])
    assert grade(amb, GOLD) == {"locate": "abstain", "score": 0, "review": True}
    # Sin referencia estructurada no hay verdad: no se puntúa.
    assert grade(ParcelFacts(ref_catastral="x"), {"ref_catastral": None})["locate"] is None


def _cases(n=4, text="RÚSTICA. Olivar en Baena."):
    return [
        Case(id=f"c{i}", url="", input={"text": text, "municipality": "Baena",
                                        "province": "Córdoba"},
             gold=dict(GOLD), tags={"difficulty": "sin_pistas_directas", "split": "dev"})
        for i in range(n)
    ]  # fmt: skip


def test_solo_rusticas_con_verdad_y_por_split():
    urbana = Case(
        id="u", url="", input={}, gold={**GOLD, "is_rustic": False}, tags={"split": "dev"}
    )
    sin_ref = Case(id="s", url="", input={}, gold={**GOLD, "ref_catastral": None}, tags={})
    test = Case(id="t", url="", input={}, gold=dict(GOLD), tags={"split": "test"})
    cases = [*_cases(2), urbana, sin_ref, test]
    assert [c.id for c in select_cases(cases, split="dev")] == ["c0", "c1"]
    assert len(select_cases(cases, split="dev", all_classes=True)) == 3
    assert len(select_cases(cases, limit=1)) == 1
    many = _cases(10)
    a = select_cases(many, limit=3, seed=7)
    assert a == select_cases(many, limit=3, seed=7) and a != many[:3]  # reproducible
    assert [c.id for c in select_cases(many, ids=["c5", "c1", "zz"])] == ["c5", "c1"]


@pytest.fixture
def catastro(monkeypatch):
    fake = FakeCatastro()
    monkeypatch.setattr(tools_mod, "cadastral_ref_details", fake.details)
    monkeypatch.setattr(tools_mod, "cadastral_ref_to_coords", fake.coords)
    monkeypatch.setattr(tools_mod, "poligono_parcela_to_ref", fake.polpar)
    return fake


def test_oraculo_100_y_nulo_0(cfg, tmp_path, catastro):
    cases = _cases(2) + _cases(2, "Olivar, parcela 12 del polígono 5 de Baena.")
    run = run_benchmark(cases, ["null", "oracle", "rules+catastro"], cfg, tmp_path, run_id="t")
    summary = write_report(run)
    found = {s["system"]: s["found"] for s in summary["systems"]}
    assert found == {"null": 0.0, "oracle": 1.0, "rules+catastro": 0.5}
    md = (run / "leaderboard.md").read_text(encoding="utf-8")
    assert "`oracle`" in md and "Wrong parcel" in md


def test_sistemas_desconocidos():
    with pytest.raises(ValueError):
        make_system("magia:opus")


def test_intervalos():
    lo, hi = bootstrap_ci([1.0] * 10 + [0.0] * 10)
    assert lo < 0.5 < hi
    lo, hi = wilson(18, 20)
    assert 0.6 < lo < 0.9 < hi <= 1.0


def test_tabla_markdown_sin_resultados(tmp_path):
    (tmp_path / "meta.json").write_text(json.dumps({"run_id": "x", "cases": 0, "reps": 1}))
    assert "| System |" in leaderboard_md(summarize(tmp_path))


# ── Construcción del dataset ──────────────────────────────────────────

LOT_HTML = """
<h3>Datos del bien subastado</h3><div><h4>Bien 1 - Inmueble (Finca r&#xFA;stica)</h4>
<table>
<tr><th>Descripci&#xF3;n</th><td>RUSTICA: olivar en el paraje Talegón, parcela 12 del
polígono 5 de Baena. TITULARIDADES Nombre: JUAN Apellidos: GARCIA N.I.F.: 12.345.678-Z</td></tr>
<tr><th>Localidad</th><td>BAENA</td></tr><tr><th>Provincia</th><td>C&#xF3;rdoba</td></tr>
<tr><th>Referencia catastral</th><td><a href="#">14021A00500012</a></td></tr>
</table></div>
"""


def test_ficha_del_lote():
    lot = parse_lot(LOT_HTML)
    assert lot["category"] == "Finca rústica"
    assert lot["fields"]["Localidad"] == "BAENA"
    assert lot["fields"]["Referencia catastral"] == "14021A00500012"


def test_caso_con_verdad_del_catastro_y_sin_datos_personales(cfg, monkeypatch):
    fake = FakeCatastro()
    monkeypatch.setattr(ds, "cadastral_ref_details", fake.details)
    monkeypatch.setattr(ds, "cadastral_ref_to_coords", fake.coords)
    case = ds.make_case("SUB-1", parse_lot(LOT_HTML), "Córdoba", cfg)
    assert case.gold["ref_catastral"] == FakeCatastro.REF and case.gold["is_rustic"] is True
    assert case.gold["surface_m2"] == 13671.0
    assert case.provenance["is_rustic"].startswith("catastro")
    assert case.tags["difficulty"] == "poligono_parcela"
    text = case.input["text"]
    assert "GARCIA" not in text and "12.345.678-Z" not in text
    # La referencia estructurada es la respuesta: no forma parte de la entrada.
    assert FakeCatastro.REF not in json.dumps(case.input)


def test_polpar_en_texto():
    assert polpar_in_text("parcela 12 del polígono 5", "5", "12")
    assert polpar_in_text("Pol. 005 Parc. 00012", "5", "12")
    assert not polpar_in_text("parcela 12", "5", "12")


def test_ampliar_el_conjunto_etiqueta_y_no_repite_parcelas(cfg, tmp_path, monkeypatch):
    out = tmp_path / "cases.jsonl"
    old = Case(id="T1", url="", input={}, gold={**GOLD}, tags={"split": "test"})
    ds.save_cases(out, [old])
    monkeypatch.setattr(ds, "_search", lambda s, code, sub, pause: ["T1", "N1", "N2", "N3"])

    class Resp:
        text = ""

        def raise_for_status(self):
            pass

    monkeypatch.setattr(
        ds, "get_session", lambda c: type("S", (), {"get": lambda *a, **k: Resp()})()
    )
    monkeypatch.setattr(ds, "parse_lot", lambda html: {"fields": {}, "category": "Finca rústica"})
    refs = {"N1": FakeCatastro.REF, "N2": "29079A01600231", "N3": None}  # N1 repite parcela

    def fake_case(sid, lot, name, cfg_):
        return Case(id=sid, url="", input={"text": "x"}, gold={"is_rustic": True,
                    "ref_catastral": refs[sid]}, tags={})  # fmt: skip

    monkeypatch.setattr(ds, "make_case", fake_case)
    cases = ds.build_boe_dataset(cfg, out, per_province=4, other=0, provinces=["malaga"],
                                 pause=0, require_ref=True, append=True, split="dev")  # fmt: skip
    assert [c.id for c in cases] == ["T1", "N2"]  # ni T1 otra vez, ni N1 (misma parcela), ni N3
    assert cases[0].tags["split"] == "test" and cases[1].tags["split"] == "dev"
    assert [c.id for c in ds.load_cases(out)] == ["T1", "N2"]


def test_cli_run_acepta_lotes_concretos(tmp_path):
    from solar_agent.bench.cli import _ids, build_parser

    args = build_parser().parse_args(["run", "--ids", "a,b", "--semilla", "7", "--limit", "3"])
    assert (args.ids, args.semilla, args.limit) == ("a,b", 7, 3)
    (tmp_path / "results.jsonl").write_text(
        "\n".join(json.dumps({"case_id": c}) for c in ("x", "y", "x")), encoding="utf-8"
    )
    assert _ids(str(tmp_path)) == ["x", "y"] and _ids("a, b") == ["a", "b"]


# ── El test se mide una sola vez ──────────────────────────────────────


def _dev_y_test(tmp_path):
    """Fichero con lotes inventados: «a» y «c» de desarrollo, «b» de test y «n» sin etiqueta."""
    tags = {"a": {"split": "dev"}, "b": {"split": "test"}, "c": {"split": "dev"}, "n": {}}
    path = tmp_path / "cases.jsonl"
    ds.save_cases(
        path,
        [
            Case(id=i, url="", input={"text": "x", "municipality": "Baena", "province": "Córdoba"},
                 gold=dict(GOLD), tags=t)
            for i, t in tags.items()
        ],
    )  # fmt: skip
    return str(path)


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ([], ["a", "c"]),  # sin --split, desarrollo
        (["--ids", "c,b,n,zz,a"], ["c", "a"]),
        (["--split", "dev", "--ids", "b,a"], ["a"]),
        (["--split", "test"], ["b"]),
        (["--split", "test", "--ids", "a,b"], ["b"]),
    ],
)
def test_run_solo_gasta_el_test_si_se_pide(tmp_path, args, expected):
    out = tmp_path / "runs"
    main(["run", "--cases", _dev_y_test(tmp_path), "--systems", "null", "--out", str(out), *args])
    (results,) = out.glob("*/results.jsonl")
    rows = results.read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["case_id"] for x in rows] == expected


@pytest.mark.parametrize(
    ("command", "module", "function"),
    [
        (["etapas"], "stages", "run_stages"),
        (["pruebas"], "evidence_eval", "run_evidence"),
        (["pistas", "--fichas", "x"], "clues_eval", "run_clues"),
    ],
)
def test_ids_no_se_salta_el_split(tmp_path, monkeypatch, caplog, command, module, function):
    class Stop(Exception):
        pass

    seen = []

    def fake(cases, *a, **k):
        seen.extend(c.id for c in cases)
        raise Stop

    monkeypatch.setattr(importlib.import_module(f"solar_agent.bench.{module}"), function, fake)
    path = _dev_y_test(tmp_path)
    with pytest.raises(Stop):
        main([*command, "--cases", path, "--ids", "b,a,zz"])
    assert seen == ["a"]
    (aviso,) = [r.getMessage() for r in caplog.records if r.name == "solar_agent.bench"]
    assert aviso.endswith(": b, zz")  # dice cuáles deja fuera
    # Si no queda ninguno, no se sigue adelante (ni se gasta nada).
    for ids in ("b", ","):
        with pytest.raises(SystemExit):
            main([*command, "--cases", path, "--ids", ids])
    assert seen == ["a"]
