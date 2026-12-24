"""Ejecuta sistemas sobre los casos y guarda una fila por (sistema, caso, repetición).

La tarea es **localizar la parcela**: a partir del texto anonimizado, el
municipio y la provincia de un lote del BOE, devolver su referencia catastral.
La respuesta correcta (la referencia estructurada del lote, validada en el
Catastro) nunca se enseña a los sistemas.

Reglas de higiene del benchmark (ver ``docs/BENCHMARK.md``):

* Cada respuesta es **acertada**, **equivocada** (otra parcela: peor que no
  responder, porque se cribaría un terreno ajeno) o **sin respuesta**.
* Los fallos de **infraestructura** (Claude Code no instalado o sin sesión,
  tiempo agotado, un error del propio arnés) van a ``errors.jsonl`` y **no**
  puntúan como fallo del sistema.
* Tokens, turnos, tiempo y coste nocional salen del JSON de ``claude -p``.
* Se guarda la traza de cada caso (herramientas, evidencias, salida).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..agents import AgentError, ParcelFacts, Trace
from ..agents.extract import RulesV1, RulesV2
from ..geo.geolocate import normalize_ref
from .dataset import Case

log = logging.getLogger(__name__)

ARCHITECTURE = {
    "null": "referencia",
    "oracle": "referencia",
    "rules": "reglas",
    "rules+catastro": "reglas",
    "pruebas": "reglas",
    "pistas": "reglas + agente",
    "agente": "agente",
}


class NullSystem:
    """No responde nada: suelo del benchmark (todo lo que puntúe es error del arnés)."""

    name = "null"
    uses_agent = False

    def run(self, listing, cfg):
        return ParcelFacts(), Trace()


class OracleSystem:
    """Devuelve la respuesta correcta: si no saca el 100 %, el arnés está mal."""

    name = "oracle"
    uses_agent = False

    def run_case(self, case: Case, cfg: dict):
        g = case.gold
        return ParcelFacts(ref_catastral=g.get("ref_catastral")), Trace()


class EvidenceSystem:
    """Ficha de pruebas con los pesos guardados; si es ambigua, deja las tres mejores.

    Los pesos salen de ``dev``: aquí solo vale medirla en ``test``. En ``dev``,
    ``solar-bench pruebas`` la mide con validación cruzada.
    """

    name = "pruebas"
    uses_agent = False

    def run(self, listing, cfg):
        from ..evidence import locate

        res = locate(
            listing.text, listing.municipality, listing.province, cfg, area_m2=listing.surface_m2
        )
        facts, trace = ParcelFacts(), Trace()
        refs = [r["ref"] for r in res["ranking"][:3]]
        if res["status"] == "aceptada":
            facts.ref_catastral = refs[0]
            facts.provenance["ref_catastral"] = "pruebas"
        else:
            facts.candidates = refs
        trace.steps.append({"type": "pruebas", "status": res["status"], "top": res["ranking"][:3]})
        return facts, trace


def make_system(spec: str, *, runner=None):
    """``rules``, ``rules+catastro``, ``agente:haiku``, ``agente:sonnet``, ``agente:opus``, ``pistas:haiku``…"""
    spec = spec.strip()
    fixed = {
        "null": NullSystem,
        "oracle": OracleSystem,
        "rules": RulesV1,
        "rules+catastro": RulesV2,
        "pruebas": EvidenceSystem,
    }
    if spec in fixed:
        return fixed[spec]()
    kind, _, model = spec.partition(":")
    if kind == "pistas":
        from ..agents.verifier import CluesSystem

        return CluesSystem(model or "haiku", runner=runner)
    if kind == "agente":
        from ..agents.verifier import AgentSystem

        return AgentSystem(model or "haiku", runner=runner)
    raise ValueError(f"Sistema desconocido: {spec!r}")


def architecture(system_name: str) -> str:
    return ARCHITECTURE.get(system_name.split(":")[0], "?")


def grade(facts: ParcelFacts, gold: dict) -> dict:
    """Acertada, equivocada o sin respuesta. Solo se puntúa si hay verdad."""
    if not gold.get("ref_catastral"):
        return {"locate": None, "score": None}
    pred, real = normalize_ref(facts.ref_catastral or ""), normalize_ref(gold["ref_catastral"])
    if not pred:
        review = real in [normalize_ref(r) for r in facts.candidates[:3]]
        return {"locate": "abstain", "score": 0, "review": review}
    ok = pred == real
    return {"locate": "correct" if ok else "wrong", "score": int(ok)}


def _run_one(system, case: Case, cfg: dict):
    if hasattr(system, "run_case"):
        return system.run_case(case, cfg)
    return system.run(case.listing, cfg)


def run_benchmark(
    cases: list[Case],
    specs: list[str],
    cfg: dict,
    out_dir: str | Path,
    *,
    reps: int = 1,
    workers: int = 1,
    runner=None,
    run_id: str | None = None,
) -> Path:
    """Ejecuta cada sistema sobre cada caso. Devuelve la carpeta de la ejecución."""
    run_id = run_id or time.strftime("%Y%m%d-%H%M%S")
    run_dir = Path(out_dir) / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    lock = threading.Lock()
    files = {
        name: open(run_dir / f"{name}.jsonl", "a", encoding="utf-8")
        for name in ("results", "errors", "traces")
    }
    splits = sorted({c.tags.get("split", "?") for c in cases})
    meta = {
        "run_id": run_id,
        "started": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "task": "locate",
        "cases": len(cases),
        "split": "+".join(splits),
        "systems": specs,
        "reps": reps,
    }
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    totals = {"cost_usd": 0.0, "agent_runs": 0}

    def write(kind: str, row: dict) -> None:
        with lock:
            files[kind].write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            files[kind].flush()

    try:
        meta["system_names"] = []
        for spec in specs:
            system = make_system(spec, runner=runner)
            meta["system_names"].append(system.name)
            n_reps = reps if system.uses_agent else 1
            jobs = [(case, rep) for rep in range(n_reps) for case in cases]
            log.info("▶ %s: %d ejecuciones", system.name, len(jobs))

            def one(job, system=system):
                case, rep = job
                base = {"system": system.name, "case_id": case.id, "rep": rep}
                t0 = time.perf_counter()
                try:
                    facts, trace = _run_one(system, case, cfg)
                except AgentError as e:
                    write("errors", {**base, "kind": e.kind, "error": str(e)[:500]})
                    return
                except Exception as e:  # noqa: BLE001  (fallo del arnés o de una herramienta)
                    log.exception("Fallo en %s / %s", system.name, case.id)
                    write(
                        "errors",
                        {**base, "kind": "harness", "error": f"{type(e).__name__}: {e}"[:500]},
                    )
                    return
                latency = time.perf_counter() - t0
                with lock:
                    totals["cost_usd"] += trace.usage.cost_usd
                    totals["agent_runs"] += trace.usage.runs
                grades = grade(facts, case.gold)
                write(
                    "results",
                    {
                        "run_id": run_id,
                        **base,
                        "architecture": architecture(system.name),
                        "grades": grades,
                        "score": grades["score"],
                        "pred": facts.to_dict(),
                        "latency_s": round(latency, 3),
                        **trace.summary(),
                        "tags": case.tags,
                    },
                )
                write(
                    "traces",
                    {**base, "tool_calls": trace.tool_calls, "steps": trace.steps,
                     "error": trace.error},
                )  # fmt: skip
                if system.uses_agent:
                    g = grades["locate"]
                    log.info("  %s rep %d → %s (%s)", case.id, rep, g, trace.status)

            n_workers = workers if system.uses_agent else 1
            with ThreadPoolExecutor(max_workers=max(1, n_workers)) as ex:
                list(ex.map(one, jobs))
    finally:
        for f in files.values():
            f.close()
    meta["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    meta["notional_cost_usd"] = round(totals["cost_usd"], 6)
    meta["agent_runs"] = totals["agent_runs"]
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return run_dir
