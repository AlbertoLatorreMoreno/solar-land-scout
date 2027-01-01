"""Punto de entrada del agente (CLI).

Ejemplos::

    solar-agent --csv examples/sample_parcels.csv
    solar-agent --source boe --provincia malaga --limit 5
    solar-agent --csv mis_terrenos.csv --verificar          # con el agente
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
from .models import ViabilityResult
from .report import print_report, write_csv, write_json
from .scoring import evaluate_parcel
from .sources.boe import PROVINCES, load_auctions
from .sources.manual import load_csv
from .verification import verify_candidates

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
    # «Polígono X, parcela Y» se busca en el Catastro de la provincia de la
    # subasta (la versión 2.1.0 usaba siempre la de config.yaml: Málaga).
    cfg.setdefault("geolocate", {})["province"] = PROVINCES[province][1]
    log.info("Buscando terrenos en subasta (BOE) en la provincia de %s…", PROVINCES[province][1])
    parcels = load_auctions(cfg, province, max_details=args.max_subastas)
    log.info("%d subastas de suelo", len(parcels))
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
        choices=["official", "junta", "osm"],
        help="Proveedor de espacios protegidos (sobrescribe config)",
    )
    ap.add_argument(
        "--grid",
        choices=["official", "osm"],
        help="Proveedor de subestaciones (sobrescribe config)",
    )
    ap.add_argument(
        "--verificar",
        action="store_true",
        help="Verifica la ubicación de los candidatos N1/N2 con el agente (Claude Code "
        "con tu suscripción, sin API de pago) cuando la cascada determinista no basta",
    )
    ap.add_argument(
        "--modelo",
        help="Modelo del agente: haiku, sonnet u opus (por defecto, el de config). "
        "La foto aérea usa siempre verifier.aerial_model",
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
    if args.modelo:
        cfg.setdefault("verifier", {})["model"] = args.modelo

    parcels = _get_parcels(args, cfg)
    if args.limit:
        parcels = parcels[: args.limit]
    if not parcels:
        sys.exit("No hay parcelas que evaluar.")

    results, failed = [], []
    t0 = time.time()
    for i, p in enumerate(parcels, 1):
        log.info("Evaluando [%d/%d] %s", i, len(parcels), p.title[:55])
        try:
            results.append(evaluate_parcel(p, cfg))
        except Exception as e:  # noqa: BLE001
            log.error("Error evaluando %s: %s", p.id, e)
            failed.append(ViabilityResult.not_analyzed(p, e))
        if i < len(parcels):
            time.sleep(args.pause)

    # Candidatos N1/N2: se busca su parcela real y se recalifican allí.
    results = verify_candidates(results, cfg, use_agent=args.verificar)

    # Guardar primero los artefactos: así no se pierden aunque el informe por
    # consola falle (p.ej. consola sin UTF-8 pese a _force_utf8_io).
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    # Las que han fallado también salen: el total tiene que cuadrar con la entrada.
    everything = results + failed
    write_csv(everything, out / "results.csv")
    write_json(everything, out / "results.json")
    log.info("Guardado: %s y %s", out / "results.csv", out / "results.json")
    if not args.no_dashboard:
        write_dashboard(everything, cfg, out / "dashboard.html")
        log.info("Dashboard generado: %s", out / "dashboard.html")
    try:
        print_report(everything)
    except UnicodeEncodeError:
        log.warning(
            "La consola no soporta UTF-8; informe en pantalla omitido "
            "(resultados ya guardados en %s).",
            out,
        )
    if failed:
        log.warning(
            "%d de %d parcelas sin analizar (salen como «SIN ANALIZAR», con el motivo)",
            len(failed),
            len(parcels),
        )
    log.info("Completado en %.1f s", time.time() - t0)
    if not results:
        sys.exit("No se pudo evaluar ninguna parcela.")


if __name__ == "__main__":
    main()
