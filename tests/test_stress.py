"""Prueba de esfuerzo del localizador (todo inventado: sin red ni datos reales)."""

from __future__ import annotations

import json
import random

import pytest
from test_evidence import GOLD, WEIGHTS, _details, _muni

from solar_agent import evidence as ev
from solar_agent import verification as ver
from solar_agent.bench import cli, stress
from solar_agent.bench.dataset import Case, save_cases

TEXT = "RUSTICA: TIERRA DE OLIVAR AL SITIO DE LOS POZUELOS. SUPERFICIE: 50 AREAS."


def _case(i: int = 1, town: str = "BOLLULLOS DE LA MITACION", text: str = TEXT) -> Case:
    return Case(
        id=f"LOTE-{i}",
        url="",
        input={"text": text, "municipality": town, "province": "Sevilla"},
        gold={"is_rustic": True, "ref_catastral": GOLD},
        tags={"split": "dev"},
    )


@pytest.fixture
def mundo(cfg, monkeypatch):
    """Un solo municipio: el de la parcela buena y 40 vecinas de otro tamaño."""
    muni = _muni()
    cfg["verifier"]["evidence"] = True
    monkeypatch.setattr(stress, "find_municipality", lambda cfg, p, m: "41016" if m else None)
    monkeypatch.setattr(stress, "municipality_parcels", lambda cfg, code: muni)
    monkeypatch.setattr(ev, "resolve_municipality", lambda cfg, p, m: ("41016", m))
    monkeypatch.setattr(ev, "municipality_parcels", lambda cfg, code: muni)
    monkeypatch.setattr(ev, "default_weights", lambda: WEIGHTS)
    monkeypatch.setattr(ev, "cadastral_ref_details", _details)
    monkeypatch.setattr(ver, "_cascade", lambda parcel, cfg: None)
    here = [{"nombre": "Los Pozuelos", "lat": 37.0, "lon": -5.0}]
    monkeypatch.setattr(ev, "nga_search", lambda cfg, name, m: here)
    monkeypatch.setattr(ev, "nominatim_candidates", lambda cfg, q, limit=5: [])
    monkeypatch.setattr(
        stress,
        "validate_location",
        lambda ref, municipality, **k: {"ok": municipality != "OTRO", "ref": ref},
    )
    return muni


def _run(scenario: str, cfg: dict, town: str = "BOLLULLOS", **kw) -> dict:
    return stress.run_trial(stress.Trial(scenario, _case(), town, "Sevilla", **kw), cfg)


def test_cada_escenario_dice_que_se_acepta(cfg, mundo, monkeypatch):
    assert _run("otra_superficie", cfg, area_m2=5000.0)["outcome"] == "bien"  # nada cambiado
    # Sin la buena no queda ninguna de ese tamaño; después vuelve a su sitio.
    before = set(mundo.touching(GOLD))
    assert _run("sin_verdad", cfg)["outcome"] == "nada"
    assert GOLD in mundo.parcels and set(mundo.touching(GOLD)) == before
    # Lo que se acepta y no es la buena es un error, salvo que lo pare la comprobación final.
    monkeypatch.setattr(
        stress, "_by_rules", lambda p, cfg: ({}, {"method": "pruebas", "ref_catastral": "OTRA"})
    )
    assert _run("sin_verdad", cfg)["outcome"] == "mal"
    assert _run("otro_municipio", cfg)["outcome"] == "mal"
    assert _run("otro_municipio", cfg, "OTRO")["outcome"] == "nada"


def test_sin_mapa_no_cuenta_como_ensayo(cfg, mundo):
    row = _run("sin_verdad", cfg, town="")
    assert row["outcome"] == "sin_mapa"
    assert "1 ensayos sin hacer" in stress.stress_md([row])


def test_quitar_una_parcela_y_devolverla_aunque_falle():
    muni = _muni()
    near = next(iter(muni.touching(GOLD)))
    with pytest.raises(RuntimeError), stress.without(muni, GOLD):
        assert GOLD not in muni.parcels and GOLD not in muni.touching(near)
        raise RuntimeError
    assert GOLD in muni.touching(near)


def test_la_superficie_falsa_no_se_parece_a_la_buena():
    rng = random.Random(1)
    for area in (50_000.0, 43_217.0):
        fakes = [stress.false_area(area, rng) for _ in range(200)]
        assert all(0.49 < x / area < 2.01 and abs(x / area - 1) > 0.1 for x in fakes)
        assert min(fakes) < area < max(fakes)
        assert all(x % 100 == 0 for x in fakes) == (area % 100 == 0)


def test_el_sorteo_se_repite_y_no_usa_el_municipio_propio():
    cases = [_case(1), _case(2, "CABRA"), _case(3, "OSUNA", text="Olivar sin más datos.")]
    trials = stress.plan(cases, 2, seed=1)
    assert trials == stress.plan(cases, 2, seed=1) != stress.plan(cases, 2, seed=2)
    kinds = [t.scenario for t in trials]
    assert kinds.count("sin_verdad") == 3 and kinds.count("otro_municipio") == 6
    assert kinds.count("otra_superficie") == 4  # el tercero no dice lo que mide
    for t in trials:
        same = t.municipality == t.case.input["municipality"]
        assert same == (t.scenario != "otro_municipio")


def test_la_tasa_y_su_intervalo_son_por_lote():
    """Diez errores en un lote de veinte no son lo mismo que diez lotes con un error."""
    row = {"scenario": "otro_municipio", "cites": False}
    rows = [{**row, "case_id": "1", "outcome": "mal"} for _ in range(10)]
    rows += [{**row, "case_id": str(i), "outcome": "nada"} for i in range(2, 21)]
    line = stress.stress_md(rows).splitlines()[2]
    assert line.startswith("| otro_municipio | no | 20 | 29 | 10 | 1 | 5.0 % (0.9–23.6 %)")


def test_la_orden_guarda_los_ensayos_y_el_resumen(tmp_path, monkeypatch, capsys):
    cases = tmp_path / "cases.jsonl"
    save_cases(cases, [_case(1), _case(2, "CABRA")])
    monkeypatch.setattr(
        stress,
        "run_trial",
        lambda t, cfg: {
            "case_id": t.case.id,
            "scenario": t.scenario,
            "cites": False,
            "outcome": "nada",
            "unanswered": True,
        },
    )
    args = ["esfuerzo", "--cases", str(cases), "--ensayos", "1", "--out", str(tmp_path / "out")]
    assert cli.main(args) == 0
    (run_dir,) = (tmp_path / "out").iterdir()
    rows = [json.loads(x) for x in (run_dir / "ensayos.jsonl").read_text().splitlines()]
    assert len(rows) == 6
    shown = capsys.readouterr().out
    assert "| sin_verdad | no | 2 | 2 | 0 | 0 |" in shown and "INCOMPLETO" in shown
