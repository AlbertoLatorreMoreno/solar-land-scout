"""Cruce con espacios protegidos.

Proveedor primario: servicio oficial ArcGIS REST de la Agencia Europea de
Medio Ambiente (EEA) con la Red Natura 2000 (Directiva Hábitats + Aves).
Respaldo, si la EEA no responde: la misma red en la capa de la Junta de Andalucía (REDIAM),
que se descarga entera una vez. Fuera de Andalucía no sabe nada, y allí queda OpenStreetMap
(Overpass), que puede avisar de un espacio cercano pero no probar que no lo hay.
"""

from __future__ import annotations

import logging
import threading
import time

from . import cache as _cache
from . import haversine_km, http_get, overpass_query, shapes
from .region import in_andalusia

log = logging.getLogger(__name__)

# Capa 2 del MapServer = sitios de ambas directivas (Hábitats + Aves).
_EEA_LAYER = 2
_SITETYPE = {  # según codificación estándar de Natura 2000
    "A": "ZEPA (Aves)",
    "B": "LIC/ZEC (Hábitats)",
    "C": "ZEPA + LIC/ZEC",
}
OSM_SOURCE = "OpenStreetMap (respaldo)"

# A quien no responde no se le insiste: la EEA puede rechazar todas las consultas (dic-2026), y la
# capa de la Junta son 37 MB.
_PAUSE_S = 600
_down_until: dict[str, float] = {}


def _ask(service: str, fetch, *args):
    """``fetch(*args)``. Si falla, al servicio se le deja en paz un rato."""
    if time.time() < _down_until.get(service, 0.0):
        raise OSError(f"{service} no respondía hace un momento")
    try:
        return fetch(*args)
    except Exception as e:
        _down_until[service] = time.time() + _PAUSE_S
        log.warning("%s no responde (%s)", service, e)
        raise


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
    if "features" not in data:  # un 200 sin la lista no dice que no haya nada
        raise RuntimeError("la EEA contesta sin la lista de espacios")
    return [f.get("attributes", {}) for f in data["features"]]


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


# Por si la config.yaml propia de alguien no trae la dirección.
DEFAULT_JUNTA_WFS = (
    "https://www.juntadeandalucia.es/medioambiente/mapwms/REDIAM_WFS_Patrimonio_Natural"
)
JUNTA_DAYS = 180  # los límites cambian, como mucho, de año en año
_junta_areas: list[dict] | None = None  # ya leída del disco: pesa para releerla por parcela
_junta_lock = threading.Lock()


def parse_areas(features: list[dict]) -> list[dict]:
    """Espacios de la capa: ``code``, ``name``, ``type``, ``rings`` y su caja, ``box``.

    Los que son ZEPA y ZEC a la vez vienen repetidos con el mismo contorno: se juntan.
    """
    areas: list[dict] = []
    for f in features:
        props, polygons = f["properties"], f["geometry"]["coordinates"]
        if f["geometry"]["type"] == "Polygon":
            polygons = [polygons]
        rings = [[(round(x, 6), round(y, 6)) for x, y in ring] for p in polygons for ring in p]
        code, kind = props["CODIGOEURO"], _SITETYPE["A" if props["FIGURA"] == "ZEPA" else "B"]
        twin = next((a for a in areas if a["code"] == code and a["rings"] == rings), None)
        if twin is None:
            box = shapes.bbox(rings)
            areas.append(
                {"code": code, "name": props["NOMBRE"], "type": kind, "rings": rings, "box": box}
            )
        elif twin["type"] != kind:
            twin["type"] = _SITETYPE["C"]
    return areas


def _download_junta(cfg: dict) -> list[dict]:
    log.info("Descargando la Red Natura de la Junta de Andalucía (37 MB, solo la primera vez)…")
    params = {
        "service": "WFS",
        "version": "2.0.0",
        "request": "GetFeature",
        "typeNames": "ms:RedNatura2000",
        "srsName": "urn:ogc:def:crs:EPSG::4326",
        "outputFormat": "application/json; subtype=geojson",
    }
    url = cfg["apis"].get("natura_junta_wfs", DEFAULT_JUNTA_WFS)
    areas = parse_areas(http_get(url, params, cfg, timeout=120).json()["features"])
    if not areas:
        raise RuntimeError("la capa de Red Natura de la Junta ha llegado vacía")
    return areas


