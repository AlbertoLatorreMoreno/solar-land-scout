"""CLI del benchmark de localización: ``solar-bench build | run | report | etapas | pruebas | esfuerzo``.

Ejemplos::

    solar-bench build --per-province 15 --other 6
    solar-bench run --split dev                         # sistemas gratuitos
    solar-bench run --split dev --limit 10 --systems agente:haiku   # piloto
    solar-bench report bench_data/runs/<id> --publish
    solar-bench etapas --split dev                      # métricas por etapa, gratis
    solar-bench pruebas                                 # ficha de pruebas: ajuste y validación
    solar-bench esfuerzo                                # qué acepta cuando no debería
    solar-bench pistas --fichas bench_data/pruebas/<id>  # lo que añade el agente de pistas

Los sistemas ``agente:<modelo>`` ejecutan Claude Code (``claude -p``) con la
suscripción del usuario: no hay API de pago, pero sí consumo del plan. Empieza
siempre por un piloto pequeño en ``dev``; ``test`` se ejecuta una sola vez.
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import sys
from pathlib import Path

from ..cli import _force_utf8_io
from ..config import load_config
from .dataset import build_boe_dataset, describe, load_cases
from .report import leaderboard_md, write_report
from .runner import run_benchmark

DATA = Path("bench_data")
CASES = DATA / "cases.jsonl"
FREE_SYSTEMS = "null,oracle,rules,rules+catastro"
LEADERBOARD_START = "<!-- LEADERBOARD:START -->"
LEADERBOARD_END = "<!-- LEADERBOARD:END -->"

log = logging.getLogger("solar_agent.bench")


def _cfg(args) -> dict:
    cfg = load_config(getattr(args, "config", None))
    # Caché propia: las respuestas del Catastro y del BOE se graban la primera
    # vez y se reutilizan, así todos los sistemas ven el mismo mundo.
    cfg["apis"]["cache_dir"] = str(DATA / "cache")
    return cfg


def select_cases(cases, *, split="dev", all_classes=False, limit=None, seed=None, ids=None):
    """Lotes con verdad de localización; por defecto solo los rústicos de desarrollo.

    El producto solo criba suelo rústico (lo urbano se descarta con el
    Catastro), así que la tarea se mide sobre fincas rústicas. El test se mide
    una sola vez: solo entra con ``split="test"``, también si se dan ``ids``.
    """
    out = [c for c in cases if c.gold.get("ref_catastral") and c.tags.get("split") == split]
    if ids is not None:  # lotes concretos (p. ej. los de un piloto anterior), en ese orden
        by_id = {c.id: c for c in out}
        if left := [i for i in ids if i not in by_id]:
            log.warning(
                "--ids: quedan fuera %d lotes (no son del split «%s», no existen "
                "o no tienen referencia catastral): %s",
                len(left),
                split,
                ", ".join(left),
            )
        return [by_id[i] for i in ids if i in by_id]
    if not all_classes:
        out = [c for c in out if c.gold.get("is_rustic")]
    if seed is not None:  # muestra aleatoria reproducible (el fichero va por provincias)
        random.Random(seed).shuffle(out)
    return out[:limit] if limit else out


def _ids(spec: str | None) -> list[str] | None:
    """``--ids`` admite una lista separada por comas o la carpeta de una ejecución."""
    if not spec:
        return None
    path = Path(spec) / "results.jsonl"
    if path.exists():
        rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]
        return list(dict.fromkeys(r["case_id"] for r in rows))
    return [x.strip() for x in spec.split(",") if x.strip()]


def cmd_build(args) -> int:
    cfg = _cfg(args)
    provinces = args.provinces.split(",") if args.provinces else None
    cases = build_boe_dataset(
        cfg,
        args.out,
        per_province=args.per_province,
        other=args.other,
        provinces=provinces,
        seed=args.seed,
        pause=args.pause,
        require_ref=args.require_ref,
        append=args.append,
        split=args.split,
    )
    print(json.dumps(describe(cases), indent=2, ensure_ascii=False))
    print(
        f"\n{len(cases)} casos en {args.out} (con datos personales anonimizados; no se suben a git)"
    )
    return 0


def cmd_run(args) -> int:
    cases = select_cases(
        load_cases(args.cases),
        split=args.split,
        all_classes=args.todas,
        limit=args.limit,
        seed=args.semilla,
        ids=_ids(args.ids),
    )
    if not cases:
        sys.exit("No hay casos que cumplan el filtro.")
    specs = [s for s in args.systems.split(",") if s]
    if any(s.startswith("agente") for s in specs):
        print(
            f"Aviso: {len(cases)} lotes × {args.reps} rep. con el agente consumen la "
            "suscripción de Claude (sin coste por API)."
        )
    cfg = _cfg(args)
    if args.max_turns:
        cfg.setdefault("verifier", {})["max_turns"] = args.max_turns
    run_dir = run_benchmark(cases, specs, cfg, args.out, reps=args.reps, workers=args.workers)
    summary = write_report(run_dir)
    print("\n" + leaderboard_md(summary))
    print(f"\nResultados: {run_dir}")
    return 0


def cmd_pistas(args) -> int:
    from .clues_eval import run_clues

    cases = select_cases(load_cases(args.cases), split="dev", ids=_ids(args.ids))
    if not cases:
        sys.exit("No hay casos que cumplan el filtro.")
    print("Aviso: el agente consume la suscripción de Claude (sin coste por API).")
    cfg = _cfg(args)
    cfg["verifier"]["model"] = args.modelo
    run_dir = run_clues(
        cases, cfg, args.fichas, args.out, reuse=args.desde, limit=args.limit, workers=args.workers
    )
    print("\n" + (run_dir / "resumen.md").read_text(encoding="utf-8"))
    print(f"\nPistas y decisiones por lote: {run_dir}")
    return 0


def cmd_report(args) -> int:
    summary = write_report(args.run_dir)
    md = leaderboard_md(summary)
    print(md)
    if args.publish:
        publish(md)
    return 0


def cmd_etapas(args) -> int:
    from .stages import run_stages

    cases = select_cases(
        load_cases(args.cases), split=args.split, limit=args.limit, ids=_ids(args.ids)
    )
    if not cases:
        sys.exit("No hay casos que cumplan el filtro.")
    print(
        f"{len(cases)} lotes: pistas del texto → anclas (Nomenclátor de Andalucía"
        f"{'' if args.sin_osm else ' y OpenStreetMap'}) → candidatas (ATOM del Catastro). "
        "Sin agente: no consume la suscripción."
    )
    run_dir = run_stages(
        cases,
        _cfg(args),
        args.out,
        radius_m=args.radio,
        tol=args.tolerancia,
        use_osm=not args.sin_osm,
    )
    print("\n" + (run_dir / "resumen.md").read_text(encoding="utf-8"))
    print(f"\nResultados por lote: {run_dir / 'etapas.jsonl'}")
    return 0


def cmd_pruebas(args) -> int:
    from ..evidence import WEIGHTS_FILE
    from .evidence_eval import run_evidence

    cases = select_cases(load_cases(args.cases), split="dev", limit=args.limit, ids=_ids(args.ids))
    if not cases:
        sys.exit("No hay casos que cumplan el filtro.")
    run_dir, weights, missing = run_evidence(cases, _cfg(args), args.out, reuse=args.desde)
    print("\n" + (run_dir / "resumen.md").read_text(encoding="utf-8"))
    print(f"\nFichas y decisiones por lote: {run_dir}")
    if args.guardar and missing[0]:
        sys.exit("No se guardan los pesos: faltan fichas del Catastro (repite con --desde).")
    if args.guardar:
        WEIGHTS_FILE.write_text(json.dumps(weights, indent=1) + "\n", encoding="utf-8")
        print(f"Pesos guardados en {WEIGHTS_FILE}")
    return 0


def cmd_esfuerzo(args) -> int:
    from .stress import run_stress

    cases = select_cases(load_cases(args.cases), split="dev", limit=args.limit, ids=_ids(args.ids))
    if not cases:
        sys.exit("No hay casos que cumplan el filtro.")
    run_dir = run_stress(cases, _cfg(args), args.out, n=args.ensayos, seed=args.semilla)
    print("\n" + (run_dir / "resumen.md").read_text(encoding="utf-8"))
    print(f"\nEnsayos: {run_dir / 'ensayos.jsonl'}")
    return 0


def publish(md: str) -> None:
    """Lleva la tabla agregada (sin textos ni datos personales) a la documentación."""
    doc = Path("docs/BENCHMARK.md")
    text = doc.read_text(encoding="utf-8") if doc.exists() else ""
    if LEADERBOARD_START not in text or LEADERBOARD_END not in text:
        sys.exit(f"{doc} no tiene los marcadores de la tabla.")
    head, rest = text.split(LEADERBOARD_START, 1)
    _, tail = rest.split(LEADERBOARD_END, 1)
    doc.write_text(f"{head}{LEADERBOARD_START}\n{md}\n{LEADERBOARD_END}{tail}", encoding="utf-8")
    print(f"\nPublicado en {doc}")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="solar-bench", description=__doc__.split("\n")[0])
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="Construye el conjunto de casos (BOE + Catastro)")
    b.add_argument("--out", default=str(CASES))
    b.add_argument("--per-province", type=int, default=15, help="fincas rústicas por provincia")
    b.add_argument("--other", type=int, default=6, help="inmuebles urbanos por provincia")
    b.add_argument("--provinces", help="p. ej. malaga,cordoba (por defecto, las 8 andaluzas)")
    b.add_argument("--seed", type=int, default=7)
    b.add_argument("--pause", type=float, default=1.0, help="pausa entre peticiones al BOE (s)")
    b.add_argument(
        "--require-ref",
        action="store_true",
        help="solo lotes con referencia catastral validada (verdad completa)",
    )
    b.add_argument(
        "--append", action="store_true", help="añade al fichero existente sin repetir subastas"
    )
    b.add_argument(
        "--split", choices=["dev", "test"], help="etiqueta de los casos nuevos (p. ej. dev)"
    )
    b.set_defaults(func=cmd_build)

    r = sub.add_parser("run", help="Ejecuta sistemas sobre los casos")
    r.add_argument(
        "--systems",
        default=FREE_SYSTEMS,
        help=f"lista separada por comas (por defecto, los gratuitos: {FREE_SYSTEMS}); "
        "el agente: agente:haiku, agente:sonnet, agente:opus",
    )
    r.add_argument("--cases", default=str(CASES))
    r.add_argument("--limit", type=int, help="solo N lotes (piloto)")
    r.add_argument("--semilla", type=int, help="baraja los lotes con esta semilla antes de --limit")
    r.add_argument(
        "--ids",
        help="solo estos lotes: ids separados por comas o la carpeta de una ejecución anterior",
    )
    r.add_argument(
        "--split",
        choices=["dev", "test"],
        default="dev",
        help="dev (por defecto) para iterar; test (sin mirar sus fallos) una sola vez, "
        "para el titular",
    )
    r.add_argument(
        "--todas",
        action="store_true",
        help="incluye los lotes urbanos (por defecto, solo rústicos)",
    )
    r.add_argument("--reps", type=int, default=1, help="repeticiones de los sistemas con agente")
    r.add_argument("--workers", type=int, default=1, help="agentes en paralelo")
    r.add_argument("--max-turns", type=int, help="tope de turnos del agente (config: verifier)")
    r.add_argument("--out", default=str(DATA / "runs"))
    r.set_defaults(func=cmd_run)

    e = sub.add_parser("etapas", help="Métricas por etapa: pistas, anclas y candidatas")
    e.add_argument("--cases", default=str(CASES))
    e.add_argument("--split", choices=["dev", "test"], default="dev")
    e.add_argument("--limit", type=int, help="solo N lotes")
    e.add_argument("--ids", help="solo estos lotes (ids o carpeta de una ejecución)")
    e.add_argument("--radio", type=float, default=1000, help="metros alrededor de cada ancla")
    e.add_argument("--tolerancia", type=float, default=0.30, help="superficie ±fracción")
    e.add_argument("--sin-osm", action="store_true", help="solo el Nomenclátor de Andalucía")
    e.add_argument("--out", default=str(DATA / "etapas"))
    e.set_defaults(func=cmd_etapas)

    f = sub.add_parser("pruebas", help="Ajusta y valida la ficha de pruebas (solo en dev)")
    f.add_argument("--cases", default=str(CASES))
    f.add_argument("--limit", type=int, help="solo N lotes")
    f.add_argument("--ids", help="solo estos lotes (ids o carpeta de una ejecución)")
    f.add_argument("--desde", help="reutiliza las fichas de una ejecución anterior (instantáneo)")
    f.add_argument("--guardar", action="store_true", help="guarda los pesos para producción")
    f.add_argument("--out", default=str(DATA / "pruebas"))
    f.set_defaults(func=cmd_pruebas)

    x = sub.add_parser("esfuerzo", help="Cuántas parcelas equivocadas acepta (solo en dev)")
    x.add_argument("--cases", default=str(CASES))
    x.add_argument("--limit", type=int, help="solo N lotes")
    x.add_argument("--ids", help="solo estos lotes (ids o carpeta de una ejecución)")
    x.add_argument("--ensayos", type=int, default=5, help="municipios y superficies por lote")
    x.add_argument("--semilla", type=int, default=7, help="otro sorteo")
    x.add_argument("--out", default=str(DATA / "esfuerzo"))
    x.set_defaults(func=cmd_esfuerzo)

    k = sub.add_parser("pistas", help="Mide lo que añade el agente de pistas (solo en dev)")
    k.add_argument("--cases", default=str(CASES))
    k.add_argument("--fichas", required=True, help="carpeta de `solar-bench pruebas` de partida")
    k.add_argument("--modelo", default="haiku", help="haiku, sonnet u opus")
    k.add_argument("--limit", type=int, help="solo los N primeros lotes sin resolver")
    k.add_argument("--ids", help="solo estos lotes (ids o carpeta de una ejecución)")
    k.add_argument("--workers", type=int, default=3)
    k.add_argument("--desde", help="continúa una ejecución: no repite lotes ya preguntados")
    k.add_argument("--out", default=str(DATA / "pistas"))
    k.set_defaults(func=cmd_pistas)

    p = sub.add_parser("report", help="Rehace la tabla de una ejecución")
    p.add_argument("run_dir")
    p.add_argument("--publish", action="store_true", help="escribe la tabla en docs/BENCHMARK.md")
    p.set_defaults(func=cmd_report)
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    _force_utf8_io()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("urllib3").setLevel(logging.ERROR)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
