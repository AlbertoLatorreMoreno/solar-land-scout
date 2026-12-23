"""Métricas por etapa del verificador de ubicación (deterministas y gratuitas).

El benchmark de extremo a extremo dice si el agente acertó, no **dónde** se
perdió. Aquí se mide cada etapa por separado sobre los lotes con verdad, sin
gastar suscripción:

1. **Pistas** que las reglas leen del texto: topónimos y linderos. ¿Está entre
   ellos el paraje que el Catastro asigna a la parcela correcta?
2. **Anclas**: los topónimos buscados en el Nomenclátor de Andalucía (NGA) y
   en OpenStreetMap. ¿A qué distancia de la parcela correcta cae el más cercano?
3. **Candidatas**: las parcelas del municipio (ATOM INSPIRE del Catastro) a
   ≤ ``radio`` de alguna ancla, con superficie compatible y, si el texto da
   linderos con caminos, carreteras, arroyos o el límite de término, que los
   cumplan por geometría. ¿Sigue dentro la correcta? ¿Cuántas quedan?

Si la correcta no está entre las candidatas, ningún agente podrá elegirla: es
la cota superior de lo que se puede encontrar.
"""

from __future__ import annotations

import json
import logging
import math
import statistics
import time
from pathlib import Path

from ..evidence import PUBLIC_TYPES, find_anchors
from ..geo import haversine_km
from ..geo.catastro_atom import (
    Municipality,
    find_municipality,
    is_public_domain,
    municipality_parcels,
    to_utm,
)
from ..geo.catastro_cat import cat_details
from ..geo.geolocate import cadastral_ref_details
from ..geo.nomenclator import plain
from ..textparse import (
    linderos_from_text,
    polygon_parcel_from_text,
    refs_from_text,
    surface_m2_from_text,
    toponyms_from_text,
)

log = logging.getLogger(__name__)

STOP = {"PAGO", "SITIO", "PARAJE", "CNO", "CTJO", "CMNO", "CAMINO", "CORTIJO", "NC"}
_SECTORS = ["N", "NE", "E", "SE", "S", "SO", "O", "NO"]


def _sig(name: str) -> set[str]:
    return {w for w in plain(name).split() if len(w) >= 4 and w not in STOP}


def _adjacent(rumbo: str) -> set[str]:
    """El rumbo del registro y sus dos vecinos (los registros redondean: «este» = SE)."""
    if rumbo not in _SECTORS:
        return set()
    i = _SECTORS.index(rumbo)
    return {_SECTORS[(i - 1) % 8], rumbo, _SECTORS[(i + 1) % 8]}


def lindero_ok(muni: Municipality, ref: str, rules: list[dict], directional: bool = True) -> bool:
    """¿Cumple la parcela los linderos públicos del texto?

    Un camino, carretera, arroyo o ferrocarril pide una vecina de dominio
    público en ese rumbo; el límite de término, una vecina de otro municipio o
    ningún vecino (el borde del municipio, cuyas vecinas no se han cargado).
    Con ``directional=False`` basta una vecina de dominio público en cualquier
    rumbo (los rumbos del registro fallan a menudo) y el término no se exige.
    """
    nbs = muni.neighbours(ref)
    if not directional:
        if any(r["tipo"] in PUBLIC_TYPES for r in rules):
            return any(n["tipo"] == "dominio_publico" for n in nbs)
        return True
    for rule in rules:
        sectors = _adjacent(rule["rumbo"])
        here = [n for n in nbs if n["rumbo"] in sectors]
        if rule["tipo"] == "termino":
            inside = any(n["tipo"] in ("dominio_publico", "parcela") for n in here)
            if inside and not any(n["tipo"] == "otro_termino" for n in here):
                return False
        elif not any(n["tipo"] == "dominio_publico" for n in here):
            return False
    return True


