"""Parcelas señaladas por superficies que coinciden con el Catastro metro a metro.

Quien anuncia suele copiar la superficie de la sede del Catastro: «59.647 m²» no se
escribe a ojo. Pero en un municipio con miles de parcelas otra puede medir lo mismo por
casualidad, así que se calcula cuántas se esperarían (:func:`by_chance`) y solo cuenta
la coincidencia que el azar no explica.
"""

from __future__ import annotations

import math
import re

from .geo.catastro_atom import Municipality, is_public_domain, to_utm

CHANCE = 0.01  # parcelas iguales por azar que se admiten, para una superficie sola
CHANCE_PARTS = 0.001  # …y para que acierten a la vez todas las partes de una finca
POINT_REACH = 5000.0  # más lejos del punto del anuncio, la coincidencia no convence
PARTS_REACH = 2000.0  # entre las parcelas de una misma finca
PARTS_TOLERANCE = 0.10  # lo que suman las partes, frente al total anunciado
MAIN_PART = 0.90  # del total: una sola parcela así ya sitúa la finca y mide lo suyo (±10 %)


def is_exact(area: float | None) -> bool:
    """¿Es una superficie copiada, y no redondeada?"""
    return round(area or 0) % 100 != 0


def by_chance(pool, area: float) -> float:
    """Cuántas parcelas de ``pool`` medirían ``area`` al metro por casualidad."""
    return sum(abs(p.area_m2 - area) <= 0.1 * area for p in pool) / (0.2 * area)


def _in_polygons(pool, polygons: set[int], cat: dict[str, dict] | None) -> list:
    """Las del polígono que da el texto. Vale el número antiguo si el Catastro lo conserva.

    Tras una renumeración queda como nombre de alguna parcela: «POLIGONO 45» en el 61.
    """
    if not polygons:
        return pool
    old = re.compile(rf"POL[IÍ]GONO 0*(?:{'|'.join(map(str, sorted(polygons)))})")
    now = {
        r[:9] for r, d in (cat or {}).items() if any(old.fullmatch(n.strip()) for n in d["names"])
    }
    return [
        p
        for p in pool
        if re.fullmatch(r"\d{5}[A-Z]\d{8}", p.ref)
        and (int(p.ref[6:9]) in polygons or p.ref[:9] in now)
    ]


def _by_total(pool, area: float, spot, polygons, cat, named) -> list[str]:
    same = [p for p in pool if round(p.area_m2) == round(area)]
    if len(same) != 1 or not is_exact(area) or not _in_polygons(same, polygons, cat):
        return []
    found, near = same[0], pool
    # Si lleva el paraje del texto, el azar solo pudo elegir entre las que lo llevan, y da
    # igual dónde pusiera el portal el punto.
    if found.ref in named and by_chance([p for p in pool if p.ref in named], area) <= CHANCE:
        return [found.ref]
    if spot:
        away = math.dist((found.x, found.y), spot)
        if away > POINT_REACH:
            return []
        reach = max(away, 1000.0)
        near = [p for p in pool if math.dist((p.x, p.y), spot) <= reach]
    return [found.ref] if by_chance(near, area) <= CHANCE else []


def _by_parts(pool, parts: list[float], area: float, spot, polygons, cat) -> list[str]:
    found, chance = {}, 1.0
    pool = _in_polygons(pool, polygons, cat)
    for part in parts:
        if not is_exact(part) or part > 0.99 * area:
            continue
        same = [p for p in pool if round(p.area_m2) == round(part)]
        if len(same) != 1:
            return []  # faltaría una parte: no se puede dar la finca por completa
        found[same[0].ref] = same[0]
        chance *= by_chance(pool, part)
    several = list(found.values())
    if len(several) < 2 or chance > CHANCE_PARTS:
        return []
    if abs(sum(p.area_m2 for p in several) - area) > PARTS_TOLERANCE * area:
        return []
    spread = max(math.dist((a.x, a.y), (b.x, b.y)) for a in several for b in several)
    if spread > PARTS_REACH:
        return []
    # El punto de un portal puede estar muy lejos: si el texto da el polígono, manda él.
    if spot and not polygons and min(math.dist((p.x, p.y), spot) for p in several) > POINT_REACH:
        return []
    return [p.ref for p in sorted(several, key=lambda p: (-p.area_m2, p.ref))]


def same_areas(
    muni: Municipality,
    area: float | None,
    parts: list[float],
    *,
    point: tuple[float, float] | None = None,
    polygons: set[int] = frozenset(),
    cat: dict[str, dict] | None = None,
    named: set[str] = frozenset(),
) -> list[str]:
    """La parcela que mide lo anunciado, o las que miden cada parte. ``[]`` si no es seguro.

    Si no están todas las partes, vale la que es casi toda la finca (``MAIN_PART``).

    ``parts``: las superficies que da el texto, que pueden ser las de cada parcela.
    ``point``: el del mapa del anuncio, exacto o aproximado.
    ``named``: las parcelas que llevan el paraje del texto.
    """
    if not area:
        return []
    pool = [p for p in muni.parcels.values() if not is_public_domain(p.ref)]
    spot = to_utm(*point, muni.zone) if point else None
    found = _by_total(pool, area, spot, polygons, cat, named) or _by_parts(
        pool, parts, area, spot, polygons, cat
    )
    main = [p for p in parts if MAIN_PART * area <= p < area - 1 and is_exact(p)]
    if not found and len(main) == 1:
        found = _by_total(pool, main[0], spot, polygons, cat, named)
    return found
