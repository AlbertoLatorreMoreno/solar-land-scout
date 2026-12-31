"""Distancia a la red eléctrica (subestaciones y líneas).

Proveedor primario: WFS oficial de la Agencia Andaluza de la Energía (capas
MIEA:subestaciones y MIEA:LineasElect — transporte 400/220 kV y distribución
132/66/50 kV). Cada capa se descarga una vez y se cachea en disco.
Respaldo de las subestaciones: OpenStreetMap (Overpass), que también da las
líneas de cualquier tensión si se piden (complementario, no puntúa).
El catálogo oficial acaba en la frontera: fuera de Andalucía manda el respaldo, y cerca de ella
se le pregunta si al otro lado hay alguna subestación más cerca.
"""

from __future__ import annotations

import logging
import math

from . import cache as _cache
from . import haversine_km, http_get, overpass_query, shapes
from .region import _OUTLINE, in_andalusia

log = logging.getLogger(__name__)

OFFICIAL_SOURCE = "Agencia Andaluza de la Energía (oficial)"
# Radio en el que se buscan subestaciones en OpenStreetMap.
OSM_RADIUS_KM = 20.0
# Los centros de transformación de un pueblo, que en OpenStreetMap también son «substation».
_VILLAGE = {"minor_distribution", "transformer"}
# Hasta esta distancia del contorno puede llegar la franja en la que region.py no sabe si es
# Andalucía; más allá, el catálogo andaluz no se mira.
BORDER_KM = 5.0

# Trazos de una línea y la caja que los contiene.
Line = tuple[list[list[shapes.Point]], tuple[float, float, float, float]]


# ── Red oficial (WFS Andalucía) ─────────────────────────────────


def _official_layer(cfg: dict, layer: str) -> list[dict]:
    """Elementos (GeoJSON) de una capa del WFS de la Agencia Andaluza de la Energía."""
    params = {
        "service": "WFS",
        "version": "2.0.0",
        "request": "GetFeature",
        "typeNames": layer,
        "srsName": "EPSG:4326",
        "outputFormat": "application/json",
        "count": 10000,
    }
    r = http_get(cfg["apis"]["substations_wfs_base"], params, cfg)
    return r.json().get("features", [])


def fetch_official_substations(cfg: dict) -> list[dict]:
    """Descarga (y cachea) el catálogo oficial de subestaciones de Andalucía.

    Lista de ``{"lat", "lon", "name", "voltage", "owner"}``. Pública porque la
    calibración mide la distancia a red con este mismo catálogo.
    """
    key = "subestaciones_andalucia_v1"
    cached = _cache.get_json(cfg, key, ttl_days=cfg["apis"].get("cache_ttl_days", 30))
    if cached is not None:
        log.debug("Subestaciones oficiales desde caché (%d)", len(cached))
        return cached

    subs: list[dict] = []
    for f in _official_layer(cfg, cfg["apis"].get("substations_layer", "MIEA:subestaciones")):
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


def parse_lines(features: list[dict]) -> list[Line]:
    """Líneas de la capa ``MIEA:LineasElect``, cada una con todos sus trazos."""
    out = []
    for f in features:
        g = f.get("geometry") or {}
        coords = g.get("coordinates") or []
        parts = coords if g.get("type") == "MultiLineString" else [coords]
        paths = [[(float(c[0]), float(c[1])) for c in part] for part in parts if len(part) > 1]
        if paths:
            out.append((paths, shapes.bbox(paths)))
    return out


def fetch_official_lines(cfg: dict) -> list[Line]:
    """Descarga (y cachea) las líneas eléctricas oficiales de Andalucía, de 50 a 400 kV."""
    key = "lineas_andalucia_v1"
    lines = _cache.get_json(cfg, key, ttl_days=cfg["apis"].get("cache_ttl_days", 30))
    if lines is None:
        lines = parse_lines(
            _official_layer(cfg, cfg["apis"].get("lines_layer", "MIEA:LineasElect"))
        )
        if not lines:
            raise RuntimeError("WFS de líneas eléctricas devolvió 0 elementos")
        _cache.put_json(cfg, key, lines)
        log.info("Líneas eléctricas oficiales descargadas: %d", len(lines))
    return lines


