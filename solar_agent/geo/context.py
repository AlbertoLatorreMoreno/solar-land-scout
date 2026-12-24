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

from . import cache as _cache
from . import haversine_km, overpass_query

log = logging.getLogger(__name__)

# Radio de búsqueda de vías pecuarias alrededor de la parcela.
VIAS_RADIUS_M = 300
_VIA_NAME_RX = "Cañada|Cordel|Vereda|Colada"
_VIA_DESIGNATION_RX = "cañada|cordel|vereda|colada|pecuaria"


def _nearest_named(lat: float, lon: float, elements: list):
    best_d, best_name = None, ""
    for el in elements:
        c = el.get("center") or el
        if "lat" in c and "lon" in c:
            d = haversine_km(lat, lon, c["lat"], c["lon"])
            if best_d is None or d < best_d:
                best_d = d
                best_name = el.get("tags", {}).get("name", "")
    return best_d, best_name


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
    """
    return f"""
    [out:json][timeout:60];
    (
      way["waterway"="river"](around:1000,{lat},{lon});
      way["waterway"="stream"](around:500,{lat},{lon});
    );
    out center 60;
    (
      node["place"~"city|town|village"](around:{urban_radius_m},{lat},{lon});
    );
    out center 200;
    (
      way["highway"~"track|path|bridleway|unclassified"]["name"~"{_VIA_NAME_RX}",i](around:{vias_radius_m},{lat},{lon});
      way["designation"~"{_VIA_DESIGNATION_RX}",i](around:{vias_radius_m},{lat},{lon});
    );
    out center 30;
    """


def parse_context(lat: float, lon: float, elements: list[dict]) -> dict:
    """Convierte los elementos de Overpass en el resultado de contexto."""
    rivers = [e for e in elements if e.get("tags", {}).get("waterway") in ("river", "stream")]
    places = [e for e in elements if e.get("tags", {}).get("place") in ("city", "town", "village")]
    vias = [e for e in elements if _is_via_pecuaria(e)]
    river_km, _ = _nearest_named(lat, lon, rivers)
    urban_km, urban_name = _nearest_named(lat, lon, places)
    via_km, via_name = _nearest_named(lat, lon, vias)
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
    lotes de la calibración, que guarda exactamente lo mismo)."""
    return f"context:v3:{lat:.5f}:{lon:.5f}"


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
    except Exception as e:  # noqa: BLE001
        log.debug("Contexto OSM no disponible: %s", e)
        return {"ok": False, "error": str(e)}
    result = parse_context(lat, lon, data.get("elements", []))
    _cache.put_json(cfg, key, result)
    return result


def get_vias_pecuarias(lat: float, lon: float, cfg: dict) -> dict:
    """Vías pecuarias cercanas (best-effort vía OSM, cobertura PARCIAL).

    Las vías pecuarias son dominio público con servidumbre de paso: una planta
    no puede ocuparlas ni cerrarlas. La fuente autoritativa es la REVPA (Red de
    Vías Pecuarias de Andalucía); aquí solo se avisa si OSM las cartografía.
    Reutiliza la consulta de :func:`get_context` (sin llamadas extra).
    """
    ctx = get_context(lat, lon, cfg)
    if not ctx.get("ok"):
        return {"ok": False, "error": ctx.get("error", "")}
    return {"ok": True, "via_m": ctx.get("via_m"), "name": ctx.get("via_name", "")}
