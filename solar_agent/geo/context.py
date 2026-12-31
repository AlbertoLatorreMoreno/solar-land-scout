"""Contexto territorial de la parcela (OpenStreetMap / Overpass).

Una sola consulta Overpass por parcela devuelve:

* cauces de agua cercanos (ríos y arroyos) → acceso y aviso de inundabilidad;
* núcleos urbanos (city/town/village) → acceso y aviso de < 3 km;
* vías pecuarias cartografiadas (cañada/cordel/vereda/colada) → aviso.

Antes eran dos consultas (contexto + vías pecuarias); unirlas reduce a la
mitad las llamadas a Overpass, que es el servicio más lento e inestable.
"""

from __future__ import annotations

import logging
import math

from . import cache as _cache
from . import haversine_km, overpass_query, shapes

log = logging.getLogger(__name__)

# Radio de búsqueda de vías pecuarias alrededor de la parcela.
VIAS_RADIUS_M = 300
# Radio de búsqueda de ríos (el de arroyos es la mitad).
RIVER_RADIUS_M = 1000
# Holgura de la caja a la que se recorta el trazado de cauces y caminos.
_CROP_MARGIN_M = 100
_VIA_NAME_RX = "Cañada|Cordel|Vereda|Colada"
_VIA_DESIGNATION_RX = "cañada|cordel|vereda|colada|pecuaria"


def _nearest_named(lat: float, lon: float, elements: list):
    best_d, best_name = None, ""
    for el in elements:
        d = _distance_km(lat, lon, el)
        if d is not None and (best_d is None or d < best_d):
            best_d = d
            best_name = el.get("tags", {}).get("name", "")
    return best_d, best_name


def _distance_km(lat: float, lon: float, el: dict) -> float | None:
    """Kilómetros a un nodo o al TRAZADO de una vía, no al centro de su caja: un río largo que
    pasa a 50 m tiene el centro a kilómetros. ``None`` si no trae coordenadas."""
    if "lat" in el and "lon" in el:
        return haversine_km(lat, lon, el["lat"], el["lon"])
    # Overpass pone null en los vértices que quedan fuera de la caja: ahí se corta el trazado.
    paths: list[shapes.Ring] = [[]]
    for p in el.get("geometry") or []:
        if p:
            paths[-1].append((p["lon"], p["lat"]))
        elif paths[-1]:
            paths.append([])
    paths = [p for p in paths if p]
    return shapes.path_distance_m(lon, lat, paths) / 1000 if paths else None


def _crop_box(lat: float, lon: float, half_m: float) -> str:
    """Caja ``sur,oeste,norte,este`` de lado ``2·half_m`` centrada en el punto."""
    dy = half_m / shapes.M_PER_DEG
    dx = dy / math.cos(math.radians(lat))
    return f"{lat - dy:.5f},{lon - dx:.5f},{lat + dy:.5f},{lon + dx:.5f}"


def _is_via_pecuaria(el: dict) -> bool:
    """True para caminos con nombre/designación de vía pecuaria.

    Excluye los cauces («Arroyo de la Cañada» es un arroyo, no una vía).
    """
    tags = el.get("tags", {})
    if "waterway" in tags or not ("highway" in tags or "designation" in tags):
        return False
    name = tags.get("name", "").lower()
    desig = tags.get("designation", "").lower()
    return any(w in name for w in ("cañada", "cordel", "vereda", "colada")) or any(
        w in desig for w in ("cañada", "cordel", "vereda", "colada", "pecuaria")
    )


