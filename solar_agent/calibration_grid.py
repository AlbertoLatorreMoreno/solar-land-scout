"""Terrenos a más de 10 km de una subestación: alternativas al descarte automático.

La calibración (docs/CALIBRATION.md) demostró que ese descarte tumba 27 de las 454 plantas
reales. Aquí se fija, ANTES de medir (24-dic-2026), qué opciones se prueban, qué mejora mínima
se les exige y con qué sitios se confirma, una sola vez, la elegida.

En todas las opciones un terreno así sigue teniendo 0 puntos de red y nunca pasa de REVISAR:
solo cambia a quién se deja de descartar.

    python -m solar_agent.calibration_grid options   # mide y elige con las plantas conocidas
    python -m solar_agent.calibration_grid natura    # compara la Red Natura de la Junta y la EEA
    python -m solar_agent.calibration_grid reserved  # confirma la elegida (solo se puede una vez)
"""

from __future__ import annotations

import argparse
import heapq
import json
import re
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import partial
from pathlib import Path

from . import calibration as cal
from . import stats
from .config import load_config
from .geo import haversine_km, shapes
from .geo.context import parse_context, urban_radius_m
from .geo.grid import Line, line_km
from .geo.protected import fetch_junta_areas, from_areas
from .scoring import irradiation_criterion

# Unos 5 MW: por debajo no se estudia la red de transporte (Circular 1/2021 de la CNMC) y lo
# normal es conectarse en media tensión, que no sale en el catálogo de subestaciones.
SMALL_HA = 10.0

# Nombre → (a quién deja de descartar, condición según si es pequeña y si tiene línea cerca).
# De la más sencilla a la más compleja: si dos recuperan las mismas plantas, gana la primera.
OPTIONS = {
    "A": ("todos", lambda small, line: True),
    "B": ("hasta 10 ha", lambda small, line: small),
    "C": ("con una línea de 50–400 kV a 5 km o menos", lambda small, line: line),
    "D": ("los de B y los de C", lambda small, line: small or line),
}

# Mejora mínima: una opción solo vale si cumple las tres.
MIN_RECOVERED = 0.5  # de las plantas que la regla descarta hoy (14 de 27)
MIN_PLANTS_PER_RANDOM = 0.5  # lo que ya hay hoy en REVISAR: 15 plantas y 30 puntos al azar
MAX_AUC_LOSS = 0.005  # la cuarta parte de lo que se exigió para cambiar los pesos
# Sitios reservados que la regla descarta hoy: con menos, la confirmación no concluye.
MIN_RESERVED = 5

# La EEA rechaza las consultas desde el 24-dic-2026. Los sitios reservados toman la Red Natura de
# la Junta, y solo si dice lo mismo que la EEA (dentro, a menos de 1 km o nada) en esta parte de
# los puntos ya conocidos. Fijado antes de comparar.
MIN_NATURA_AGREEMENT = 0.98

# Lo que nadie ha estudiado si se inunda no puntúa. Mientras se decide, todo se calcula también
# con la alternativa, que puntúe 90 fijos; la opción se elige con lo primero.
UNSTUDIED_ALTERNATIVE = 90.0

_ROOF_RX = re.compile(
    r"cubierta|tejado|azotea|nave|marquesina|aparcamiento|parking|autoconsumo", re.IGNORECASE
)


def with_alternative(rows: list[dict], cfg: dict) -> list[dict]:
    """Las mismas filas si lo no estudiado puntuase ``UNSTUDIED_ALTERNATIVE``."""
    weights, out = cal.current_weights(cfg), []
    for r in rows:
        crit = r["criteria"]
        if crit["flood"]["score"] is None:
            flood = {**crit["flood"], "score": UNSTUDIED_ALTERNATIVE}
            r = {**r, "criteria": {**crit, "flood": flood}}
            s = cal.row_scenario(r)
            r.update(score=s.total(weights), verdict=s.verdict(weights, cfg))
        out.append(r)
    return out


