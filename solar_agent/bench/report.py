"""Agregados del benchmark: parcela acertada, equivocada y sin respuesta, con
intervalos; tokens, turnos, tiempo y coste nocional.

La tabla responde a la pregunta real —¿cuántas parcelas encuentra, cuántas
veces se equivoca y cuánto le cuesta?— y no solo a «quién acierta más». Las
diferencias menores que el intervalo de confianza no son diferencias.
"""

from __future__ import annotations

import json
import math
import random
import statistics
from collections import defaultdict
from pathlib import Path

from .runner import architecture


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def bootstrap_ci(values: list[float], iters: int = 2000, seed: int = 0) -> tuple[float, float]:
    """IC 95 % de la media por remuestreo de casos."""
    if not values:
        return (math.nan, math.nan)
    rng = random.Random(seed)
    n = len(values)
    means = sorted(sum(rng.choice(values) for _ in range(n)) / n for _ in range(iters))
    return means[int(0.025 * iters)], means[int(0.975 * iters) - 1]


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (math.nan, math.nan)
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, c - h), min(1.0, c + h)


def _pct(values: list[float], q: float) -> float:
    if not values:
        return math.nan
    s = sorted(values)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


def summarize(run_dir: str | Path) -> dict:
    run_dir = Path(run_dir)
    rows = read_jsonl(run_dir / "results.jsonl")
    errors = read_jsonl(run_dir / "errors.jsonl")
    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    by_sys: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_sys[r["system"]].append(r)
    err_by_sys: dict[str, list[dict]] = defaultdict(list)
    for e in errors:
        err_by_sys[e["system"]].append(e)

    systems = []
    names = meta.get("system_names") or list(dict.fromkeys([*by_sys, *err_by_sys]))
    for name in names:
        rs = by_sys.get(name, [])
        if not rs and not err_by_sys.get(name):
            continue
        systems.append(_summarize_system(name, rs, err_by_sys.get(name, [])))
    return {"meta": meta, "systems": systems, "slices": _slices(by_sys)}


def _share(items: list, value) -> float:
    return items.count(value) / len(items) if items else math.nan


def _summarize_system(name: str, rs: list[dict], errs: list[dict]) -> dict:
    graded = [r for r in rs if r["grades"].get("locate")]
    loc = [r["grades"]["locate"] for r in graded]
    k, n_loc = loc.count("correct"), len(loc)
    reps = max((r["rep"] for r in rs), default=0) + 1
    pass_k = None
    if reps > 1:
        full = defaultdict(list)
        for r in graded:
            full[r["case_id"]].append(r["grades"]["locate"] == "correct")
        done = [all(v) for v in full.values() if len(v) == reps]
        pass_k = statistics.mean(done) if done else None

    n = len(rs) or 1
    agent_rows = [r for r in rs if r.get("agent_runs")]
    na = len(agent_rows) or 1
    lat = [r["latency_s"] for r in rs]
    return {
        "system": name,
        "architecture": architecture(name),
        "runs": len(rs),
        "cases": len({r["case_id"] for r in rs}),
        "found": k / n_loc if n_loc else math.nan,
        "found_ci": list(wilson(k, n_loc)),
        "wrong": _share(loc, "wrong"),
        "abstain": _share(loc, "abstain"),
        # De las que no responde, las que deja entre sus tres candidatas.
        "review": sum(bool(r["grades"].get("review")) for r in graded) / n_loc
        if n_loc
        else math.nan,
        "graded": n_loc,
        # Consumo por anuncio (todas las filas) y por ejecución del agente.
        "agent_share": len(agent_rows) / n,
        "turns_per_agent_run": sum(r.get("turns", 0) for r in agent_rows) / na,
        "input_tokens": sum(r.get("input_tokens", 0) for r in rs) / n,
        "output_tokens": sum(r.get("output_tokens", 0) for r in rs) / n,
        "cost_per_100": 100 * sum(r.get("cost_usd", 0.0) for r in rs) / n,
        "tool_calls": sum(r.get("tool_calls", 0) for r in rs) / n,
        "latency_p50": _pct(lat, 0.5),
        "latency_p95": _pct(lat, 0.95),
        "agent_latency_p50": _pct([r["latency_s"] for r in agent_rows], 0.5),
        "status": dict(_count(r["status"] for r in rs)),
        "errors": dict(_count(e["kind"] for e in errs)),
        "reps": reps,
        "pass_k": pass_k,
    }


def _count(items) -> dict:
    out: dict = defaultdict(int)
    for it in items:
        out[it] += 1
    return out


def _slices(by_sys: dict[str, list[dict]]) -> dict:
    """Parcela acertada según las pistas que trae el texto (``tags.difficulty``)."""
    out: dict = {}
    for name, rs in by_sys.items():
        d: dict = defaultdict(list)
        for r in rs:
            if r["grades"].get("locate"):
                d[r["tags"].get("difficulty", "?")].append(r["grades"]["locate"] == "correct")
        out[name] = {k: {"acc": sum(v) / len(v), "n": len(v)} for k, v in d.items()}
    return out


# ── Salida ───────────────────────────────────────────────────────────


def _f(x: float | None, pct: bool = True, nd: int = 0) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "—"
    return f"{100 * x:.{nd}f} %" if pct else f"{x:.{nd}f}"


def leaderboard_md(summary: dict) -> str:
    meta = summary["meta"]
    lines = [
        f"Run `{meta['run_id']}` · split: {meta.get('split', '?')} · {meta['cases']} rustic "
        f"lots · reps: {meta['reps']} · agent runs: {meta.get('agent_runs', 0)} · notional "
        f"cost: {meta.get('notional_cost_usd', 0):.4f} USD (paid by subscription, not by API)",
        "",
        "| System | Parcel found (95 % CI) | Wrong parcel | No answer | …of which in the top 3 | Agent used | "
        "Turns / agent run | Tokens in / out per lot | p50 time per lot | "
        "Notional cost / 100 lots | Errors |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in summary["systems"]:
        lo, hi = s["found_ci"]
        errs = sum(s["errors"].values())
        lines.append(
            f"| `{s['system']}` | **{_f(s['found'])}** ({_f(lo)}–{_f(hi)}) | "
            f"{_f(s['wrong'])} | {_f(s['abstain'])} | {_f(s['review'])} | {_f(s['agent_share'])} | "
            f"{_f(s['turns_per_agent_run'], pct=False, nd=1) if s['agent_share'] else '—'} | "
            f"{s['input_tokens']:.0f} / {s['output_tokens']:.0f} | "
            f"{_f(s['latency_p50'], pct=False, nd=1)} s | ${s['cost_per_100']:.2f} | {errs} |"
        )
    lines += [
        "",
        "A wrong parcel is worse than no answer: the screening would run on someone else's land. "
        "`agente:*` runs the free deterministic cascade first and calls Claude Code only when "
        "the cascade has no answer; its answer counts only if it passes the deterministic "
        "check (the reference exists, the municipality matches, the area is within ±25 %).",
    ]
    return "\n".join(lines)


def write_report(run_dir: str | Path) -> dict:
    run_dir = Path(run_dir)
    summary = summarize(run_dir)
    (run_dir / "summary.json").write_text(
        json.dumps(clean_nan(summary), indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (run_dir / "leaderboard.md").write_text(leaderboard_md(summary) + "\n", encoding="utf-8")
    return summary


def clean_nan(obj):
    """NaN → None, para que el JSON sea válido."""
    if isinstance(obj, float) and math.isnan(obj):
        return None
    if isinstance(obj, dict):
        return {k: clean_nan(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean_nan(v) for v in obj]
    return obj
