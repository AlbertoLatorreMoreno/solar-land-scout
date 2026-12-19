"""Generación de informes: consola, CSV y JSON."""

from __future__ import annotations

import csv
import json

from .models import ViabilityResult

_VERDICT_ICON = {"VIABLE": "✅", "REVISAR": "🟡", "DESCARTAR": "❌"}


def print_report(results: list[ViabilityResult]) -> None:
    ranked = sorted(results, key=lambda r: r.overall_score, reverse=True)
    print("\n" + "═" * 70)
    print(" RANKING DE VIABILIDAD — TERRENOS PARA PLANTA SOLAR (ANDALUCÍA)")
    print("═" * 70)
    for i, r in enumerate(ranked, 1):
        p = r.parcel
        icon = _VERDICT_ICON.get(r.verdict, "")
        print(f"\n#{i}  {icon}  {r.verdict}  —  PUNTUACIÓN: {r.overall_score}/100")
        print(f"    {p.title}  [{p.municipality}]")
        ha = f"{p.size_ha:.1f} ha" if p.size_ha else "¿? ha"
        price = f"{p.price_eur:,.0f} €" if p.price_eur else "s/precio"
        mw = f"~{r.potential_mw} MW" if r.potential_mw else ""
        print(f"    {ha} · {price} · {mw}  ({p.lat:.4f}, {p.lon:.4f})")
        if p.url:
            print(f"    {p.url}")
        for c in r.criteria:
            bar = _bar(c.score)
            print(f"      {c.name:<26} {bar} {c.score:>5}/100  · {c.detail}")
        for n in r.notes:
            print(f"      ⚠ {n}")
    print("\n" + "═" * 70)
    viable = sum(1 for r in ranked if r.verdict == "VIABLE")
    review = sum(1 for r in ranked if r.verdict == "REVISAR")
    discard = sum(1 for r in ranked if r.verdict == "DESCARTAR")
    print(
        f" Total: {len(ranked)}  ·  ✅ Viables: {viable}  ·  🟡 Revisar: {review}"
        f"  ·  ❌ Descartar: {discard}"
    )
    print("═" * 70 + "\n")


def _bar(score: float, width: int = 10) -> str:
    filled = int(round(score / 100 * width))
    return "█" * filled + "░" * (width - filled)


def write_csv(results: list[ViabilityResult], path: str) -> None:
    ranked = sorted(results, key=lambda r: r.overall_score, reverse=True)
    cols = [
        "rank",
        "verdict",
        "score",
        "title",
        "municipality",
        "size_ha",
        "potential_mw",
        "price_eur",
        "price_per_m2",
        "lat",
        "lon",
        "url",
    ]
    crit_names = [c.name for c in ranked[0].criteria] if ranked else []
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols + crit_names)
        for i, r in enumerate(ranked, 1):
            p = r.parcel
            row = [
                i,
                r.verdict,
                r.overall_score,
                p.title,
                p.municipality,
                round(p.size_ha, 1) if p.size_ha else "",
                r.potential_mw or "",
                p.price_eur or "",
                round(p.price_per_m2, 1) if p.price_per_m2 else "",
                p.lat,
                p.lon,
                p.url,
            ]
            row += [c.score for c in r.criteria]
            w.writerow(row)


def write_json(results: list[ViabilityResult], path: str) -> None:
    ranked = sorted(results, key=lambda r: r.overall_score, reverse=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump([r.to_dict() for r in ranked], f, ensure_ascii=False, indent=2)