# ── Medida con las plantas y los puntos conocidos ──────────────────────────


def _is_far(row: dict) -> bool:
    """A más de 10 km de toda subestación, la descarte o no la regla que tenga hoy el motor.

    Es la distancia que da 0 puntos. ``needs_review`` no vale: también lo lleva quien está cerca
    y sin dato firme."""
    return row["criteria"]["grid_distance"]["score"] == 0


def _after(row: dict, frees: bool, weights: dict, cfg: dict) -> tuple[str, float]:
    """Veredicto y orden de una fila si la opción la descarta por la red o la deja en REVISAR."""
    s = cal.row_scenario(row)
    if _is_far(row):
        s = replace(
            s,
            hard={**s.hard, "grid_distance": not frees},
            review={**s.review, "grid_distance": frees},
        )
    return s.verdict(weights, cfg), s.engine_key(weights)


def measure(rows: list[dict], lines: list[Line], cfg: dict, n_boot: int = cal.N_BOOT) -> dict:
    """Qué deja de descartar cada opción, y cuál se elige.

    Los puntos al azar no tienen superficie. Cada opción se mide con todos pequeños y con todos
    grandes, y la estimación reparte entre ambos según la parte de plantas que son pequeñas.
    """
    weights, km = cal.current_weights(cfg), cfg["thresholds"]["grid"]["acceptable_km"]
    labels, cells = [r["label"] for r in rows], [r["cell"] for r in rows]
    areas = [r["area_ha"] for r in rows if r["label"]]
    share_small = sum(a <= SMALL_HA for a in areas) / len(areas)
    far = {r["id"] for r in rows if _is_far(r)}
    has_line = {
        r["id"]: r["id"] in far and line_km(r["lat"], r["lon"], lines, km) is not None for r in rows
    }

    def replicas(keys):
        return stats.auc_replicas(keys, labels, cells, n_boot, cal.SEED)

    def run(rule, random_small: bool) -> dict:
        n = {"meet": [0, 0], "freed": [0, 0]}  # [puntos al azar, plantas]
        keys = []
        for r in rows:
            small = r["area_ha"] <= SMALL_HA if r["label"] else random_small
            frees = r["id"] in far and rule(small, has_line[r["id"]])
            verdict, key = _after(r, frees, weights, cfg)
            n["meet"][r["label"]] += frees
            n["freed"][r["label"]] += frees and verdict != "DESCARTAR"
            keys.append(key)
        return {**n, "auc": stats.auc_labels(keys, labels), "replicas": replicas(keys)}

    def blend(small, large):
        return share_small * small + (1 - share_small) * large

    now = run(lambda small, line: False, False)
    discarded = [sum(r["id"] in far and r["label"] == y for r in rows) for y in (0, 1)]
    out = {
        "discarded_now": {"random": discarded[0], "plants": discarded[1]},
        "share_small_plants": round(share_small, 3),
        "auc_now": round(now["auc"], 3),
        "options": {},
    }
    for name, (who, rule) in OPTIONS.items():
        hi, lo = run(rule, True), run(rule, False)
        random_freed = blend(hi["freed"][0], lo["freed"][0])
        change = blend(hi["auc"], lo["auc"]) - now["auc"]
        diffs = [
            blend(a, b) - c
            for a, b, c in zip(hi["replicas"], lo["replicas"], now["replicas"], strict=True)
        ]
        checks = {
            "recovers_enough": hi["freed"][1] >= MIN_RECOVERED * discarded[1],
            "plants_per_random": hi["freed"][1] >= MIN_PLANTS_PER_RANDOM * random_freed,
            "auc_holds": change >= -MAX_AUC_LOSS,
        }
        out["options"][name] = {
            "who": who,
            "plants_meet": hi["meet"][1],
            "plants_freed": hi["freed"][1],
            "random_meet": [lo["meet"][0], round(blend(hi["meet"][0], lo["meet"][0]), 1), hi["meet"][0]],
            "random_freed": [lo["freed"][0], round(random_freed, 1), hi["freed"][0]],
            "auc": round(now["auc"] + change, 3),
            "auc_change": round(change, 4),
            "auc_change_ci": [round(v, 4) for v in stats.interval(diffs)],
            "checks": checks,
            "passes": all(checks.values()),
        }  # fmt: skip
    out["chosen"] = choose(out["options"])
    return out


