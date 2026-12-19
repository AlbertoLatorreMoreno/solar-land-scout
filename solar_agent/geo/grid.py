"""Distancia a la red eléctrica (subestaciones y líneas).

Proveedor primario de subestaciones: WFS oficial de la Agencia Andaluza de
la Energía (capa MIEA:subestaciones — transporte 400/220 kV y distribución
132/66/50 kV). Se descarga una vez y se cachea en disco.
Respaldo: OpenStreetMap (Overpass).
Las líneas eléctricas se estiman con OSM (complementario).
"""

from __future__ import annotations

import logging

from . import cache as _cache
from . import haversine_km, http_get, overpass_query

log = logging.getLogger(__name__)


# ── Subestaciones oficiales (WFS Andalucía) ─────────────────────


def _fetch_official_substations(cfg: dict) -> list[dict]:
    """Descarga (y cachea) el catálogo de subestaciones de Andalucía."""
    key = "subestaciones_andalucia_v1"
    cached = _cache.get_json(cfg, key, ttl_days=cfg["apis"].get("cache_ttl_days", 30))
    if cached is not None:
        log.debug("Subestaciones oficiales desde caché (%d)", len(cached))
        return cached

    apis = cfg["apis"]
    params = {
        "service": "WFS",
        "version": "2.0.0",
        "request": "GetFeature",
        "typeNames": apis.get("substations_layer", "MIEA:subestaciones"),
        "srsName": "EPSG:4326",
        "outputFormat": "application/json",
        "count": 10000,
    }
    r = http_get(apis["substations_wfs_base"], params, cfg)
    data = r.json()
    subs: list[dict] = []
    for f in data.get("features", []):
        geom = f.get("geometry") or {}
        coords = geom.get("coordinates")
        gtype = geom.get("type")
        if gtype == "Point" and coords:
            pts = [coords]
        elif gtype == "MultiPoint" and coords:
            pts = coords
        else:
            continue
        props = f.get("properties", {})
        for lon, lat in [(c[0], c[1]) for c in pts]:
            subs.append(
                {
                    "lat": float(lat),
                    "lon": float(lon),
                    "name": props.get("NOMBRE", ""),
                    "voltage": props.get("TENSION_MAX", "") or props.get("NIVELES_TENSION_kV", ""),
                    "owner": props.get("PROPIETARIO", ""),
                }
            )
    if not subs:
        raise RuntimeError("WFS de subestaciones devolvió 0 elementos")
    _cache.put_json(cfg, key, subs)
    log.info("Catálogo oficial de subestaciones descargado: %d", len(subs))
    return subs


def _nearest_official(lat: float, lon: float, subs: list[dict]) -> tuple[float, dict]:
    best_d, best = None, None
    for s in subs:
        d = haversine_km(lat, lon, s["lat"], s["lon"])
        if best_d is None or d < best_d:
            best_d, best = d, s
    return best_d, best


# ── Líneas eléctricas (OSM, complementario) ─────────────────────


def _osm_powerline_km(
    lat: float, lon: float, cfg: dict, search_radius_km: float = 12.0
) -> float | None:
    # Sólo trazados de líneas (sin torres, que multiplican el payload) y con
    # límite de elementos para mantener la consulta rápida.
    radius_m = int(search_radius_km * 1000)
    query = f"""
    [out:json][timeout:20];
    (
      way["power"="line"](around:{radius_m},{lat},{lon});
      way["power"="minor_line"](around:{radius_m},{lat},{lon});
    );
    out center 40;
    """
    try:
        data = overpass_query(query, cfg)
        best = None
        for e in data.get("elements", []):
            c = e.get("center") or e
            if "lat" in c and "lon" in c:
                d = haversine_km(lat, lon, c["lat"], c["lon"])
                best = d if best is None else min(best, d)
        return best
    except Exception as e:  # noqa: BLE001
        log.debug("OSM líneas no disponible: %s", e)
        return None


# ── Respaldo OSM para subestaciones ─────────────────────────────


def _osm_grid(lat: float, lon: float, cfg: dict, search_radius_km: float = 20.0) -> dict:
    radius_m = int(search_radius_km * 1000)
    query = f"""
    [out:json][timeout:25];
    (
      node["power"="substation"](around:{radius_m},{lat},{lon});
      way["power"="substation"](around:{radius_m},{lat},{lon});
    );
    out center;
    """
    data = overpass_query(query, cfg)
    best_d, best = None, None
    for e in data.get("elements", []):
        c = e.get("center") or e
        if "lat" in c and "lon" in c:
            d = haversine_km(lat, lon, c["lat"], c["lon"])
            if best_d is None or d < best_d:
                best_d, best = d, e
    line_km = (
        _osm_powerline_km(lat, lon, cfg)
        if cfg.get("providers", {}).get("include_powerlines", False)
        else None
    )
    if best_d is None:
        return {
            "ok": True,
            "substation_km": None,
            "substation_name": "",
            "substation_voltage": "",
            "powerline_km": line_km,
            "source": "OpenStreetMap (respaldo)",
        }
    return {
        "ok": True,
        "substation_km": round(best_d, 2),
        "substation_name": best.get("tags", {}).get("name", ""),
        "substation_voltage": best.get("tags", {}).get("voltage", ""),
        "powerline_km": line_km,
        "source": "OpenStreetMap (respaldo)",
    }


# ── API pública del módulo ──────────────────────────────────────


def get_grid(lat: float, lon: float, cfg: dict) -> dict:
    """Distancia a la subestación más cercana (datos oficiales si es posible)
    y a la línea eléctrica más cercana (OSM). Cacheado por parcela."""
    provider = cfg.get("providers", {}).get("grid", "official")
    key = f"grid:{provider}:{lat:.5f}:{lon:.5f}"
    cached = _cache.get_json(cfg, key, ttl_days=30)
    if cached is not None:
        return cached

    result: dict | None = None
    if provider == "official":
        try:
            subs = _fetch_official_substations(cfg)
            dist, s = _nearest_official(lat, lon, subs)
            # El catálogo oficial cubre Andalucía; si lo más cercano está
            # absurdamente lejos, el punto está fuera de cobertura -> usar OSM.
            if dist is None or dist > 150:
                raise RuntimeError(
                    f"subestación oficial más cercana a {dist} km "
                    "(fuera de la cobertura de Andalucía)"
                )
            # La línea OSM es solo informativa (no se puntúa) y añade una
            # consulta Overpass lenta por parcela: opcional vía config.
            line_km = (
                _osm_powerline_km(lat, lon, cfg)
                if cfg.get("providers", {}).get("include_powerlines", False)
                else None
            )
            result = {
                "ok": True,
                "substation_km": round(dist, 2),
                "substation_name": s.get("name", ""),
                "substation_voltage": s.get("voltage", ""),
                "substation_owner": s.get("owner", ""),
                "powerline_km": round(line_km, 2) if line_km is not None else None,
                "source": "Agencia Andaluza de la Energía (oficial)",
            }
        except Exception as e:  # noqa: BLE001
            log.warning("Subestaciones oficiales no disponibles (%s); usando OSM", e)
    if result is None:
        try:
            result = _osm_grid(lat, lon, cfg)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    if result.get("ok"):
        _cache.put_json(cfg, key, result)
    return result
