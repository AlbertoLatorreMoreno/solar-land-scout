"""Pendiente del terreno mediante muestreo de elevaciones (Open-Meteo). Gratis."""

from __future__ import annotations

import logging
import math

from . import cache as _cache
from . import haversine_km, http_get

log = logging.getLogger(__name__)


def _offset(lat: float, lon: float, dnorth_m: float, deast_m: float):
    dlat = dnorth_m / 111320.0
    dlon = deast_m / (111320.0 * math.cos(math.radians(lat)))
    return lat + dlat, lon + dlon


def get_slope(lat: float, lon: float, cfg: dict, step_m: float = 150.0) -> dict:
    """Estima la pendiente máxima del terreno (%) con un grid 3x3."""
    key = f"slope:{lat:.5f}:{lon:.5f}:{step_m}"
    cached = _cache.get_json(cfg, key, ttl_days=365)
    if cached is not None:
        return cached

    pts = []
    for dn in (-step_m, 0.0, step_m):
        for de in (-step_m, 0.0, step_m):
            pts.append(_offset(lat, lon, dn, de))
    lats = ",".join(f"{p[0]:.6f}" for p in pts)
    lons = ",".join(f"{p[1]:.6f}" for p in pts)
    try:
        r = http_get(cfg["apis"]["elevation_base"], {"latitude": lats, "longitude": lons}, cfg)
        elevs = r.json()["elevation"]
        if not all(math.isfinite(e) for e in elevs):  # NaN en un punto daría pendiente 0
            raise ValueError("faltan elevaciones")
        center_elev = elevs[4]
        max_slope = 0.0
        for i, (plat, plon) in enumerate(pts):
            if i == 4:
                continue
            dist_m = haversine_km(lat, lon, plat, plon) * 1000.0
            if dist_m <= 0:
                continue
            slope = (abs(elevs[i] - center_elev) / dist_m) * 100.0
            max_slope = max(max_slope, slope)
        result = {
            "ok": True,
            "slope_pct": round(max_slope, 2),
            "elevation_m": round(center_elev, 1),
        }
        _cache.put_json(cfg, key, result)
        return result
    except Exception as e:  # noqa: BLE001
        log.debug("Open-Meteo elevación no disponible: %s", e)
        return {"ok": False, "error": str(e)}
