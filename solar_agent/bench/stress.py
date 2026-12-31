"""Prueba de esfuerzo: ¿qué acepta el localizador cuando no debería aceptar nada?

Medir aciertos no dice cuánto se equivoca cuando falta la respuesta. Aquí se estropea a
propósito el dato que lo sitúa y se cuenta cuántas veces da por buena otra parcela:

* ``sin_verdad``: la parcela buena se quita del mapa del municipio.
* ``otro_municipio``: el texto se busca en el municipio de otro lote.
* ``otra_superficie``: el anuncio da una falsa, entre un 12 % más y el doble, o al revés. La
  buena sigue en el mapa, y acertarla no cuenta como error.

Cada ensayo pasa por las reglas de ``--verificar`` sin agente y por la comprobación final de
:func:`..verification.validate_location`. Los ensayos de un lote se parecen entre sí, así que
los intervalos se calculan por lotes y no por ensayos.
"""

from __future__ import annotations

import json
import math
import random
import time
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from ..geo.catastro_atom import Municipality, find_municipality, municipality_parcels
from ..geo.geolocate import service_failures
from ..models import Parcel
from ..textparse import polygon_parcel_from_text, refs_from_text, surface_m2_from_text
from ..verification import _by_rules, listing_province, validate_location
from .dataset import Case
from .report import wilson

SCENARIOS = ("sin_verdad", "otro_municipio", "otra_superficie")
CHANGE = (0.11, math.log(2))  # logaritmo del cociente entre la superficie falsa y la del anuncio


@dataclass
class Trial:
    """Un lote con un dato estropeado."""

    scenario: str
    case: Case
    municipality: str
    province: str
    area_m2: float | None = None  # None: la que diga el texto


@contextmanager
def without(muni: Municipality, ref: str):
    """El municipio sin una de sus parcelas mientras dura el bloque."""
    parcel = muni.parcels.pop(ref)
    cells = [cell for cell in muni.grid.values() if ref in cell]
    for cell in cells:
        cell.discard(ref)
    try:
        yield
    finally:
        muni.parcels[ref] = parcel
        for cell in cells:
            cell.add(ref)


def false_area(area_m2: float, rng: random.Random) -> float:
    """Otra superficie, tan redonda como la que sustituye."""
    out = area_m2 * math.exp(rng.choice((-1, 1)) * rng.uniform(*CHANGE))
    return round(out, -2) if round(area_m2) % 100 == 0 else float(round(out))


def plan(cases: list[Case], n: int, seed: int) -> list[Trial]:
    """Los ensayos de cada lote, siempre los mismos para una semilla."""
    towns = sorted({(c.input["municipality"], c.input["province"]) for c in cases})
    out = []
    for c in cases:
        rng = random.Random(f"{seed}/{c.id}")
        own = (c.input["municipality"], c.input["province"])
        out.append(Trial("sin_verdad", c, *own))
        others = [t for t in towns if t[0] != own[0]]
        out += [Trial("otro_municipio", c, *t) for t in rng.sample(others, min(n, len(others)))]
        if area := surface_m2_from_text(c.input["text"]):
            out += [Trial("otra_superficie", c, *own, false_area(area, rng)) for _ in range(n)]
    return sorted(out, key=lambda t: (t.province, t.municipality))  # cada mapa se carga una vez


def accepted(parcel: Parcel, cfg: dict) -> list[str]:
    """Las parcelas que ``--verificar`` daría por buenas sin el agente."""
    found = _by_rules(parcel, cfg)[1]
    if not found:
        return []
    province, origin = listing_province(parcel, cfg)
    val = validate_location(
        found["ref_catastral"],
        municipality=parcel.municipality,
        surface_m2=parcel.size_m2,
        cfg=cfg,
        area_check=found["method"] != "pruebas",
        province=province if origin == "anuncio" else "",
    )
    return (found.get("parcels") or [val["ref"]]) if val["ok"] else []


def run_trial(trial: Trial, cfg: dict) -> dict:
    """Una fila con lo que se acepta: ``bien``, ``mal``, ``nada`` o ``sin_mapa``."""
    text, gold = trial.case.input["text"], trial.case.gold["ref_catastral"]
    row = {
        "case_id": trial.case.id,
        "scenario": trial.scenario,
        "municipality": trial.municipality,
        "area_m2": trial.area_m2,
        "cites": bool(refs_from_text(text) or polygon_parcel_from_text(text)),
        "refs": [],
    }
    code = find_municipality(cfg, trial.province, trial.municipality)
    muni = municipality_parcels(cfg, code) if code else None
    if muni is None or (trial.scenario != "otro_municipio" and gold not in muni.parcels):
        return {**row, "outcome": "sin_mapa"}
    parcel = Parcel(
        id=trial.case.id,
        title="",
        lat=None,
        lon=None,
        size_m2=trial.area_m2 or surface_m2_from_text(text),  # como las subastas de la web
        municipality=trial.municipality,
        province=trial.province,
        description=text,
    )
    before = service_failures()
    if trial.scenario == "sin_verdad":
        with without(muni, gold):
            refs = accepted(parcel, cfg)
    else:
        refs = accepted(parcel, cfg)
    outcome = "nada" if not refs else "bien" if refs == [gold] else "mal"
    unanswered = service_failures() > before
    return {**row, "refs": refs, "outcome": outcome, "unanswered": unanswered}


def stress_md(rows: list[dict]) -> str:
    """Tabla por escenario. La tasa es la media de las de cada lote, y su intervalo, el de
    Wilson con tantos casos como lotes: como si todos los ensayos de un lote fueran uno."""
    lines = [
        "| Escenario | El texto cita su parcela | Lotes | Ensayos | Acepta otra parcela "
        "| Lotes con alguna | Tasa por lote (IC 95 %) |",
        "|---|---|---|---|---|---|---|",
    ]
    done = [r for r in rows if r["outcome"] != "sin_mapa"]
    for scenario in SCENARIOS:
        for cites in (True, False):
            lots = defaultdict(list)
            for r in done:
                if (r["scenario"], r["cites"]) == (scenario, cites):
                    lots[r["case_id"]].append(r["outcome"] == "mal")
            if not lots:
                continue
            rate = sum(sum(x) / len(x) for x in lots.values())
            lo, hi = wilson(rate, len(lots))
            lines.append(
                f"| {scenario} | {'sí' if cites else 'no'} | {len(lots)} "
                f"| {sum(map(len, lots.values()))} | {sum(map(sum, lots.values()))} "
                f"| {sum(map(any, lots.values()))} "
                f"| {100 * rate / len(lots):.1f} % ({100 * lo:.1f}–{100 * hi:.1f} %) |"
            )
    if left := len(rows) - len(done):
        lines += ["", f"{left} ensayos sin hacer: falta el mapa del municipio o la parcela en él."]
    if lost := sum(r.get("unanswered", False) for r in done):
        lines += ["", f"**INCOMPLETO:** en {lost} ensayos el Catastro dejó algo sin contestar."]
    return "\n".join(lines)


def run_stress(cases: list[Case], cfg: dict, out_dir: str | Path, *, n: int = 5, seed: int = 7):
    """Hace los ensayos y guarda uno por línea y el resumen. Devuelve la carpeta."""
    run_dir = Path(out_dir) / time.strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    with open(run_dir / "ensayos.jsonl", "w", encoding="utf-8") as f:
        for trial in plan(cases, n, seed):
            rows.append(run_trial(trial, cfg))
            f.write(json.dumps(rows[-1], ensure_ascii=False) + "\n")
    (run_dir / "resumen.md").write_text(stress_md(rows), encoding="utf-8")
    return run_dir