def line_km(lat: float, lon: float, lines: list[Line], within_km: float) -> float | None:
    """Kilómetros a la línea más cercana, o ``None`` si no hay ninguna a ``within_km``."""
    best = math.inf
    for paths, box in lines:
        if shapes.near_box(lon, lat, box, within_km * 1000):
            best = min(best, shapes.path_distance_m(lon, lat, paths) / 1000)
    return best if best <= within_km else None


def is_far(res: dict, cfg: dict) -> bool:
    """Más allá de ``max_km`` de la subestación más cercana, o sin ninguna en el radio de
    búsqueda (``substation_km`` a ``None``)."""
    km = res.get("substation_km", 0.0)
    return km is None or km > cfg["thresholds"]["grid"]["max_km"]


def with_near_line(res: dict, lat: float, lon: float, lines: list[Line], cfg: dict) -> dict:
    """Si está lejos de toda subestación, anota la línea oficial más cercana (``near_line_km``).

    Con una a ``acceptable_km`` o menos no se descarta: la calibración comprobó que ese descarte
    tumbaba plantas reales y que la mayoría de ellas la tienen (docs/CALIBRATION.md).
    """
    if not is_far(res, cfg):
        return res
    km = line_km(lat, lon, lines, cfg["thresholds"]["grid"]["acceptable_km"])
    return {**res, "near_line_km": None if km is None else round(km, 1)}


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


def _osm_grid(lat: float, lon: float, cfg: dict) -> dict:
    radius_m = int(OSM_RADIUS_KM * 1000)
    query = f"""
    [out:json][timeout:25];
    (
      node["power"="substation"](around:{radius_m},{lat},{lon});
      way["power"="substation"](around:{radius_m},{lat},{lon});
    );
    out center;
    """
    elements = overpass_query(query, cfg).get("elements")
    if elements is None:
        raise ValueError("Overpass contesta sin la lista de subestaciones")
    best_d, best, placed = None, None, 0
    for e in elements:
        c = e.get("center") or e
        if "lat" in c and "lon" in c:
            placed += 1
            if e.get("tags", {}).get("substation") in _VILLAGE:
                continue
            d = haversine_km(lat, lon, c["lat"], c["lon"])
            if best_d is None or d < best_d:
                best_d, best = d, e
    if elements and not placed:  # no saber dónde están no es que no haya
        raise ValueError("Overpass contesta sin coordenadas")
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


def get_grid(lat: float, lon: float, cfg: dict, andalusian: bool = False) -> dict:
    """Distancia a la subestación más cercana (datos oficiales si es posible) y, si está
    demasiado lejos, a la línea oficial que evitaría el descarte (:func:`with_near_line`).

    ``andalusian``: el municipio es andaluz, aunque el contorno no lo asegure en ese punto."""
    res = _nearest_substation(lat, lon, cfg, andalusian)
    if cfg.get("providers", {}).get("grid", "official") != "official" or not is_far(res, cfg):
        return res
    res = _across_border(res, lat, lon, cfg)
    if not is_far(res, cfg):
        return res
    try:
        return with_near_line(res, lat, lon, fetch_official_lines(cfg), cfg)
    except Exception as e:  # noqa: BLE001
        log.warning("Líneas eléctricas oficiales no disponibles (%s)", e)
        return {**res, "near_line_error": str(e)}