def choose(options: dict) -> str | None:
    """De las que cumplen todo, la que recupera más plantas; a igualdad, la más sencilla."""
    valid = [name for name in OPTIONS if options[name]["passes"]]
    return max(valid, key=lambda name: options[name]["plants_freed"], default=None)


# ── Confirmación, una sola vez, con sitios que nadie ha mirado ─────────────


def reserved_sites(src: cal.Sources, km: float = cal.OFFICIAL_BUFFER_KM) -> list[dict]:
    """Plantas del registro oficial que la calibración no ha visto.

    Fotovoltaicas de 1 MW o más, a más de 1 km de cualquier planta de OSM y también entre sí (de
    varias juntas queda la mayor). ``roof``: el nombre delata una cubierta.
    """
    kept: list[dict] = []
    for o in sorted(src.official_big, key=lambda o: -o["mw"]):
        near_osm = any(
            abs(o["lat"] - p["lat"]) < 0.2
            and abs(o["lon"] - p["lon"]) < 0.25
            and shapes.distance_to_polygon_m(o["lon"], o["lat"], p["rings"]) <= km * 1000
            for p in src.plants
        )
        if not near_osm and all(
            haversine_km(o["lat"], o["lon"], k["lat"], k["lon"]) >= km for k in kept
        ):
            kept.append({**o, "roof": bool(_ROOF_RX.search(o["name"]))})
    return kept


def town_context(lat: float, lon: float, places_raw: dict, cfg: dict) -> dict:
    """El contexto del motor con los núcleos ya descargados, sin Overpass.

    Faltan los cauces, que solo dan un aviso y no cambian la puntuación.
    """
    near = [
        e
        for e in places_raw.get("elements", [])
        if haversine_km(lat, lon, e["lat"], e["lon"]) * 1000 <= urban_radius_m(cfg)
    ]
    return parse_context(lat, lon, near)


def compare_natura(rows: list[dict], areas: list[dict], cfg: dict) -> dict:
    """Lo que dice la capa de la Junta donde ya se sabe lo que respondió la EEA."""
    table, different = Counter(), []
    for r in rows:
        eea = r["criteria"]["protected_area"]
        if not eea["source"].startswith("EEA"):
            continue
        got = from_areas(r["lat"], r["lon"], areas, cfg)
        junta = "dentro" if got["inside"] else "cercano" if got["nearby"] else "limpio"
        table[f"EEA {eea['status']}, Junta {junta}"] += 1
        if junta != eea["status"]:
            different.append(
                {"id": r["id"], "eea": eea.get("detail"), "junta": [junta, got["name"]]}
            )
    points, same = table.total(), table.total() - len(different)
    if not points:
        raise SystemExit("Ningún punto tiene respuesta de la EEA: no hay con qué comparar.")
    return {
        "points": points,
        "same": same,
        "share": round(same / points, 4),
        "agrees": same >= MIN_NATURA_AGREEMENT * points,
        "table": dict(table),
        "different": different,
    }


def with_junta(cfg: dict, out: Path) -> dict:
    """La configuración con la Red Natura de la Junta, si ha pasado la comparación."""
    check = out / "natura_check.json"
    if not (check.exists() and _load(check)["agrees"]):
        raise SystemExit(
            "La Red Natura de la Junta no ha pasado la comparación con la EEA (paso «natura»): "
            "los sitios reservados no se abren."
        )
    return {**cfg, "providers": {**cfg["providers"], "protected": "junta"}}


def without_pvgis(cfg: dict) -> dict:
    """La configuración sin PVGIS: con él parado, ni una petición."""
    return {**cfg, "apis": {**cfg["apis"], "pvgis_base": None}}