def fetch_junta_areas(cfg: dict) -> list[dict]:
    """La capa de la Junta: se descarga una vez y se queda en la caché."""
    global _junta_areas
    with _junta_lock:
        if _junta_areas is None:
            key = "natura_junta_v1"
            areas = _cache.get_json(cfg, key, ttl_days=JUNTA_DAYS)
            if areas is None:
                areas = _ask("La Junta de Andalucía", _download_junta, cfg)
                _cache.put_json(cfg, key, areas)
            _junta_areas = areas
        return _junta_areas


def from_areas(lat: float, lon: float, areas: list[dict], cfg: dict) -> dict:
    """El cruce con los espacios de :func:`parse_areas`: el que contiene el punto o, si no hay
    ninguno, el más cercano a menos de ``buffer_m``."""
    best, found = float(cfg["thresholds"]["protected"]["buffer_m"]), None
    for area in areas:
        if shapes.near_box(lon, lat, area["box"], best):
            d = shapes.distance_to_polygon_m(lon, lat, area["rings"])
            if d <= best:
                best, found = d, area
    return {
        "ok": True,
        "inside": found is not None and best == 0,
        "nearby": found is not None,
        **{k: found[k] if found else "" for k in ("name", "code", "type")},
        "source": "Junta de Andalucía, Red Natura 2000 (oficial)",
    }


def _from_junta(lat: float, lon: float, cfg: dict) -> dict:
    """La capa de la Junta. Acaba en Andalucía: fuera, no ver nada no prueba que esté limpio."""
    got = from_areas(lat, lon, fetch_junta_areas(cfg), cfg)
    if got["nearby"] or in_andalusia(lat, lon):
        return got
    return {"ok": False, "error": "la capa de la Junta acaba en Andalucía"}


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
        # OSM solo encuentra bordes cercanos: muy dentro de un espacio tampoco ve nada.
        return {"ok": False, "error": "sin fuente oficial que lo confirme"}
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
        "inside": False,  # el centro de un espacio no dice si el punto cae dentro
        "nearby": True,
        "name": name,
        "code": "",
        "type": best.get("tags", {}).get("protect_class", ""),
        "source": OSM_SOURCE,
    }


def _without_eea(lat: float, lon: float, cfg: dict) -> dict:
    """Quién responde por la EEA: la capa de la Junta en Andalucía y, si no, OpenStreetMap."""
    try:
        got = _from_junta(lat, lon, cfg)
        if got["ok"]:
            return got
    except Exception as e:  # noqa: BLE001
        log.warning("Sin la capa de la Junta (%s); usando OSM de respaldo", e)
    osm = {**cfg, "providers": {**cfg.get("providers", {}), "protected": "osm"}}
    return get_protected(lat, lon, osm)


def get_protected(lat: float, lon: float, cfg: dict, fallback: bool = True) -> dict:
    """Devuelve el cruce con espacios protegidos usando el proveedor configurado
    (official/junta/osm); ``official`` con respaldo automático, salvo ``fallback=False``."""
    provider = cfg.get("providers", {}).get("protected", "official")
    key = f"protected:{provider}:{lat:.5f}:{lon:.5f}:{cfg['thresholds']['protected']['buffer_m']}"

    def is_stand_in(answer: dict) -> bool:
        """Lo que dice OSM a falta de la EEA no se guarda como oficial (hasta la 2.2.0, sí)."""
        return provider != "osm" and answer["source"] == OSM_SOURCE

    cached = _cache.get_json(cfg, key, ttl_days=30)
    # Hasta la 2.3.0 se guardaba como limpio lo que OSM, o la Junta fuera de Andalucía, no ven.
    blind = provider == "osm" or (provider == "junta" and not in_andalusia(lat, lon))
    if cached is not None and not is_stand_in(cached) and (cached["nearby"] or not blind):
        return cached
    try:
        if provider == "osm":
            result = _from_osm(lat, lon, cfg)
        elif provider == "junta":
            result = _from_junta(lat, lon, cfg)
        else:
            result = _ask("La Agencia Europea de Medio Ambiente", _from_eea, lat, lon, cfg)
    except Exception as e:  # noqa: BLE001
        if provider != "official" or not fallback:
            return {"ok": False, "error": str(e)}
        result = _without_eea(lat, lon, cfg)
    if result["ok"] and not is_stand_in(result):
        _cache.put_json(cfg, key, result)
    return result