def stage_record(case, cfg: dict, *, radius_m: float = 1000, tol: float = 0.30,
                 use_osm: bool = True) -> dict:  # fmt: skip
    """Las tres etapas para un lote con verdad."""
    inp, gold = case.input, case.gold
    text, muni_name, prov = (
        inp.get("text", ""),
        inp.get("municipality", ""),
        inp.get("province", ""),
    )
    gref = gold["ref_catastral"]
    rec: dict = {"case_id": case.id, "split": case.tags.get("split"), "province": prov}

    # 1 · Pistas
    tops = toponyms_from_text(text)
    linds = linderos_from_text(text)
    rules = [
        x
        for x in linds
        if x["rumbo"] in _SECTORS and (x["tipo"] in PUBLIC_TYPES or x["tipo"] == "termino")
    ]
    area = surface_m2_from_text(text)
    det = cat_details(gref, cfg) or cadastral_ref_details(gref, cfg) or {}
    gpar = _sig(det.get("paraje", ""))
    words = set(plain(text).split())
    rec.update(
        toponimos=tops,
        linderos=[(x["rumbo"], x["tipo"]) for x in linds],
        reglas_linderos=len(rules),
        rc_o_polpar=bool(refs_from_text(text) or polygon_parcel_from_text(text)),
        superficie_texto=area,
        paraje_catastro=det.get("paraje", ""),
        paraje_en_texto=bool(gpar) and gpar <= words,
        paraje_en_pistas=bool(gpar) and any(gpar <= _sig(t) for t in tops),
    )

    # Municipio y verdad en la geometría del Catastro
    code = find_municipality(cfg, prov, muni_name)
    muni = municipality_parcels(cfg, code) if code else None
    rec["municipio_resuelto"] = bool(muni)
    gp = muni.parcels.get(gref) if muni else None
    rec["correcta_en_atom"] = gp is not None
    if gp is None and gold.get("lat") is None:
        return rec

    def dist_to_gold(lat, lon) -> float:
        if gp is not None:
            x, y = to_utm(lat, lon, muni.zone)
            return math.hypot(gp.x - x, gp.y - y)
        return haversine_km(lat, lon, gold["lat"], gold["lon"]) * 1000

    # 2 · Anclas
    anchors = find_anchors(cfg, tops, muni_name, prov, muni, use_osm)
    rec["anclas"] = {k: len(v) for k, v in anchors.items()}
    for src in ("nga", "osm"):
        ds = [dist_to_gold(a, b) for a, b, _ in anchors[src]]
        rec[f"dist_{src}_m"] = round(min(ds)) if ds else None
    both = [d for d in (rec["dist_nga_m"], rec["dist_osm_m"]) if d is not None]
    rec["dist_m"] = min(both) if both else None

    # 3 · Candidatas
    if muni is None:
        return rec
    pts = anchors["nga"] + anchors["osm"]
    zone: dict[str, object] = {}
    for lat, lon, _ in pts:
        for p, _d in muni.near(lat, lon, radius_m):
            if not is_public_domain(p.ref):
                zone[p.ref] = p
    with_area = [
        p for p in zone.values() if area and p.area_m2 and abs(p.area_m2 - area) / area <= tol
    ]
    if not area:
        with_area = list(zone.values())
    rec.update(
        cand_zona=len(zone),
        correcta_en_zona=gref in zone,
        cand_zona_sup=len(with_area),
        correcta_en_zona_sup=any(p.ref == gref for p in with_area),
        cand_municipio_sup=sum(
            1
            for p in muni.parcels.values()
            if area
            and p.area_m2
            and abs(p.area_m2 - area) / area <= tol
            and not is_public_domain(p.ref)
        )
        if area
        else None,
    )
    if rules and with_area:
        kept = [p for p in with_area if lindero_ok(muni, p.ref, rules)]
        lax = [p for p in with_area if lindero_ok(muni, p.ref, rules, directional=False)]
        rec.update(
            cand_linderos=len(kept),
            correcta_en_linderos=any(p.ref == gref for p in kept),
            cand_linderos_laxo=len(lax),
            correcta_en_linderos_laxo=any(p.ref == gref for p in lax),
        )
    if rules and gp is not None:
        rec["correcta_cumple_linderos"] = lindero_ok(muni, gref, rules)
        rec["correcta_cumple_linderos_laxo"] = lindero_ok(muni, gref, rules, directional=False)
    return rec


# ── Ejecución y resumen ───────────────────────────────────────────────


def run_stages(cases, cfg: dict, out_dir: str | Path, **kw) -> Path:
    run_dir = Path(out_dir) / time.strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    path = run_dir / "etapas.jsonl"
    with open(path, "w", encoding="utf-8") as f:
        for i, case in enumerate(cases, 1):
            try:
                rec = stage_record(case, cfg, **kw)
            except Exception as e:  # noqa: BLE001  (un lote no tumba la medición)
                log.exception("Etapas de %s fallaron", case.id)
                rec = {"case_id": case.id, "error": f"{type(e).__name__}: {e}"}
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
            f.flush()
            log.info("  [%d/%d] %s · ancla a %s m · zona %s · +sup %s · +linderos %s", i,
                     len(cases), case.id, rec.get("dist_m"), rec.get("correcta_en_zona"),
                     rec.get("correcta_en_zona_sup"), rec.get("correcta_en_linderos"))  # fmt: skip
    (run_dir / "meta.json").write_text(
        json.dumps({"casos": len(cases), **kw}, indent=2), encoding="utf-8"
    )
    md = stages_md(
        [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x], **kw
    )
    (run_dir / "resumen.md").write_text(md, encoding="utf-8")
    return run_dir