def with_estimated_irradiation(row: dict, known: list[dict], cfg: dict) -> dict:
    """La fila con la irradiación de los cinco puntos conocidos más cercanos, si no la da PVGIS.

    En Andalucía cambia despacio de un sitio a otro. Probado en los propios puntos conocidos, la
    nota total se mueve 1,5 puntos o menos en el 95 % de los casos.
    """
    if "irradiation" not in row["missing"]:
        return row
    near = heapq.nsmallest(
        5,
        (
            (haversine_km(row["lat"], row["lon"], k["lat"], k["lon"]), irradiation["value"])
            for k in known
            if not (irradiation := k["criteria"]["irradiation"])["missing"]
        ),
    )
    share = [1 / max(km, 0.5) for km, _ in near]
    value = sum(s * v for s, (_, v) in zip(share, near, strict=True)) / sum(share)
    c = irradiation_criterion({"ok": True, "specific_yield": value, "plane_irradiation": 0}, cfg)
    new = {"score": c.score, "value": c.value, "missing": False, "detail": "Estimada con vecinos"}
    crit = {**row["criteria"], "irradiation": {**row["criteria"]["irradiation"], **new}}
    row = {**row, "criteria": crit, "missing": [m for m in row["missing"] if m != "irradiation"]}
    s, weights = cal.row_scenario(row), cal.current_weights(cfg)
    return {**row, "score": s.total(weights), "verdict": s.verdict(weights, cfg)}


def download(sites: list[dict], cfg: dict, pause: float = 0.25) -> None:
    """Deja en caché los datos de los sitios, sin puntuar ninguno.

    Un hilo por servicio, con pausas. Al primer fallo para todo y no se abre nada: lo ya bajado
    se aprovecha la próxima vez. Nunca recurre a Overpass.
    """
    sources = {
        "Catastro": cal.cadastral_class,
        "Red Natura": partial(cal.get_protected, fallback=False),
        "pendiente": cal.get_slope,
        "PVGIS": cal.get_pv_yield,
        "zonas inundables": cal.get_flood,
    }
    if cfg["apis"]["pvgis_base"] is None:
        del sources["PVGIS"]
    cal.fetch_official_substations(cfg)  # sin el catálogo de la red, el motor iría a Overpass
    cal.fetch_official_lines(cfg)
    failed: list[str] = []
    stop = threading.Event()

    def run(source) -> None:
        name, fetch = source
        for site in sites:
            if stop.is_set():
                return
            t = time.monotonic()
            res = fetch(site["lat"], site["lon"], cfg)
            if not res.get("ok"):
                failed.append(f"{name}: {res.get('error')}")
                stop.set()
            elif time.monotonic() - t > 0.05:  # ha salido a la red
                time.sleep(pause)

    with ThreadPoolExecutor(max_workers=len(sources)) as ex:
        list(ex.map(run, sources.items()))
    if failed:
        raise SystemExit("Los sitios reservados siguen sin abrir. " + " · ".join(failed))


def confirm(
    rows: list[dict], option: str, random_rate: float, lines: list[Line], cfg: dict
) -> dict:
    """La opción elegida, y las demás a título informativo, en los sitios reservados.

    ``rows``: sitios puntuados, con ``mw``. ``random_rate``: parte de TODOS los puntos al azar que
    libera la opción elegida, para comparar proporciones entre grupos de distinto tamaño.
    """
    weights, km = cal.current_weights(cfg), cfg["thresholds"]["grid"]["acceptable_km"]
    max_mw = SMALL_HA / cfg["plant"]["ha_per_mw"]
    far = [r for r in rows if _is_far(r)]
    freed = {}
    for name, (_, rule) in OPTIONS.items():
        freed[name] = sum(
            _after(
                r,
                rule(r["mw"] <= max_mw, line_km(r["lat"], r["lon"], lines, km) is not None),
                weights,
                cfg,
            )[0]
            != "DESCARTAR"
            for r in far
        )
    n = freed[option]
    if len(far) < MIN_RESERVED:
        result = "no concluye"
    elif n >= MIN_RECOVERED * len(far) and n / len(rows) >= MIN_PLANTS_PER_RANDOM * random_rate:
        result = "confirmada"
    else:
        result = "no confirmada"
    return {"sites": len(rows), "discarded_now": len(far), "freed": freed, "result": result}


