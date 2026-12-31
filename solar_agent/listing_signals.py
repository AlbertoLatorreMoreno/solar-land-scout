"""Pruebas que trae la ficha de un portal además del texto: su punto y sus planos.

===========  ==============================================================
``punto``    metros de la parcela al punto que el anunciante da por exacto
``zona``     metros al punto cuando el portal avisa de que es aproximado
``forma``    parecido con la finca dibujada en el plano (:mod:`.geo.plan_shape`)
``vecinas``  coincidencia de sus números y los de alrededor con los del plano,
             que lee el agente (:mod:`.agents.clues`)
``entorno``  puesta donde el plano dibuja la finca, lo de alrededor es lo mismo
             que en la ortofoto o en las lindes (:mod:`.geo.plan_context`)
``poligono`` si es del polígono que da el anuncio, cuando no dice la parcela
===========  ==============================================================

Se miran en todas las parcelas del municipio y entran en la ficha de pruebas
(:mod:`solar_agent.evidence`) como las demás: lo que pesa cada una depende de
cuántas parcelas de ese municipio la cumplen igual de bien. ``entorno`` es la
excepción: cuesta una ortofoto por parcela, así que solo se mira en las finalistas, y lo
que acierta por azar (``WEIGHTS_U``) está medido aparte, con planos de respuesta conocida.

Además, si los planos señalan varias parcelas que juntas miden lo anunciado, la finca
es ese conjunto (:func:`plan_group`).

Los pesos (``WEIGHTS_M``) están **puestos a mano**: aún no hay anuncios con verdad
conocida bastantes para ajustarlos. Son prudentes a propósito. Un punto «exacto»
puede estar a kilómetros (lo pone quien anuncia, a veces es solo la dirección) y un
plano puede enseñar una sola de las parcelas que se venden, o ninguna.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field

from .geo.catastro_atom import (
    CadParcel,
    Municipality,
    _dist_point_segment,
    _near_segments,
    _segments,
    is_public_domain,
    to_utm,
)
from .geo.plan_shape import outline, overlap, shape_scores

POINT_EXACT = "exacto"
POINT_AREA = "oculto"

FEATURES = ("punto", "zona", "forma", "vecinas", "entorno", "poligono")
LEVELS = {
    "punto": ("dentro", "<=50", "<=250", "<=1000", ">1000"),
    "zona": ("<=1000", "<=2500", "<=5000", ">5000"),
    "forma": (">=0.90", ">=0.85", ">=0.80", ">=0.70", "<0.70"),
    "vecinas": (">=0.60", ">=0.40", ">=0.25", "<0.25"),
    "entorno": ("si", "algo", "no"),
    "poligono": ("si", "no"),
}
WEIGHTS_M = {
    "punto": {"dentro": 0.45, "<=50": 0.1, "<=250": 0.08, "<=1000": 0.07, ">1000": 0.3},
    "zona": {"<=1000": 0.3, "<=2500": 0.4, "<=5000": 0.15, ">5000": 0.15},
    "forma": {">=0.90": 0.35, ">=0.85": 0.2, ">=0.80": 0.1, ">=0.70": 0.1, "<0.70": 0.25},
    "vecinas": {">=0.60": 0.35, ">=0.40": 0.25, ">=0.25": 0.12, "<0.25": 0.28},
    "entorno": {"si": 0.55, "algo": 0.2, "no": 0.25},
    "poligono": {"si": 0.85, "no": 0.15},
}
# De 644 parcelas equivocadas colocadas en planos de respuesta conocida, ninguna llegó a
# «si» y siete a «algo». Son las cotas superiores al 95 %, no las frecuencias.
WEIGHTS_U = {"entorno": {"si": 0.005, "algo": 0.02, "no": 0.975}}
POINT_REACH = 1000.0
WAY_GAP = 12.0  # dos fincas separadas por un camino también se ven vecinas en el plano
SURE_SHAPE = 0.85  # parecido para que un plano señale una parcela de un grupo
LIKE_SHAPE = 0.80  # …para ser rival suya, o para señalarla si el agente leyó su número


@dataclass
class PlanNumbers:
    """Lo que el agente lee en un plano: números de parcela, sin interpretar."""

    polygon: str = ""
    inside: list[int] = field(default_factory=list)  # dentro de lo resaltado
    around: list[int] = field(default_factory=list)  # tocando lo resaltado


@dataclass
class Signals:
    """Lo que trae el anuncio aparte del texto."""

    point: tuple[float, float] | None = None
    point_kind: str = ""  # POINT_EXACT, POINT_AREA o "" (no se usa)
    shapes: list[list[int]] = field(default_factory=list)  # siluetas de cada plano
    numbers: list[PlanNumbers] = field(default_factory=list)
    around: dict[str, str] = field(default_factory=dict)  # parcela → nivel de «entorno»
    polygons: set[int] = field(default_factory=set)  # «Polígono 37», sin parcela

    def __bool__(self) -> bool:
        return bool(
            (self.point and self.point_kind) or self.shapes or self.numbers or self.polygons
        )


def contradicted(levels: dict[str, str]) -> bool:
    """¿Niegan a esta parcela a la vez la superficie y el punto del propio anuncio?

    Un plano puede enseñar una sola de las parcelas de un lote, y entonces la
    superficie no cuadra. Pero si tampoco está donde dice el anuncio, el parecido de
    la forma no basta para darla por buena: que lo mire una persona.
    """
    if levels.get("superficie") != ">50%" or not any(f in levels for f in FEATURES):
        return False
    near = levels.get("punto", ">1000") != ">1000" or levels.get("zona") in ("<=1000", "<=2500")
    return not near


_HERE = {
    "paraje": ("dentro", "<=250", "<=1000"),
    "vecino": ("si",),
    "distancia": ("<=250", "<=500", "<=1000"),
    "punto": ("dentro", "<=50", "<=250", "<=1000"),
    "zona": ("<=1000", "<=2500"),
}


def unplaced(levels: dict[str, str]) -> bool:
    """¿Desmiente la superficie a esta parcela sin que nada del anuncio la sitúe aquí?

    «Polígono 6, parcela 12» existe en casi todos los municipios: si mide otra cosa y ni el
    paraje, ni los caminos, ni el punto son de aquí, lo que está mal puede ser el municipio.
    """
    here = any(levels.get(feature) in near for feature, near in _HERE.items())
    return levels.get("superficie") == ">50%" and not here


def backed(levels: dict[str, str]) -> bool:
    """¿Apoya el propio anuncio a esta parcela, con su superficie o con su punto exacto?

    La finca de al lado comparte con la que se vende el paraje, los caminos y el cultivo:
    solo las distinguen lo que miden y dónde están.
    """
    return levels.get("superficie", ">50%") != ">50%" or levels.get("punto") == "dentro"


# ── Punto ────────────────────────────────────────────────────────────


def _inside(p, x: float, y: float) -> bool:
    odd = False
    for (x1, y1), (x2, y2) in _segments(p):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            odd = not odd
    return odd


def point_distances(muni: Municipality, lat: float, lon: float) -> dict[str, float]:
    """Metros del punto al borde de cada parcela (0 si cae dentro), hasta ``POINT_REACH``."""
    x, y = to_utm(lat, lon, muni.zone)
    out = {}
    for ref in muni._in_box(x - POINT_REACH, y - POINT_REACH, x + POINT_REACH, y + POINT_REACH):
        p = muni.parcels[ref]
        x0, y0, x1, y1 = p.bbox
        away = math.hypot(max(x0 - x, 0, x - x1), max(y0 - y, 0, y - y1))
        if away > POINT_REACH or is_public_domain(ref):
            continue
        if away <= 250:  # más lejos, la caja basta para saber el nivel
            inside = away == 0 and _inside(p, x, y)
            away = (
                0.0 if inside else min(_dist_point_segment((x, y), a, b) for a, b in _segments(p))
            )
        out[ref] = away
    return out


def outside(muni: Municipality, signals: Signals) -> bool:
    """¿Cae el punto del anuncio fuera del término, a más de ``POINT_REACH`` de sus parcelas?

    Aunque sea aproximado o de la dirección de quien vende, cae en el municipio: los
    portales sacan de él uno del otro.
    """
    if not (signals.point and signals.point_kind):
        return False
    x, y = to_utm(*signals.point, muni.zone)
    box = (x - POINT_REACH, y - POINT_REACH, x + POINT_REACH, y + POINT_REACH)
    return not muni._in_box(*box)


def point_level(dist: float | None) -> str:
    if dist is None:
        return ">1000"
    if dist == 0:
        return "dentro"
    return "<=50" if dist <= 50 else "<=250" if dist <= 250 else "<=1000"


# ── Vecinas ──────────────────────────────────────────────────────────


def _number(ref: str) -> int | None:
    """Número de parcela, si la referencia es de formato rústico."""
    return int(ref[9:]) if ref[:5].isdigit() and ref[5].isalpha() and ref[6:].isdigit() else None


def _side_by_side(p: CadParcel, q: CadParcel, g: float = WAY_GAP) -> bool:
    """¿Se tocan, o solo las separa un camino?"""
    x0, y0, x1, y1 = p.bbox
    bx0, by0, bx1, by1 = q.bbox
    if bx0 > x1 + g or bx1 < x0 - g or by0 > y1 + g or by1 < y0 - g:
        return False
    ps = _near_segments(p, (bx0 - g, by0 - g, bx1 + g, by1 + g))
    qs = _near_segments(q, (x0 - g, y0 - g, x1 + g, y1 + g))
    return any(_dist_point_segment(a, *s) <= g for a, _ in ps for s in qs) or any(
        _dist_point_segment(a, *s) <= g for a, _ in qs for s in ps
    )


def _around(muni: Municipality, ref: str) -> set[str]:
    """Parcelas pegadas a ``ref`` o al otro lado de un camino (sin caminos ni arroyos)."""
    p = muni.parcels[ref]
    x0, y0, x1, y1 = p.bbox
    g = WAY_GAP
    return {
        r
        for r in muni._in_box(x0 - g, y0 - g, x1 + g, y1 + g)
        if r != ref and not is_public_domain(r) and _side_by_side(p, muni.parcels[r])
    }


def numbers_around(muni: Municipality, ref: str) -> set[int]:
    """Números de las parcelas pegadas a ``ref`` o al otro lado de un camino."""
    return {n for r in _around(muni, ref) if (n := _number(r)) is not None}


def neighbour_scores(muni: Municipality, read: PlanNumbers) -> dict[str, float]:
    """Coincidencia (F1) de los números del plano con los de cada parcela y su alrededor.

    Las que no salen comparten a lo sumo un número suelto.
    """
    around, inside = set(read.around), set(read.inside)
    if len(around) + len(inside) < 3:
        return {}
    by_number: dict[int, list[str]] = {}
    for ref in muni.parcels:
        n = _number(ref)
        if n in around and not is_public_domain(ref):
            by_number.setdefault(n, []).append(ref)
    # Cuántos números del plano puede tener cerca cada una, mirando solo las cajas.
    near: Counter = Counter()
    g = WAY_GAP
    for refs in by_number.values():
        touched = set()
        for r in refs:
            x0, y0, x1, y1 = muni.parcels[r].bbox
            for q in muni._in_box(x0 - g, y0 - g, x1 + g, y1 + g):
                a0, b0, a1, b1 = muni.parcels[q].bbox
                if a0 <= x1 + g and a1 >= x0 - g and b0 <= y1 + g and b1 >= y0 - g:
                    touched.add(q)
        near.update(touched)
    enough = max(2, math.ceil(0.3 * max(near.values(), default=0)))
    out = {}
    for ref, hits in near.items():
        own = _number(ref)
        if hits < enough or own is None or is_public_domain(ref):
            continue
        have = numbers_around(muni, ref)
        got = len(have & around) + (own in inside)
        total = len(have) + len(around) + (2 if own in inside else 1 if inside else 0)
        out[ref] = 2 * got / total if total else 0.0
    return out


# ── Varias parcelas ──────────────────────────────────────────────────


def _refs_read(muni: Municipality, read: PlanNumbers) -> set[str]:
    """Parcelas de los números que el agente leyó dentro de lo resaltado, si leyó el polígono."""
    if not read.polygon:
        return set()
    tails = {f"{int(read.polygon):03d}{n:05d}" for n in read.inside}
    return {r for r in muni.parcels if _number(r) is not None and r[6:] in tails}


def _one_per_plan(muni: Municipality, signals: Signals, read: set[str]) -> set[str]:
    """Un plano por parcela: las que se parecen cada una a un plano y están pegadas.

    Se usan todos los planos que se pueda. Solo vale si en el municipio hay un único
    conjunto así, contando las que se parecen algo menos: dos bancales vecinos suelen
    tener casi la misma forma, y entonces el plano no dice cuál de los dos es.
    """
    likes = [shape_scores(muni, shapes) for shapes in signals.shapes]
    by_plan = [{r for r, v in alike.items() if v >= LIKE_SHAPE} for alike in likes]
    pool = set().union(*by_plan)
    near: dict[str, set[str]] = {}
    # Se crece de vecina en vecina: {(plano, parcela), …}, cada plano una sola vez.
    groups = {frozenset([(i, r)]) for i, refs in enumerate(by_plan) for r in refs}
    best: set[frozenset] = set()
    for _ in by_plan[1:]:
        grown = set()
        for g in groups:
            plans, refs = {i for i, _ in g}, {r for _, r in g}
            for r in refs:
                if r not in near:
                    near[r] = _around(muni, r) & pool
                for q in near[r] - refs:
                    grown |= {
                        g | {(i, q)} for i, ok in enumerate(by_plan) if i not in plans and q in ok
                    }
        groups, best = grown, grown or best
    if len({frozenset(r for _, r in g) for g in best}) != 1:
        return set()
    sure = any(all(r in read or likes[i][r] >= SURE_SHAPE for i, r in g) for g in best)
    return {r for _, r in best.pop()} if sure else set()


def _all_in_one(muni: Municipality, signals: Signals, read: set[str]) -> set[str]:
    """Un plano con todas: los números leídos dentro, si juntas tienen la forma del plano.

    El agente lee a menudo algún número de una vecina: por sí solos no bastan. Tampoco
    si el conjunto se parece más al plano sin una de ellas: es que esa sobra.
    """
    if len(read) < 2 or not signals.shapes:
        return set()
    seen, todo = set(), [min(read)]
    while todo:
        r = todo.pop()
        if r not in seen:
            seen.add(r)
            todo += (_around(muni, r) & read) - seen
    if seen != read:
        return set()

    def alike(refs: set[str]) -> float:
        whole = outline([ring for r in refs for ring in muni.parcels[r].rings])
        return max(overlap(whole or 0, s) for shapes in signals.shapes for s in shapes)

    whole = alike(read)
    return read if whole >= SURE_SHAPE and all(alike(read - {r}) < whole for r in read) else set()


def plan_group(muni: Municipality, signals: Signals, area_m2: float | None,
               tolerance: float) -> list[str]:  # fmt: skip
    """Las parcelas que señalan los planos, si se venden juntas; de mayor a menor.

    Muchas fincas son varias parcelas catastrales, y el anuncio trae un plano de cada
    una o uno con todas resaltadas. Se dan por buenas si están pegadas (o las separa un
    camino) y sus superficies suman la anunciada. La suma confirma el conjunto, no lo
    elige: si sobra una parcela o hay más de un conjunto posible, ``[]``.
    """
    if not area_m2 or not signals.shapes:
        return []

    def fits(refs) -> bool:
        return abs(sum(muni.parcels[r].area_m2 for r in refs) - area_m2) <= tolerance * area_m2

    read = set().union(*(_refs_read(muni, n) for n in signals.numbers))
    single, joint = _one_per_plan(muni, signals, read), _all_in_one(muni, signals, read)
    if any(fits(joint - {r}) for r in joint):
        joint = set()  # la superficie no distingue si esa parcela es de la finca o se leyó de más
    found = {frozenset(g) for g in (single, joint) if fits(g) and not any(fits([r]) for r in g)}
    if len(found) != 1:
        return []
    return sorted(found.pop(), key=lambda r: (-muni.parcels[r].area_m2, r))


# ── Niveles ──────────────────────────────────────────────────────────


def _floor(value: float, levels: tuple[str, ...]) -> str:
    """El primer nivel «>=x» que se alcanza; si ninguno, el último."""
    return next((lv for lv in levels[:-1] if value >= float(lv[2:])), levels[-1])


def _polygon(ref: str) -> int | None:
    """El polígono de una parcela rústica; None si es urbana."""
    return int(ref[6:9]) if re.fullmatch(r"\d{5}[A-Z]\d{8}", ref) else None


def signal_levels(muni: Municipality, signals: Signals):
    """Función ``ref → {prueba: nivel}`` con las pruebas que tiene este anuncio."""
    parts = {}
    if signals.point and signals.point_kind == POINT_EXACT:
        dist = point_distances(muni, *signals.point)
        if dist:  # si no hay ninguna parcela cerca, el punto no es de este municipio
            parts["punto"] = lambda ref: point_level(dist.get(ref))
    elif signals.point and signals.point_kind == POINT_AREA:
        x, y = to_utm(*signals.point, muni.zone)

        def zone(ref: str) -> str:
            p = muni.parcels[ref]
            d = math.hypot(p.x - x, p.y - y)
            return next((lv for lv in LEVELS["zona"][:-1] if d <= float(lv[2:])), ">5000")

        parts["zona"] = zone
    if signals.shapes:
        alike = shape_scores(muni, [s for plan in signals.shapes for s in plan])
        parts["forma"] = lambda ref: _floor(alike.get(ref, 0.0), LEVELS["forma"])
    if any(_polygon(r) in signals.polygons for r in muni.parcels):
        parts["poligono"] = lambda ref: "si" if _polygon(ref) in signals.polygons else "no"
    reads = [s for s in (neighbour_scores(muni, n) for n in signals.numbers) if s]
    if reads:
        parts["vecinas"] = lambda ref: _floor(
            max(s.get(ref, 0.0) for s in reads), LEVELS["vecinas"]
        )
    return lambda ref: {f: level(ref) for f, level in parts.items()}