def _pct(k: int, n: int) -> str:
    return f"{k}/{n} ({100 * k / n:.0f} %)" if n else "—"


def _median(xs) -> str:
    xs = [x for x in xs if x is not None]
    return f"{statistics.median(xs):,.0f}".replace(",", ".") if xs else "—"


def stages_md(rows: list[dict], radius_m: float = 1000, tol: float = 0.30, **_) -> str:
    ok = [r for r in rows if "error" not in r]
    n = len(ok)
    cnt = lambda k: sum(1 for r in ok if r.get(k))  # noqa: E731
    within = lambda key, m: sum(1 for r in ok if r.get(key) is not None and r[key] <= m)  # noqa: E731
    lind = [r for r in ok if r.get("cand_linderos") is not None]
    lines = [
        f"{n} lotes rústicos con verdad · radio {radius_m:.0f} m · superficie ±{tol:.0%}"
        + (f" · {len(rows) - n} con error" if len(rows) > n else ""),
        "",
        "| Etapa | Medida | Resultado |",
        "|---|---|---|",
        f"| 1 · Pistas | algún topónimo leído del texto | {_pct(sum(1 for r in ok if r.get('toponimos')), n)} |",
        f"| | el paraje real del Catastro está en el texto (cota) | {_pct(cnt('paraje_en_texto'), n)} |",
        f"| | …y las reglas lo extraen como topónimo | {_pct(cnt('paraje_en_pistas'), n)} |",
        f"| | linderos con camino, carretera, arroyo o término y rumbo | {_pct(sum(1 for r in ok if r.get('reglas_linderos')), n)} |",
        f"| | referencia o polígono/parcela en el texto | {_pct(cnt('rc_o_polpar'), n)} |",
        f"| 2 · Anclas | Nomenclátor de Andalucía a ≤ 1 km de la correcta | {_pct(within('dist_nga_m', 1000), n)} |",
        f"| | OpenStreetMap a ≤ 1 km | {_pct(within('dist_osm_m', 1000), n)} |",
        f"| | cualquiera a ≤ 500 m / ≤ 1 km / ≤ 2 km | {_pct(within('dist_m', 500), n)} · {_pct(within('dist_m', 1000), n)} · {_pct(within('dist_m', 2000), n)} |",
        f"| | distancia mediana de la mejor ancla (m) | {_median(r.get('dist_m') for r in ok)} |",
        f"| 3 · Candidatas | correcta entre las parcelas a ≤ {radius_m:.0f} m de un ancla | {_pct(cnt('correcta_en_zona'), n)} · mediana {_median(r.get('cand_zona') for r in ok if r.get('cand_zona'))} candidatas |",
        f"| | + superficie ±{tol:.0%} | {_pct(cnt('correcta_en_zona_sup'), n)} · mediana {_median(r.get('cand_zona_sup') for r in ok if r.get('cand_zona_sup'))} |",
        f"| | + linderos con su rumbo (lotes con linderos útiles) | {_pct(sum(1 for r in lind if r.get('correcta_en_linderos')), len(lind))} · mediana {_median(r.get('cand_linderos') for r in lind)} |",
        f"| | + linda con un camino o arroyo, en cualquier rumbo | {_pct(sum(1 for r in lind if r.get('correcta_en_linderos_laxo')), len(lind))} · mediana {_median(r.get('cand_linderos_laxo') for r in lind)} |",
        f"| | la correcta cumple los linderos del texto: con rumbo / sin rumbo | {_pct(cnt('correcta_cumple_linderos'), sum(1 for r in ok if 'correcta_cumple_linderos' in r))} · {_pct(cnt('correcta_cumple_linderos_laxo'), sum(1 for r in ok if 'correcta_cumple_linderos_laxo' in r))} |",
        f"| | referencia: superficie ±{tol:.0%} en todo el municipio, sin anclas | mediana {_median(r.get('cand_municipio_sup') for r in ok)} candidatas |",
        "",
        "Una ancla es un punto de partida, no una respuesta: varias por lote, y la"
        " mejor se mide contra la parcela correcta. Si la correcta no está entre las"
        " candidatas, ningún agente podrá elegirla.",
    ]
    return "\n".join(lines)
