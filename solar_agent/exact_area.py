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


def is_exact(area: float | None) -> bool:
    """¿Es una superficie copiada, y no redondeada?"""
    return round(area or 0) % 100 != 0


def by_chance(pool, area: float) -> float:
    """Cuántas parcelas de ``pool`` medirían ``area`` al metro por casualidad."""
    return sum(abs(p.area_m2 - area) <= 0.1 * area for p in pool) / (0.2 * area)


def _polygon_fits(ref: str, polygons: set[int], cat: dict[str, dict] | None) -> bool:
    """¿Es del polígono que da el texto? Vale el número antiguo si el Catastro lo conserva.

    Tras una renumeración queda como nombre de alguna parcela: «POLIGONO 45» en el 61.
    """
    if not polygons:
        return True
    if not re.fullmatch(r"\d{5}[A-Z]\d{8}", ref):
        return False
    if int(ref[6:9]) in polygons:
        return True
    old = re.compile(rf"POL[IÍ]GONO 0*(?:{'|'.join(map(str, sorted(polygons)))})")
    return any(
        r[:9] == ref[:9] and any(old.fullmatch(n.strip()) for n in d["names"])
        for r, d in (cat or {}).items()
    )


def _by_total(pool, area: float, spot, polygons, cat) -> list[str]:
    same = [p for p in pool if round(p.area_m2) == round(area)]
    if len(same) != 1 or not is_exact(area):
        return []
    found, near = same[0], pool
    if spot:
        away = math.dist((found.x, found.y), spot)
        if away > POINT_REACH:
            return []
        reach = max(away, 1000.0)
        near = [p for p in pool if math.dist((p.x, p.y), spot) <= reach]
    if by_chance(near, area) > CHANCE or not _polygon_fits(found.ref, polygons, cat):
        return []
    return [found.ref]


def _by_parts(pool, parts: list[float], area: float, spot, polygons, cat) -> list[str]:
    found, chance = {}, 1.0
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
    if not all(_polygon_fits(p.ref, polygons, cat) for p in several):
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
) -> list[str]:
    """La parcela que mide lo anunciado, o las que miden cada parte. ``[]`` si no es seguro.

    ``parts``: las superficies que da el texto, que pueden ser las de cada parcela.
    ``point``: el del mapa del anuncio, exacto o aproximado.
    """
    if not area:
        return []
    pool = [p for p in muni.parcels.values() if not is_public_domain(p.ref)]
    spot = to_utm(*point, muni.zone) if point else None
    return _by_total(pool, area, spot, polygons, cat) or _by_parts(
        pool, parts, area, spot, polygons, cat
    )
