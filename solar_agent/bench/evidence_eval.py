"""Ajuste y evaluación de la ficha de pruebas (:mod:`solar_agent.evidence`).

Los pesos ``m`` y las probabilidades previas se ajustan con lotes de verdad
conocida, así que medir sobre esos mismos lotes sería hacer trampa. Aquí cada
lote se decide con pesos ajustados **sin ningún lote de su municipio**
(validación cruzada). La ficha en sí no usa etiquetas: se construye una vez y
reajustar es instantáneo.
"""

from __future__ import annotations

import json
import logging
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from .. import evidence as ev
from ..geo.catastro_atom import find_municipality, is_public_domain, municipality_parcels
from ..geo.catastro_cat import cat_municipality
from ..geo.nomenclator import plain
from .report import wilson

log = logging.getLogger(__name__)

THRESHOLDS = (0.5, 0.7, 0.8, 0.9, 0.95)
IMPLICIT_PRIOR = 0.5  # un solo caso en desarrollo: no se ajusta, se fija


# ── Construcción de las fichas ───────────────────────────────────────


def lot_clues(inp: dict, hints: ev.Hints | None = None) -> ev.Clues:
    """Las mismas pistas que leería ``evidence.locate`` en producción."""
    clues = ev.read_clues(inp["text"], inp.get("municipality", ""))
    clues.words -= set(plain(inp.get("province", "")).split())
    clues.hints = hints or clues.hints
    return clues


def _geometry(job) -> dict:
    """Pistas, zona y preselección de un lote, y las pruebas de la correcta."""
    case, cfg, use_osm, size, hints = job
    inp, gref = case["input"], case["gold"]["ref_catastral"]
    muni_name, prov = inp.get("municipality", ""), inp.get("province", "")
    rec = {"case_id": case["id"], "municipality": muni_name, "gold": gref, "gold_cand": None}
    code = find_municipality(cfg, prov, muni_name)
    muni = municipality_parcels(cfg, code) if code else None
    if muni is None:
        rec["dossier"] = ev.Dossier("sin_municipio")
        return rec
    clues = lot_clues(inp, hints)
    clues.elsewhere = ev.placed_elsewhere(inp["text"], [muni_name], muni, clues)
    cat = cat_municipality(cfg, code)
    anchors = ev.find_anchors(cfg, clues.toponyms, muni_name, prov, muni, use_osm, clues.hints.near)
    known = dist, levels_of = ev.parcel_levels(clues, muni, anchors, cat)
    rec["dossier"] = ev.shortlist(clues, muni, anchors, size=size, cat=cat, known=known)
    p = muni.parcels.get(gref)
    if p is not None and not is_public_domain(gref):
        c = ev.Candidate(gref, p.area_m2, dist.get(gref), levels=levels_of(gref))
        if clues.borders_public:
            c.levels["linde"] = "si" if ev.borders_public_domain(muni, gref) else "no"
        rec["gold_cand"] = c
    if cat:  # el nombre tal cual, para ajustar la prueba que se usa donde no hay CAT
        name_of = ev.cat_levels(cat, clues)
        zone = (name_of(r).get("nombre") for r in muni.parcels if not is_public_domain(r))
        rec["name_zone"] = dict(Counter(n for n in zone if n))
        rec["name_gold"] = name_of(gref).get("nombre")
    return rec


def build_dossiers(cases, cfg: dict, *, use_osm: bool = True, size: int = ev.SHORTLIST,
                   procs: int = 8, hints: dict | None = None) -> list[dict]:  # fmt: skip
    """Zona, preselección y pruebas geométricas de cada lote, en paralelo y sin red.

    ``hints``: pistas del agente por lote (``{id: Hints}``), para medir qué añaden.
    """
    hints = hints or {}
    jobs = [
        ({"id": c.id, "input": c.input, "gold": c.gold}, cfg, use_osm, size, hints.get(c.id))
        for c in sorted(cases, key=lambda c: (c.input["province"], c.input["municipality"]))
    ]
    t0 = time.time()
    if procs > 1 and len(jobs) > 1:
        with ProcessPoolExecutor(procs) as ex:
            recs = list(ex.map(_geometry, jobs, chunksize=2))
    else:
        recs = [_geometry(j) for j in jobs]
    log.info("Geometría de %d lotes en %.0f s", len(recs), time.time() - t0)
    return recs


