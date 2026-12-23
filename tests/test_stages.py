"""Métricas por etapa del verificador (todo simulado: sin red)."""

from __future__ import annotations

import json

from test_catastro_atom import GML

from solar_agent import evidence
from solar_agent.bench import stages
from solar_agent.bench.dataset import Case
from solar_agent.geo import catastro_atom as atom

TEXT = (
    "RUSTICA: SUERTE DE TIERRA AL SITIO DE LOS POZUELOS. SUPERFICIE: 50 AREAS. LINDA: "
    "NORTE, FINCA DE [PERSONA] ESTE, CAMINO DE LOS POZUELOS."
)


def _case():
    return Case(
        id="LOTE-1",
        url="",
        input={"text": TEXT, "municipality": "BOLLULLOS DE LA MITACION", "province": "Sevilla"},
        gold={"is_rustic": True, "ref_catastral": "41016A00400056"},
        tags={"split": "dev"},
    )


def _fakes(monkeypatch):
    zone, parcels = atom.parse_gml(GML)
    muni = atom.Municipality("41016", zone, parcels)
    monkeypatch.setattr(stages, "find_municipality", lambda cfg, p, m: "41016")
    monkeypatch.setattr(stages, "municipality_parcels", lambda cfg, code: muni)
    monkeypatch.setattr(
        evidence,
        "nga_search",
        lambda cfg, name, m: [{"nombre": "Los Pozuelos", "lat": 37.0003, "lon": -4.9995}],
    )
    monkeypatch.setattr(evidence, "nominatim_candidates", lambda cfg, q, limit=5: [])
    monkeypatch.setattr(
        stages, "cadastral_ref_details", lambda ref, cfg: {"paraje": "LOS POZUELOS"}
    )


def test_etapas_de_un_lote(cfg, monkeypatch):
    _fakes(monkeypatch)
    rec = stages.stage_record(_case(), cfg)
    assert rec["toponimos"] == ["POZUELOS"]
    assert rec["paraje_en_texto"] and rec["paraje_en_pistas"]
    assert rec["reglas_linderos"] == 1  # el camino al este (la finca de una persona no cuenta)
    assert rec["dist_nga_m"] < 100 and rec["dist_osm_m"] is None
    assert rec["correcta_en_zona"] and rec["correcta_en_zona_sup"]
    assert rec["correcta_cumple_linderos"] and rec["correcta_en_linderos"]
    assert rec["correcta_cumple_linderos_laxo"] and rec["cand_linderos_laxo"] == 1
    assert rec["cand_zona_sup"] == 1
    # Con más tolerancia entra la vecina del norte (+40 %), pero no linda con el camino.
    loose = stages.stage_record(_case(), cfg, tol=0.5)
    assert loose["cand_zona_sup"] == 2 and loose["cand_linderos"] == 1


def test_ejecucion_y_resumen(cfg, monkeypatch, tmp_path):
    _fakes(monkeypatch)
    run_dir = stages.run_stages([_case()], cfg, tmp_path)
    rows = [
        json.loads(x) for x in (run_dir / "etapas.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert rows[0]["case_id"] == "LOTE-1"
    md = (run_dir / "resumen.md").read_text(encoding="utf-8")
    assert "1/1 (100 %)" in md and "Candidatas" in md