def build_context_query(
    lat: float, lon: float, urban_radius_m: int, vias_radius_m: int = VIAS_RADIUS_M
) -> str:
    """Consulta Overpass única: cauces + núcleos + vías pecuarias.

    Los límites de ``out`` son holgados a propósito: Overpass recorta por id,
    no por distancia, y un límite bajo podía dejar fuera el cauce o el núcleo
    más cercano en zonas densas.

    De cauces y caminos se pide el trazado (``geom``), recortado a una caja que
    contiene todo el radio de búsqueda: la distancia se mide hasta él.
    """
    river_box = _crop_box(lat, lon, RIVER_RADIUS_M + _CROP_MARGIN_M)
    vias_box = _crop_box(lat, lon, vias_radius_m + _CROP_MARGIN_M)
    return f"""
    [out:json][timeout:60];
    (
      way["waterway"="river"](around:{RIVER_RADIUS_M},{lat},{lon});
      way["waterway"="stream"](around:{RIVER_RADIUS_M // 2},{lat},{lon});
    );
    out tags geom({river_box}) 60;
    (
      node["place"~"city|town|village"](around:{urban_radius_m},{lat},{lon});
    );
    out 200;
    (
      way["highway"~"track|path|bridleway|unclassified"]["name"~"{_VIA_NAME_RX}",i](around:{vias_radius_m},{lat},{lon});
      way["designation"~"{_VIA_DESIGNATION_RX}",i](around:{vias_radius_m},{lat},{lon});
    );
    out tags geom({vias_box}) 30;
    """


def parse_context(lat: float, lon: float, elements: list[dict]) -> dict:
    """Convierte los elementos de Overpass en el resultado de contexto."""
    rivers = [e for e in elements if e.get("tags", {}).get("waterway") in ("river", "stream")]
    places = [e for e in elements if e.get("tags", {}).get("place") in ("city", "town", "village")]
    vias = [e for e in elements if _is_via_pecuaria(e)]
    river_km, _ = _nearest_named(lat, lon, rivers)
    urban_km, urban_name = _nearest_named(lat, lon, places)
    via_km, via_name = _nearest_named(lat, lon, vias)
    if via_km is None and vias:  # un tramo recto cruza la caja sin ningún vértice en ella
        via_km, via_name = VIAS_RADIUS_M / 1000, vias[0].get("tags", {}).get("name", "")
    return {
        "ok": True,
        "river_km": river_km,
        "urban_km": urban_km,
        "urban_name": urban_name,
        "via_m": round(via_km * 1000) if via_km is not None else None,
        "via_name": via_name,
    }


def cache_key(lat: float, lon: float) -> str:
    """Clave de caché del contexto de un punto (la comparte la precarga por
    lotes de la calibración, que guarda exactamente lo mismo).

    «v4»: hasta la v3 la distancia al cauce y a la vía se medía al centro de su caja."""
    return f"context:v4:{lat:.5f}:{lon:.5f}"


def urban_radius_m(cfg: dict) -> int:
    """Radio de búsqueda de núcleos urbanos (algo más que el útil)."""
    return int(cfg["thresholds"]["urban"]["max_useful_km"] * 1000) + 5000


def get_context(lat: float, lon: float, cfg: dict) -> dict:
    """Distancia a cauces, al núcleo urbano más cercano y a vías pecuarias."""
    key = cache_key(lat, lon)
    cached = _cache.get_json(cfg, key, ttl_days=30)
    if cached is not None:
        return cached

    try:
        data = overpass_query(build_context_query(lat, lon, urban_radius_m(cfg)), cfg)
        if "elements" not in data:
            raise ValueError("Overpass contesta sin la lista de elementos")
    except Exception as e:  # noqa: BLE001
        log.debug("Contexto OSM no disponible: %s", e)
        return {"ok": False, "error": str(e)}
    result = parse_context(lat, lon, data["elements"])
    _cache.put_json(cfg, key, result)
    return result


def get_vias_pecuarias(lat: float, lon: float, cfg: dict) -> dict:
    """Vías pecuarias cercanas según OSM (cobertura PARCIAL), por si el inventario falla.

    Las vías pecuarias son dominio público con servidumbre de paso: una planta
    no puede ocuparlas ni cerrarlas. Manda el inventario oficial de la Junta
    (:func:`solar_agent.geo.entorno.nearest_way`); esto solo lo sustituye.
    Reutiliza la consulta de :func:`get_context` (sin llamadas extra).
    """
    ctx = get_context(lat, lon, cfg)
    if not ctx.get("ok"):
        return {"ok": False, "error": ctx.get("error", "")}
    return {"ok": True, "via_m": ctx.get("via_m"), "name": ctx.get("via_name", "")}