def complete(recs: list[dict], cases, cfg: dict, hints: dict | None = None) -> tuple[int, int]:
    """Añade las pruebas que faltan por falta de ficha. Devuelve (sin ficha, total)."""
    inputs = {c.id: c.input for c in cases}
    todo = []
    total = 0
    for r in recs:
        for c in r["dossier"].candidates + ([r["gold_cand"]] if r["gold_cand"] else []):
            total += 1
            if not ev.has_details(c):
                todo.append((r["case_id"], c, r["dossier"].from_cat))
    details = ev.fetch_details(sorted({c.ref for _, c, _ in todo}), cfg)
    clues = {i: lot_clues(inputs[i], (hints or {}).get(i)) for i in {i for i, _, _ in todo}}
    for i, c, from_cat in todo:
        ev.add_details(c, details.get(c.ref), clues[i], from_cat)
    missing = sum(not ev.has_details(c) for _, c, _ in todo)
    return missing, total


def save_dossiers(recs: list[dict], path: Path) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for r in recs:
            row = {
                **r,
                "dossier": r["dossier"].to_dict(),
                "gold_cand": vars(r["gold_cand"]) if r["gold_cand"] else None,
            }
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def load_dossiers(path: Path) -> list[dict]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        d = r["dossier"]
        d["candidates"] = [ev.Candidate(**c) for c in d["candidates"]]
        r["dossier"] = ev.Dossier(**d)
        r["gold_cand"] = ev.Candidate(**r["gold_cand"]) if r["gold_cand"] else None
        out.append(r)
    return out


# ── Ajuste ───────────────────────────────────────────────────────────


def fit(recs: list[dict]) -> dict:
    """Pesos con suavizado: medio caso por nivel en ``m`` (hay pocas parcelas
    correctas) y casi nada en ``u`` (sale de miles de parcelas por lote).

    ``u`` se cuenta en municipios enteros, nunca entre las candidatas: esas están
    elegidas por parecerse a la buena (cerca del paraje casi todas llevan su
    nombre). La excepción es ``linde``, que solo se mira en ellas. ``nombre`` solo
    decide donde no hay CAT, pero se aprende de todos los lotes.
    """
    m_counts: dict[str, Counter] = defaultdict(Counter)
    u_sum: dict[str, Counter] = defaultdict(Counter)
    u_n: Counter = Counter()
    zone_n = zone_k = cited_n = cited_k = 0
    for r in recs:
        d, g = r["dossier"], r["gold_cand"]
        for f, lv in (g.levels if g else {}).items():
            m_counts[f][lv] += 1
        if r.get("name_gold"):
            m_counts["nombre"][r["name_gold"]] += 1
        if d.zone:
            zone_n += 1
            zone_k += g is not None
        explicit = [c for c in d.candidates if c.direct == "explicita"]
        if explicit:
            cited_n += 1
            cited_k += any(c.ref == r["gold"] for c in explicit)
        lot = {f: Counter(c) for f, c in d.zone_counts.items()}
        if r.get("name_zone"):
            lot["nombre"] = Counter(r["name_zone"])
        if borders := Counter(c.levels["linde"] for c in d.candidates if "linde" in c.levels):
            lot["linde"] = borders
        for f, c in lot.items():
            u_n[f] += 1
            for lv, n in c.items():
                u_sum[f][lv] += n / sum(c.values())

    def smooth(c: Counter, n: float, f: str, k: float) -> dict:
        lv = ev.LEVELS[f]
        return {x: round((c.get(x, 0) + k) / (n + k * len(lv)), 5) for x in lv}

    return {
        "prior": {
            "municipio": round((zone_k + 1) / (zone_n + 2), 4),
            "explicita": round((cited_k + 1) / (cited_n + 2), 4),
            "implicita": IMPLICIT_PRIOR,
        },
        "m": {f: smooth(m_counts[f], sum(m_counts[f].values()), f, 0.5) for f in ev.LEVELS},
        "u": {f: smooth(u_sum[f], u_n[f], f, 0.005) for f in ev.LEVELS},
        "lotes": len(recs),
    }


# ── Evaluación ───────────────────────────────────────────────────────


