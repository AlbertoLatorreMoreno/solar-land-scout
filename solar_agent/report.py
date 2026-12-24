"""Generación de informes: consola, CSV y JSON."""

from __future__ import annotations

import csv
import json

from .models import CRITERIA_NAMES, ViabilityResult, rank_key

_VERDICT_ICON = {"VIABLE": "✅", "REVISAR": "🟡", "DESCARTAR": "❌"}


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
        print(f"\n#{i}  {icon}  {r.verdict}  —  PUNTUACIÓN: {r.overall_score}/100{extra}")
        print(f"    {p.title}  [{p.municipality}]")
        ha = f"{p.size_ha:.1f} ha" if p.size_ha else "¿? ha"
        price = f"{p.price_eur:,.0f} €" if p.price_eur else "s/precio"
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
    print(
        f" Total: {len(ranked)}  ·  ✅ Viables: {viable}  ·  🟡 Revisar: {review}"
        f"  ·  ❌ Descartar: {discard}"
    )
    print("═" * 70 + "\n")


def _bar(score: float | None, width: int = 10) -> str:
    if score is None:
        return "·" * width
    filled = int(round(score / 100 * width))
    return "█" * filled + "░" * (width - filled)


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
    ]
    crit_names = CRITERIA_NAMES
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols + crit_names)
        for i, r in enumerate(ranked, 1):
            p = r.parcel
            row = [
                i,
                r.verdict,
                "sí" if r.provisional else "no",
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
            ]
            by_name = {c.name: c.score for c in r.criteria}
            row += [by_name.get(n, "") for n in crit_names]
            w.writerow(row)


def write_json(results: list[ViabilityResult], path: str) -> None:
    ranked = sorted(results, key=rank_key)
    with open(path, "w", encoding="utf-8") as f:
        json.dump([r.to_dict() for r in ranked], f, ensure_ascii=False, indent=2)
