"""Geometría plana mínima para polígonos (sin dependencias externas).

Las coordenadas van en grados como pares ``(lon, lat)`` (orden GeoJSON). Para
áreas y distancias se proyecta a metros con una aproximación equirectangular
local, más que suficiente a escala de parcela o de planta solar (error muy por
debajo del 1 % en Andalucía).

Un polígono se representa como una lista de anillos (exteriores e interiores,
en cualquier orientación): el test punto-en-polígono usa la regla par-impar,
que trata los huecos sin necesidad de distinguir el papel de cada anillo.
"""

from __future__ import annotations

import math
import random

Point = tuple[float, float]  # (lon, lat)
Ring = list[Point]

# Metros por grado sobre la esfera del radio medio terrestre (el mismo que usa
# ``haversine_km``), de modo que ambas medidas son coherentes.
M_PER_DEG = math.pi * 6_371_008.8 / 180.0


def _projector(lat0: float):
    kx = M_PER_DEG * math.cos(math.radians(lat0))
    return kx, M_PER_DEG


def close_ring(ring: Ring) -> Ring:
    """Devuelve el anillo cerrado (último vértice = primero)."""
    if ring and ring[0] != ring[-1]:
        return [*ring, ring[0]]
    return list(ring)


def assemble_rings(ways: list[Ring]) -> list[Ring]:
    """Une tramos abiertos (las vías de una relación multipolígono de OSM) en
    anillos cerrados uniendo extremos coincidentes. Los tramos ya cerrados se
    devuelven tal cual; los que no llegan a cerrar se descartan."""
    pending = [list(w) for w in ways if len(w) >= 2]
    rings: list[Ring] = []
    while pending:
        cur = pending.pop(0)
        while cur[0] != cur[-1]:
            for i, w in enumerate(pending):
                if w[0] == cur[-1]:
                    cur = cur + w[1:]
                elif w[-1] == cur[-1]:
                    cur = cur + w[-2::-1]
                elif w[-1] == cur[0]:
                    cur = w[:-1] + cur
                elif w[0] == cur[0]:
                    cur = w[:0:-1] + cur
                else:
                    continue
                pending.pop(i)
                break
            else:  # ningún tramo continúa el anillo: no cierra
                break
        if cur[0] == cur[-1] and len(cur) >= 4:
            rings.append(cur)
    return rings


def ring_area_m2(ring: Ring) -> float:
    """Área (m², sin signo) de un anillo, fórmula del área de Gauss."""
    if len(ring) < 3:
        return 0.0
    lat0 = sum(p[1] for p in ring) / len(ring)
    kx, ky = _projector(lat0)
    s = 0.0
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        s += (x1 * kx) * (y2 * ky) - (x2 * kx) * (y1 * ky)
    return abs(s) / 2.0


def polygon_area_ha(outers: list[Ring], inners: list[Ring] | None = None) -> float:
    """Área en hectáreas: suma de anillos exteriores menos los huecos."""
    a = sum(ring_area_m2(r) for r in outers) - sum(ring_area_m2(r) for r in inners or [])
    return max(a, 0.0) / 10_000.0


def ring_centroid(ring: Ring) -> Point:
    """Centroide (ponderado por área) de un anillo; media de vértices si es degenerado."""
    n = len(ring)
    if n == 0:
        raise ValueError("anillo vacío")
    lat0 = sum(p[1] for p in ring) / n
    lon0 = sum(p[0] for p in ring) / n
    kx, ky = _projector(lat0)
    pts = [((x - lon0) * kx, (y - lat0) * ky) for x, y in ring]
    a = cx = cy = 0.0
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        cross = x1 * y2 - x2 * y1
        a += cross
        cx += (x1 + x2) * cross
        cy += (y1 + y2) * cross
    if abs(a) < 1e-9:
        return lon0, lat0
    cx /= 3.0 * a
    cy /= 3.0 * a
    return lon0 + cx / kx, lat0 + cy / ky


def point_in_rings(lon: float, lat: float, rings: list[Ring]) -> bool:
    """Punto en polígono con la regla par-impar sobre todos los anillos."""
    inside = False
    for ring in rings:
        n = len(ring)
        j = n - 1
        for i in range(n):
            xi, yi = ring[i]
            xj, yj = ring[j]
            if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
                inside = not inside
            j = i
    return inside