def cross_validate(recs: list[dict], train: list[dict] | None = None) -> list[dict]:
    """Decide cada lote con pesos ajustados sin los lotes de su municipio.

    ``train``: fichas con las que ajustar, si no son las mismas (las de reglas,
    para medir las que añade el agente con los pesos que usaría producción).
    """
    train = recs if train is None else train
    by_muni: dict[str, dict] = {}
    rows = []
    for r in recs:
        key = r["municipality"]
        if key not in by_muni:
            by_muni[key] = fit([x for x in train if x["municipality"] != key])
        res = ev.decide(r["dossier"], by_muni[key])
        refs = [x["ref"] for x in res["ranking"]]
        rows.append(
            {
                "case_id": r["case_id"],
                "gold": r["gold"],
                "status": res["status"],
                "p": res["ranking"][0]["p"] if refs else 0.0,
                "p_none": res["p_none"],
                "hit": bool(refs) and refs[0] == r["gold"],
                "rank": refs.index(r["gold"]) + 1 if r["gold"] in refs else None,
                "cited": any(c.direct for c in r["dossier"].candidates),
                "zone": r["dossier"].zone,
                "top": res["ranking"][:3],
            }
        )
    return rows


def _pct(k: int, n: int) -> str:
    return f"{k}/{n} ({100 * k / n:.0f} %)" if n else "—"


def evaluation_md(rows: list[dict], weights: dict, missing: tuple[int, int] = (0, 0)) -> str:
    n = len(rows)
    lines = [
        f"{n} lotes rústicos con verdad; cada uno decidido con pesos ajustados sin su municipio.",
        "",
    ]
    if missing[0]:
        lines += [
            f"**INCOMPLETO: {_pct(*missing)} de las fichas del Catastro sin respuesta.** Las "
            "cifras no valen; repite con `--desde` cuando el servicio vuelva a contestar.",
            "",
        ]
    lines += [
        "| Umbral | Acertada (IC 95 %) | Equivocada | Ambigua, correcta en el top 3 "
        "| Ambigua, correcta fuera | Sin pistas |",
        "|---|---|---|---|---|---|",
    ]
    for t in THRESHOLDS:
        acc = [r for r in rows if r["p"] >= t]
        amb = [r for r in rows if r["p"] < t and r["p"] > 0]
        ok = sum(r["hit"] for r in acc)
        top3 = sum(1 for r in amb if r["rank"] and r["rank"] <= 3)
        lo, hi = wilson(ok, n)
        lines.append(
            f"| {t:.2f} | {_pct(ok, n)} ({100 * lo:.0f}–{100 * hi:.0f} %) | "
            f"{_pct(len(acc) - ok, n)} | {_pct(top3, n)} | {_pct(len(amb) - top3, n)} | "
            f"{_pct(sum(1 for r in rows if not r['p']), n)} |"
        )
    lines += ["", "Calibración (probabilidad de la primera frente a aciertos):", "",
              "| Tramo | Lotes | Media prevista | Aciertos |", "|---|---|---|---|"]  # fmt: skip
    edges = (0, 0.2, 0.5, 0.8, 0.9, 1.0001)
    for a, b in zip(edges, edges[1:], strict=False):
        g = [r for r in rows if a <= r["p"] < b and r["p"] > 0]
        if g:
            lines.append(
                f"| {a:.1f}–{min(b, 1):.1f} | {len(g)} | {sum(r['p'] for r in g) / len(g):.2f} "
                f"| {_pct(sum(r['hit'] for r in g), len(g))} |"
            )
    lines += [
        "",
        "| Prueba | Nivel | m (correcta) | u (las demás) | m / u |",
        "|---|---|---|---|---|",
    ]
    for f, lv in ev.LEVELS.items():
        for x in lv:
            m, u = weights["m"][f][x], weights["u"][f][x]
            lines.append(f"| {f} | {x} | {m:.2f} | {u:.4f} | {m / u:.1f} |")
    lines.append("")
    lines.append(f"Previas: {json.dumps(weights['prior'])}")
    return "\n".join(lines)


def run_evidence(cases, cfg: dict, out_dir: str | Path, *, reuse: str | None = None,
                 use_osm: bool = True, size: int = ev.SHORTLIST):  # fmt: skip
    """Construye (o reutiliza) las fichas, ajusta, valida y guarda el resumen."""
    if reuse:
        run_dir = Path(reuse)
        recs = load_dossiers(run_dir / "fichas.jsonl")
    else:
        run_dir = Path(out_dir) / time.strftime("%Y%m%d-%H%M%S")
        run_dir.mkdir(parents=True, exist_ok=True)
        recs = build_dossiers(cases, cfg, use_osm=use_osm, size=size)
    missing = complete(recs, cases, cfg)
    save_dossiers(recs, run_dir / "fichas.jsonl")
    weights = fit(recs)
    rows = cross_validate(recs)
    with open(run_dir / "decisiones.jsonl", "w", encoding="utf-8") as f:
        f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    (run_dir / "resumen.md").write_text(evaluation_md(rows, weights, missing), encoding="utf-8")
    return run_dir, weights, missing
