"""Generación de informes: consola, CSV y JSON."""

from __future__ import annotations

import csv
import json
import re

from .models import CRITERIA_NAMES, NOT_ANALYZED, ViabilityResult, rank_key

_VERDICT_ICON = {"VIABLE": "✅", "REVISAR": "🟡", "DESCARTAR": "❌", NOT_ANALYZED: "❔"}
# Dónde puede empezar una celda que la hoja de cálculo tome por fórmula: al principio del
# texto y tras «;» o salto de línea, porque el Excel en español parte ahí las líneas.
_FORMULA_START = re.compile(r'^(?=[\r\n])|(?:^|[;\r\n])(?=[ "]*[=+\-@\t])')


def print_report(results: list[ViabilityResult]) -> None:
    ranked = sorted(results, key=rank_key)
    print("\n" + "═" * 70)
    print(" RANKING DE VIABILIDAD — TERRENOS PARA PLANTA SOLAR (ANDALUCÍA)")
    print("═" * 70)
    for i, r in enumerate(ranked, 1):
        p = r.parcel
        icon = _VERDICT_ICON.get(r.verdict, "")
        tags = []
        if r.provisional:
            tags.append("provisional")
        if r.candidate:
            tags.append(
                "doble candidato" if len(r.candidate) > 1 else f"candidato {r.candidate[0]}"
            )
        if r.verification.get("status"):
            tags.append(f"ubicación {r.verification['status'].replace('_', ' ')}")
        extra = f"  [{' · '.join(tags)}]" if tags else ""
        score = "" if r.overall_score is None else f"  —  PUNTUACIÓN: {r.overall_score}/100"
        print(f"\n#{i}  {icon}  {r.verdict}{score}{extra}")
        print(f"    {p.title}  [{p.municipality}]")
        ha = f"{p.size_ha:.1f} ha" if p.size_ha else "¿? ha"
        price = f"{p.price_eur:,.0f} €".replace(",", ".") if p.price_eur else "s/precio"
        mw = f"~{r.potential_mw} MW" if r.potential_mw else ""
        print(f"    {ha} · {price} · {mw}  ({p.lat:.4f}, {p.lon:.4f})")
        if p.url:
            print(f"    {p.url}")
        for c in r.criteria:
            points = "no puntúa" if c.score is None else f"{c.score:>5}/100"
            print(f"      {c.name:<26} {_bar(c.score)} {points}  · {c.detail}")
        for n in r.notes:
            print(f"      ⚠ {n}")
    print("\n" + "═" * 70)
    viable = sum(1 for r in ranked if r.verdict == "VIABLE")
    review = sum(1 for r in ranked if r.verdict == "REVISAR")
    discard = sum(1 for r in ranked if r.verdict == "DESCARTAR")
    failed = sum(1 for r in ranked if r.verdict == NOT_ANALYZED)
    print(
        f" Total: {len(ranked)}  ·  ✅ Viables: {viable}  ·  🟡 Revisar: {review}"
        f"  ·  ❌ Descartar: {discard}" + (f"  ·  ❔ Sin analizar: {failed}" if failed else "")
    )
    print("═" * 70 + "\n")


def _bar(score: float | None, width: int = 10) -> str:
    if score is None:
        return "·" * width
    filled = int(round(score / 100 * width))
    return "█" * filled + "░" * (width - filled)


def _safe_cell(value):
    """Antepone un apóstrofo a lo que se ejecutaría como fórmula; los números no se tocan."""
    return _FORMULA_START.sub(r"\g<0>'", value) if isinstance(value, str) else value


def write_csv(results: list[ViabilityResult], path: str) -> None:
    ranked = sorted(results, key=rank_key)
    cols = [
        "rank",
        "verdict",
        "provisional",
        "score",
        "title",
        "municipality",
        "size_ha",
        "potential_mw",
        "price_eur",
        "price_per_m2",
        "lat",
        "lon",
        "coord_precision",
        "candidate",
        "verification",
        "ref_catastral",
        "url",
        "listed_ha",
        "doubt",
    ]
    crit_names = CRITERIA_NAMES
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols + crit_names + ["motivo"])
        for i, r in enumerate(ranked, 1):
            p = r.parcel
            row = [
                i,
                r.verdict,
                "" if r.error else "sí" if r.provisional else "no",
                r.overall_score,
                p.title,
                p.municipality,
                round(p.size_ha, 1) if p.size_ha else "",
                r.potential_mw or "",
                p.price_eur or "",
                round(p.price_per_m2, 1) if p.price_per_m2 else "",
                p.lat,
                p.lon,
                p.coord_precision or "desconocida",
                "+".join(r.candidate),
                r.verification.get("status", ""),
                p.ref_catastral,
                p.url,
                round(p.listed_m2 / 10_000, 1) if p.listed_m2 else "",
                p.doubt,
            ]
            by_name = {c.name: c.score for c in r.criteria}
            row += [by_name.get(n, "") for n in crit_names] + [r.error]
            w.writerow([_safe_cell(v) for v in row])


def write_json(results: list[ViabilityResult], path: str) -> None:
    ranked = sorted(results, key=rank_key)
    with open(path, "w", encoding="utf-8") as f:
        json.dump([r.to_dict() for r in ranked], f, ensure_ascii=False, indent=2)
