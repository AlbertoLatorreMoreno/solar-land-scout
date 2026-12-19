"""Cruce con espacios protegidos.

Proveedor primario: servicio oficial ArcGIS REST de la Agencia Europea de
Medio Ambiente (EEA) con la Red Natura 2000 (Directiva Hábitats + Aves).
Respaldo: OpenStreetMap (Overpass) si el servicio oficial no responde.
"""

from __future__ import annotations

import logging

from . import cache as _cache
from . import haversine_km, http_get, overpass_query

log = logging.getLogger(__name__)

# Capa 2 del MapServer = sitios de ambas directivas (Hábitats + Aves).
_EEA_LAYER = 2
_SITETYPE = {  # según codificación estándar de Natura 2000
    "A": "ZEPA (Aves)",
    "B": "LIC/ZEC (Hábitats)",
    "C": "ZEPA + LIC/ZEC",
}


def _eea_query(lat: float, lon: float, cfg: dict, distance_m: float = 0.0) -> list[dict]:
    """Consulta el servicio EEA para sitios que intersecan el punto o que
    están dentro de `distance_m` metros. Devuelve lista de atributos."""
    base = cfg["apis"]["natura_eea_base"].rstrip("/")
    url = f"{base}/{_EEA_LAYER}/query"
    params = {
        "geometry": f"{lon},{lat}",
        "geometryType": "esriGeometryPoint",
        "inSR": 4326,
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": "SITENAME,SITECODE,SITETYPE",
        "returnGeometry": "false",
        "f": "json",
    }
    if distance_m and distance_m > 0:
        params["distance"] = distance_m
        params["units"] = "esriSRUnit_Meter"
    r = http_get(url, params, cfg)
    data = r.json()
    if "error" in data:
        raise RuntimeError(f"EEA error: {data['error']}")
    return [f.get("attributes", {}) for f in data.get("features", [])]


def _from_eea(lat: float, lon: float, cfg: dict) -> dict:
    buffer_m = float(cfg["thresholds"]["protected"]["buffer_m"])
    inside = _eea_query(lat, lon, cfg, distance_m=0.0)
    if inside:
        a = inside[0]
        return {
            "ok": True,
            "inside": True,
            "nearby": True,
            "name": a.get("SITENAME", ""),
            "code": a.get("SITECODE", ""),
            "type": _SITETYPE.get((a.get("SITETYPE") or "").strip(), a.get("SITETYPE", "")),
            "source": "EEA Red Natura 2000 (oficial)",
        }
    nearby = _eea_query(lat, lon, cfg, distance_m=buffer_m)
    if nearby:
        a = nearby[0]
        return {
            "ok": True,
            "inside": False,
            "nearby": True,
            "name": a.get("SITENAME", ""),
            "code": a.get("SITECODE", ""),
            "type": _SITETYPE.get((a.get("SITETYPE") or "").strip(), a.get("SITETYPE", "")),
            "source": "EEA Red Natura 2000 (oficial)",
        }
    return {
        "ok": True,
        "inside": False,
        "nearby": False,
        "name": "",
        "code": "",
        "type": "",
        "source": "EEA Red Natura 2000 (oficial)",
    }


def _from_osm(lat: float, lon: float, cfg: dict) -> dict:
    buffer_m = int(cfg["thresholds"]["protected"]["buffer_m"])
    query = f"""
    [out:json][timeout:25];
    (
      way["boundary"="protected_area"](around:{buffer_m},{lat},{lon});
      relation["boundary"="protected_area"](around:{buffer_m},{lat},{lon});
      way["leisure"="nature_reserve"](around:{buffer_m},{lat},{lon});
      relation["leisure"="nature_reserve"](around:{buffer_m},{lat},{lon});
    );
    out center 5;
    """
    data = overpass_query(query, cfg)
    els = data.get("elements", [])
    if not els:
        return {
            "ok": True,
            "inside": False,
            "nearby": False,
            "name": "",
            "code": "",
            "type": "",
            "source": "OpenStreetMap (respaldo)",
        }
    # Distancia al más cercano (por centroide).
    best_d, best = None, els[0]
    for e in els:
        c = e.get("center") or e
        if "lat" in c and "lon" in c:
            d = haversine_km(lat, lon, c["lat"], c["lon"])
            if best_d is None or d < best_d:
                best_d, best = d, e
    name = best.get("tags", {}).get("name", "espacio protegido")
    return {
        "ok": True,
        "inside": best_d is not None and best_d < 0.05,
        "nearby": True,
        "name": name,
        "code": "",
        "type": best.get("tags", {}).get("protect_class", ""),
        "source": "OpenStreetMap (respaldo)",
    }


def get_protected(lat: float, lon: float, cfg: dict) -> dict:
    """Devuelve el cruce con espacios protegidos usando el proveedor
    configurado (official/osm) con respaldo automático."""
    provider = cfg.get("providers", {}).get("protected", "official")
    key = f"protected:{provider}:{lat:.5f}:{lon:.5f}:{cfg['thresholds']['protected']['buffer_m']}"
    cached = _cache.get_json(cfg, key, ttl_days=30)
    if cached is not None:
        return cached

    result: dict
    if provider == "official":
        try:
            result = _from_eea(lat, lon, cfg)
        except Exception as e:  # noqa: BLE001
            log.warning("EEA no disponible (%s); usando OSM de respaldo", e)
            try:
                result = _from_osm(lat, lon, cfg)
            except Exception as e2:  # noqa: BLE001
                result = {"ok": False, "error": str(e2)}
    else:
        try:
            result = _from_osm(lat, lon, cfg)
        except Exception as e:  # noqa: BLE001
            result = {"ok": False, "error": str(e)}

    if result.get("ok"):
        _cache.put_json(cfg, key, result)
    return result
