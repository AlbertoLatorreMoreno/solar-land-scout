"""Punto de entrada del agente (CLI).

Ejemplos::

    solar-agent --csv examples/sample_parcels.csv
    solar-agent --source boe --provincia malaga --limit 5
    python -m solar_agent --csv mis_terrenos.csv --out-dir output/
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

from .config import load_config
from .dashboard import write_dashboard
from .report import print_report, write_csv, write_json
from .scoring import evaluate_parcel, refine_with_geolocation
from .sources.boe import PROVINCES, load_auctions
from .sources.manual import load_csv

log = logging.getLogger("solar_agent")

EXAMPLE_CSV = "examples/sample_parcels.csv"


def _force_utf8_io() -> None:
    """Fuerza UTF-8 en stdout/stderr.

    En Windows la consola suele ser cp1252 y los caracteres de caja (═ █) y
    los emojis del informe lanzan UnicodeEncodeError, abortando el programa
    justo al imprimir (antes de guardar nada). Reconfigurar a UTF-8 lo evita.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # Python 3.7+
        except Exception:  # noqa: BLE001  (streams ya redirigidos, etc.)
            pass


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    # Silenciar logs ruidosos de urllib3 salvo en modo verbose.
    if not verbose:
        logging.getLogger("urllib3").setLevel(logging.ERROR)


def _get_parcels(args, cfg):
    if args.source == "manual":
        if not args.csv:
            sys.exit(
                "Indica el CSV de parcelas con --csv RUTA "
                f"(prueba con: solar-agent --csv {EXAMPLE_CSV})"
            )
        if not Path(args.csv).exists():
            sys.exit(f"No existe el CSV: {args.csv}")
        parcels = load_csv(args.csv)
        log.info("Cargadas %d parcelas desde %s", len(parcels), args.csv)
        return parcels
    province = args.provincia or cfg.get("region", {}).get("province", "malaga")
    log.info("Buscando terrenos en subasta (BOE) en la provincia de %s…", PROVINCES[province][1])
    parcels = load_auctions(cfg, province, max_details=args.max_subastas)
    log.info("%d subastas de suelo con ubicación aproximada", len(parcels))
    return parcels


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="solar-agent",
        description="Pre-cribado de viabilidad de terrenos para plantas solares "
        "fotovoltaicas en Andalucía (datos oficiales y abiertos).",
    )
    ap.add_argument(
        "--source",
        choices=["manual", "boe"],
        default="manual",
        help="Fuente de terrenos: CSV propio (manual, por defecto) "
        "o subastas en curso del BOE (boe)",
    )
    ap.add_argument("--csv", help="CSV de parcelas (para --source manual)")
    ap.add_argument(
        "--provincia",
        choices=sorted(PROVINCES),
        help="Provincia andaluza para --source boe (por defecto, la de config)",
    )
    ap.add_argument(
        "--max-subastas",
        type=int,
        default=12,
        help="Máximo de fichas de subasta a descargar (por defecto 12)",
    )
    ap.add_argument("--config", help="Ruta a un config.yaml alternativo")
    ap.add_argument("--limit", type=int, help="Limitar nº de parcelas a evaluar")
    ap.add_argument(
        "--protected",
        choices=["official", "osm"],
        help="Proveedor de espacios protegidos (sobrescribe config)",
    )
    ap.add_argument(
        "--grid",
        choices=["official", "osm"],
        help="Proveedor de subestaciones (sobrescribe config)",
    )
    ap.add_argument("--out-dir", default="output", help="Carpeta de salida (por defecto: output/)")
    ap.add_argument("--no-dashboard", action="store_true", help="No generar el dashboard HTML")
    ap.add_argument(
        "--pause",
        type=float,
        default=1.0,
        help="Pausa entre parcelas en segundos, por cortesía con "
        "las APIs públicas (por defecto 1.0)",
    )
    ap.add_argument("-v", "--verbose", action="store_true", help="Logs detallados")
    return ap


def main(argv=None) -> None:
    args = build_arg_parser().parse_args(argv)
    _force_utf8_io()
    _setup_logging(args.verbose)

    cfg = load_config(args.config)
    # Sobrescritura de proveedores por línea de comandos.
    cfg.setdefault("providers", {})
    if args.protected:
        cfg["providers"]["protected"] = args.protected
    if args.grid:
        cfg["providers"]["grid"] = args.grid

    parcels = _get_parcels(args, cfg)
    if args.limit:
        parcels = parcels[: args.limit]
    if not parcels:
        sys.exit("No hay parcelas que evaluar.")

    results = []
    t0 = time.time()
    for i, p in enumerate(parcels, 1):
        log.info("Evaluando [%d/%d] %s", i, len(parcels), p.title[:55])
        try:
            res = evaluate_parcel(p, cfg)
            res = refine_with_geolocation(res, cfg)  # afina ubicación si procede
            results.append(res)
        except Exception as e:  # noqa: BLE001
            log.error("Error evaluando %s: %s", p.id, e)
        if i < len(parcels):
            time.sleep(args.pause)

    if not results:
        sys.exit("No se pudo evaluar ninguna parcela.")

    # Guardar primero los artefactos: así no se pierden aunque el informe por
    # consola falle (p.ej. consola sin UTF-8 pese a _force_utf8_io).
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    write_csv(results, out / "results.csv")
    write_json(results, out / "results.json")
    log.info("Guardado: %s y %s", out / "results.csv", out / "results.json")
    if not args.no_dashboard:
        write_dashboard(results, cfg, out / "dashboard.html")
        log.info("Dashboard generado: %s", out / "dashboard.html")
    try:
        print_report(results)
    except UnicodeEncodeError:
        log.warning(
            "La consola no soporta UTF-8; informe en pantalla omitido "
            "(resultados ya guardados en %s).",
            out,
        )
    log.info("Completado en %.1f s", time.time() - t0)


if __name__ == "__main__":
    main()