def bbox(rings: list[Ring]) -> tuple[float, float, float, float]:
    """Caja envolvente ``(min_lon, min_lat, max_lon, max_lat)``."""
    xs = [p[0] for r in rings for p in r]
    ys = [p[1] for r in rings for p in r]
    return min(xs), min(ys), max(xs), max(ys)


def near_box(lon: float, lat: float, box: tuple, dist_m: float) -> bool:
    """Si el punto está en la caja de :func:`bbox` ampliada ``dist_m``: descarta rápido lo lejano."""
    kx, ky = _projector(lat)
    x0, y0, x1, y1 = box
    dx, dy = dist_m / kx, dist_m / ky
    return x0 - dx <= lon <= x1 + dx and y0 - dy <= lat <= y1 + dy


def boundary_distance_m(lon: float, lat: float, rings: list[Ring]) -> float:
    """Distancia (m) del punto al borde más cercano de los anillos."""
    kx, ky = _projector(lat)
    best = math.inf
    for ring in rings:
        n = len(ring)
        for i in range(n):
            x1, y1 = (ring[i][0] - lon) * kx, (ring[i][1] - lat) * ky
            x2, y2 = (ring[(i + 1) % n][0] - lon) * kx, (ring[(i + 1) % n][1] - lat) * ky
            dx, dy = x2 - x1, y2 - y1
            seg2 = dx * dx + dy * dy
            t = 0.0 if seg2 == 0 else max(0.0, min(1.0, -(x1 * dx + y1 * dy) / seg2))
            px, py = x1 + t * dx, y1 + t * dy
            best = min(best, math.hypot(px, py))
    return best


def path_distance_m(lon: float, lat: float, paths: list[Ring]) -> float:
    """Distancia (m) del punto al trazado abierto más cercano (un río, un camino, una línea)."""
    # Ida y vuelta, como un anillo: así no une los extremos en recto.
    return boundary_distance_m(lon, lat, [p + p[-2::-1] for p in paths])


def distance_to_polygon_m(lon: float, lat: float, rings: list[Ring]) -> float:
    """0 si el punto está dentro del polígono; si no, distancia a su borde (m)."""
    if point_in_rings(lon, lat, rings):
        return 0.0
    return boundary_distance_m(lon, lat, rings)


def interior_point(outers: list[Ring], rings: list[Ring] | None = None, grid: int = 25) -> Point:
    """Un punto interior representativo del polígono.

    Es el centroide del anillo exterior mayor si cae dentro del polígono (el
    caso normal). Si no —polígono en forma de «L», con huecos o de varias
    piezas—, el punto de una malla ``grid×grid`` sobre ese anillo que queda
    dentro y más lejos del borde.
    """
    rings = rings if rings is not None else outers
    main = max(outers, key=ring_area_m2)
    c = ring_centroid(main)
    if point_in_rings(c[0], c[1], rings):
        return c
    x0, y0, x1, y1 = bbox([main])
    best, best_d = None, -1.0
    for i in range(grid):
        for j in range(grid):
            x = x0 + (x1 - x0) * (i + 0.5) / grid
            y = y0 + (y1 - y0) * (j + 0.5) / grid
            if point_in_rings(x, y, rings):
                d = boundary_distance_m(x, y, rings)
                if d > best_d:
                    best, best_d = (x, y), d
    return best if best is not None else c


def random_point_in(
    rings: list[Ring], rng: random.Random, box: tuple | None = None, max_tries: int = 10_000
) -> Point:
    """Punto aleatorio uniforme (en grados) dentro del polígono, por rechazo."""
    x0, y0, x1, y1 = box or bbox(rings)
    for _ in range(max_tries):
        x, y = rng.uniform(x0, x1), rng.uniform(y0, y1)
        if point_in_rings(x, y, rings):
            return x, y
    raise RuntimeError("no se encontró un punto dentro del polígono")


def offset_point(lon: float, lat: float, dist_m: float, bearing_rad: float) -> Point:
    """Desplaza un punto ``dist_m`` metros en el rumbo dado (0 = norte)."""
    kx, ky = _projector(lat)
    return lon + dist_m * math.sin(bearing_rad) / kx, lat + dist_m * math.cos(bearing_rad) / ky