# ── Línea de comandos ──────────────────────────────────────────────────────


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _save(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(data, ensure_ascii=False, indent=2))


def run_reserved(cfg: dict, out: Path, lines: list[Line], pvgis: bool = True) -> dict:
    """Puntúa los sitios reservados con el motor y confirma la opción ya elegida.

    ``pvgis=False``: no se le pregunta, y la irradiación se estima con los puntos conocidos."""
    measured = _load(out / "grid_options.json")
    option = measured["chosen"]
    if option is None:
        raise SystemExit("Ninguna opción llega al mínimo: los sitios reservados no se abren.")
    cfg = with_junta(cfg if pvgis else without_pvgis(cfg), out)
    known = cal._read_jsonl(out / "scored.jsonl")
    places = _load(out / "raw" / "osm_places.json")
    sites = reserved_sites(cal.load_sources(cfg, out))
    download(sites, cfg)
    rows = []
    for i, site in enumerate(sites):
        point = {**site, "id": f"reserved:{i:03d}"}
        point["catastro"] = cal.cadastral_class(site["lat"], site["lon"], cfg).get("cls", "?")
        row = cal.score_point(point, cfg, town_context(site["lat"], site["lon"], places, cfg))
        rows.append(row if pvgis else with_estimated_irradiation(row, known, cfg))
    n_random = sum(r["group"] == "rustic" for r in known)

    def confirmed(rows: list[dict], measured: dict) -> dict:
        rate = measured["options"][option]["random_freed"][1] / n_random
        ground = [r for r in rows if r["catastro"] != "UR" and not r["roof"] and not r["missing"]]
        return {
            "ground_mounted": confirm(ground, option, rate, lines, cfg),  # la que decide
            "all_sites": confirm(rows, option, rate, lines, cfg),
        }

    return {
        "option": option,
        "irradiation": "PVGIS" if pvgis else "estimada con los puntos conocidos",
        "excluded": {
            "urban": sum(r["catastro"] == "UR" for r in rows),
            "roof": sum(r["roof"] for r in rows),
            "incomplete": sum(bool(r["missing"]) for r in rows),
        },
        **confirmed(rows, measured),
        "alternative": confirmed(with_alternative(rows, cfg), measured["alternative"]),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m solar_agent.calibration_grid")
    ap.add_argument("step", choices=["options", "natura", "reserved"])
    ap.add_argument("--no-pvgis", action="store_true", help="estima la irradiación sin PVGIS")
    ap.add_argument("--config", help="config.yaml alternativo")
    ap.add_argument("--out-dir", default="output/calibration")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    cfg, out = load_config(args.config), Path(args.out_dir)
    if args.step == "natura":
        rows = cal._read_jsonl(out / "scored.jsonl")
        _save(out / "natura_check.json", compare_natura(rows, fetch_junta_areas(cfg), cfg))
        return 0
    lines = _load(out / "raw" / "aae_lines.json")
    if args.step == "options":
        rows = [
            r for r in cal._read_jsonl(out / "scored.jsonl") if r["group"] in ("plant", "rustic")
        ]
        measured = measure(rows, lines, cfg)
        measured["alternative"] = measure(with_alternative(rows, cfg), lines, cfg)
        _save(out / "grid_options.json", measured)
        return 0
    if (out / "grid_reserved.json").exists():
        raise SystemExit("Los sitios reservados ya se usaron: mirarlos otra vez no confirma nada.")
    _save(out / "grid_reserved.json", run_reserved(cfg, out, lines, pvgis=not args.no_pvgis))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
