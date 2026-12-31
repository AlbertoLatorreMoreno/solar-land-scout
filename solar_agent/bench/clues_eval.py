"""Medida del agente de pistas (:mod:`solar_agent.agents.clues`) en desarrollo.

Parte de las fichas que hacen las reglas (``solar-bench pruebas``) y lanza el
agente **solo en los lotes que esas reglas no resuelven**, como en producción.
Con sus pistas se rehacen las fichas y se comparan las dos decisiones, siempre
con pesos ajustados sin el municipio del lote. Las respuestas se guardan según
llegan: si se corta (límite de la suscripción), ``--desde`` sigue donde estaba.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

from .. import evidence as ev
from ..agents import AgentError, Listing
from ..agents.clues import municipality_names, propose_hints
from ..listing_signals import PlanNumbers
from . import evidence_eval as ee

log = logging.getLogger(__name__)


def load_hints(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]
    return {r["case_id"]: {**r, "hints": as_hints(r["hints"])} for r in rows}


def as_hints(d: dict) -> ev.Hints:
    return ev.Hints(
        set(d["ways"]),
        set(d["places"]),
        d["near"],
        [tuple(x) for x in d["direct"]],
        d["refs"],
        [PlanNumbers(**p) for p in d.get("plans", [])],
        d.get("weak", []),
    )


def ask_agent(cases, cfg: dict, path: Path, *, workers: int = 3, runner=None) -> dict[str, dict]:
    """Pistas del agente por lote, guardadas en ``path``. Para si se agota la suscripción."""
    done = load_hints(path)
    lock, stop = threading.Lock(), threading.Event()

    def one(case):
        inp = case.input
        names = municipality_names(cfg, inp["municipality"], inp["province"])
        if stop.is_set() or not names:
            return
        listing = Listing(inp["text"], inp["municipality"], inp["province"])
        try:
            out = propose_hints(listing, cfg, names, runner=runner)
        except AgentError as e:
            log.warning("%s: %s (%s)", case.id, e.kind, e)
            if e.kind in ("usage_limit", "auth", "not_installed"):
                stop.set()
            return
        out.pop("_usage")
        h = asdict(out["hints"])
        h.update(ways=sorted(h["ways"]), places=sorted(h["places"]))
        row = {"case_id": case.id, **out, "hints": h}
        with lock, open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(one, [c for c in cases if c.id not in done]))
    return load_hints(path)


def outcome(rows: list[dict], accept_p: float = ev.ACCEPT_P) -> dict:
    acc = [r for r in rows if r["p"] >= accept_p]
    amb = [r for r in rows if 0 < r["p"] < accept_p]
    return {
        "lotes": len(rows),
        "acertada": sum(r["hit"] for r in acc),
        "equivocada": sum(not r["hit"] for r in acc),
        "top3": sum(bool(r["rank"]) and r["rank"] <= 3 for r in amb),
        "ambigua_fuera": sum(not (r["rank"] and r["rank"] <= 3) for r in amb),
        "sin_pistas": sum(not r["p"] for r in rows),
    }


def comparison_md(before: list[dict], after: list[dict], answers: dict[str, dict]) -> str:
    a, b = outcome(before), outcome(after)
    names = {
        "acertada": "Aceptada y correcta",
        "equivocada": "Aceptada y equivocada",
        "top3": "Ambigua, correcta en el top 3",
        "ambigua_fuera": "Ambigua, correcta fuera",
        "sin_pistas": "Sin pistas",
    }
    lines = [f"{a['lotes']} lotes; agente en {len(answers)}.", ""]
    lines += ["| Resultado | Reglas | Reglas + agente de pistas |", "|---|---|---|"]
    lines += [f"| {label} | {a[k]} | {b[k]} |" for k, label in names.items()]
    if answers:
        n = len(answers)
        total = {
            k: sum(x["usage"][k] for x in answers.values())
            for k in ("turns", "input_tokens", "output_tokens", "cost_usd", "agent_time_s")
        }
        lines += [
            "",
            f"Por ejecución: {total['turns'] / n:.1f} turnos, {total['input_tokens'] / n:,.0f} "
            f"tokens de entrada, {total['output_tokens'] / n:,.0f} de salida, "
            f"{total['agent_time_s'] / n:.0f} s, {total['cost_usd'] / n:.4f} USD nocionales.",
            f"Pistas aceptadas: {sum(len(x['accepted']) for x in answers.values())}; "
            f"rechazadas por la comprobación: {sum(len(x['rejected']) for x in answers.values())}.",
        ]
    old = {r["case_id"]: r for r in before}
    lines += ["", "| Lote | Antes (p, puesto) | Después (p, puesto) |", "|---|---|---|"]
    for r in after:
        o = old[r["case_id"]]
        if (o["rank"], round(o["p"], 2)) != (r["rank"], round(r["p"], 2)):
            lines.append(
                f"| {r['case_id']} | {o['p']:.2f}, {o['rank'] or '—'} "
                f"| {r['p']:.2f}, {r['rank'] or '—'} |"
            )
    return "\n".join(lines)


def run_clues(cases, cfg: dict, base: str | Path, out_dir: str | Path, *, reuse=None,
              limit: int | None = None, workers: int = 3, runner=None) -> Path:  # fmt: skip
    """Lanza el agente donde las reglas no bastan y compara. Devuelve la carpeta."""
    recs = ee.load_dossiers(Path(base) / "fichas.jsonl")
    ids = {r["case_id"] for r in recs}
    cases = [c for c in cases if c.id in ids]
    before = ee.cross_validate(recs)
    run_dir = Path(reuse or Path(out_dir) / time.strftime("%Y%m%d-%H%M%S"))
    run_dir.mkdir(parents=True, exist_ok=True)
    open_ids = {r["case_id"] for r in before if r["p"] < ev.ACCEPT_P}
    todo = [c for c in cases if c.id in open_ids]
    answers = ask_agent(todo[:limit], cfg, run_dir / "pistas.jsonl", workers=workers, runner=runner)
    hints = {i: a["hints"] for i, a in answers.items() if a["hints"]}
    # Solo cambian los lotes con pistas nuevas; los demás conservan su ficha.
    changed = [c for c in cases if c.id in hints]
    new = ee.build_dossiers(changed, cfg, hints=hints) if changed else []
    ee.complete(new, changed, cfg, hints)
    fresh = {r["case_id"]: r for r in new}
    merged = [fresh.get(r["case_id"], r) for r in recs]
    ee.save_dossiers(merged, run_dir / "fichas.jsonl")
    after = ee.cross_validate(merged, train=recs)
    with open(run_dir / "decisiones.jsonl", "w", encoding="utf-8") as f:
        f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in after)
    md = comparison_md(before, after, answers)
    (run_dir / "resumen.md").write_text(md, encoding="utf-8")
    return run_dir