def _across_border(res: dict, lat: float, lon: float, cfg: dict) -> dict:
    """Si la frontera queda más cerca que la subestación oficial, puede haber otra al otro lado:
    se pregunta a OpenStreetMap, y si da una más cercana o no contesta, el dato no es firme."""
    km = res.get("substation_km")
    if res.get("source") != OFFICIAL_SOURCE or res.get("outside_andalusia"):
        return res
    if shapes.boundary_distance_m(lon, lat, [_OUTLINE]) >= km * 1000:
        return res
    providers = {**cfg.get("providers", {}), "grid": "osm"}
    osm = _nearest_substation(lat, lon, {**cfg, "providers": providers})
    if not osm["ok"]:
        return {**res, "outside_andalusia": True}
    if osm["substation_km"] is None or osm["substation_km"] >= km:
        return res
    return {**osm, "outside_andalusia": True}


def _official_grid(lat: float, lon: float, cfg: dict) -> dict:
    """Subestación más cercana del catálogo andaluz."""
    dist, s = _nearest_official(lat, lon, fetch_official_substations(cfg))
    # La línea OSM es solo informativa (no se puntúa) y añade una
    # consulta Overpass lenta por parcela: opcional vía config.
    line_km = (
        _osm_powerline_km(lat, lon, cfg)
        if cfg.get("providers", {}).get("include_powerlines", False)
        else None
    )
    return {
        "ok": True,
        "substation_km": round(dist, 2),
        "substation_name": s.get("name", ""),
        "substation_voltage": s.get("voltage", ""),
        "substation_owner": s.get("owner", ""),
        "powerline_km": round(line_km, 2) if line_km is not None else None,
        "source": OFFICIAL_SOURCE,
    }


def _nearest_substation(lat: float, lon: float, cfg: dict, andalusian: bool = False) -> dict:
    """Subestación más cercana y, si se pide, la línea más cercana de OSM. Cacheado por parcela.

    Con el proveedor oficial, fuera del contorno de Andalucía el resultado lleva
    ``outside_andalusia``: no hay catálogo completo y no es firme. Tampoco con
    ``fallback``: el oficial no contesta y lo dice OpenStreetMap.
    """
    providers = cfg.get("providers", {})
    provider = providers.get("grid", "official")
    official = provider == "official"
    inside = in_andalusia(lat, lon) or (
        andalusian and shapes.boundary_distance_m(lon, lat, [_OUTLINE]) <= BORDER_KM * 1000
    )
    # «v2»: lo guardado antes contaba los transformadores de los pueblos.
    key = f"grid:{provider if official else 'osm:v2'}:{lat:.5f}:{lon:.5f}"
    cached = _cache.get_json(cfg, key, ttl_days=30)
    # Como oficial solo vale lo que dijo el catálogo dentro de Andalucía: hasta la 2.3.0 se
    # guardaban así también el respaldo y los puntos de fuera.
    if cached is not None and (
        not official or (inside and cached.get("source") == OFFICIAL_SOURCE)
    ):
        return cached

    if not official:
        try:
            result = _osm_grid(lat, lon, cfg)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}
        _cache.put_json(cfg, key, result)
        return result

    catalogue = None
    if inside or shapes.boundary_distance_m(lon, lat, [_OUTLINE]) <= BORDER_KM * 1000:
        try:
            catalogue = _official_grid(lat, lon, cfg)
        except Exception as e:  # noqa: BLE001
            log.warning("Subestaciones oficiales no disponibles (%s); usando OSM", e)
    if inside and catalogue:
        _cache.put_json(cfg, key, catalogue)
        return catalogue
    # El respaldo se guarda en su propia caché, nunca como oficial.
    osm = _nearest_substation(lat, lon, {**cfg, "providers": {**providers, "grid": "osm"}})
    if inside:  # sin el catálogo oficial no se da por seguro que esté cerca ni lejos
        return {**osm, "fallback": True}
    # Fuera del contorno vale la más cercana que se conozca, venga de donde venga.
    known = [r for r in (catalogue, osm) if r and r.get("substation_km") is not None]
    best = min(known, key=lambda r: r["substation_km"]) if known else osm
    return {**best, "outside_andalusia": True}
