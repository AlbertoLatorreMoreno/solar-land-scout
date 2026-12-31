"""Lo que rodea al terreno y conviene saber antes de avanzar. Solo avisa: no puntúa ni descarta.

* capacidad libre para generación en las subestaciones de e-Distribución (fichero mensual);
* vías pecuarias del inventario oficial de la Junta de Andalucía;
* otras plantas fotovoltaicas, por la Instrucción 1/2025.

Cada capa se descarga entera una vez y se queda en la caché. Si no contesta, no hay aviso.
"""

from __future__ import annotations

import csv
import io
import logging
import math
import re
import threading
import time
from urllib.parse import quote, urljoin

from . import cache as _cache
from . import haversine_km, http_get, shapes
from .catastro_atom import to_utm
from .region import in_andalusia

log = logging.getLogger(__name__)

# Por si la config.yaml propia de alguien no trae las direcciones.
DEFAULT_CAPACITY_PAGE = (
    "https://www.edistribucion.com/es/red-electrica/nodos-capacidad-red/capacidad-generacion.html"
)
DEFAULT_JUNTA_WFS = (
    "https://www.juntadeandalucia.es/medioambiente/mapwms/REDIAM_WFS_Patrimonio_Natural"
)
MIN_MW = 1.0  # una planta de menos no cuenta, ni un hueco de menos sirve
VIAS_M = 300
SOLAR_LAYER = "MIEA:csolares"
_WAYS_PAGE = 5000  # lo que da el servicio como mucho en cada petición
_ZONE = 30  # huso de todo el fichero de e-Distribución en Andalucía

_PAUSE_S = 3600  # a quien no contesta no se le insiste en cada parcela
_TIMEOUT_S = (10, 60)  # para conectar y para leer: un aviso no puede frenar el análisis
_down_until: dict[str, float] = {}
_layers: dict[tuple[str, str], object] = {}  # ya leídas del disco
_lock = threading.Lock()


def _layer(cfg: dict, key: str, days: int, download):
    """La capa ``key``: de la memoria, de la caché o descargada. ``None`` si no contesta."""
    where = (str(cfg["apis"].get("cache_dir", "")), key)
    with _lock:
        if where in _layers:
            return _layers[where]
        data = _cache.get_json(cfg, key, ttl_days=days)
        if data is None:
            if time.time() < _down_until.get(key, 0.0):
                return None
            try:
                data = download(cfg)
                if not data:
                    raise ValueError("ha llegado vacía")
            except Exception as e:  # noqa: BLE001
                _down_until[key] = time.time() + _PAUSE_S
                log.warning("Sin la capa %s (%s): faltará su aviso", key, e)
                return None
            _cache.put_json(cfg, key, data)
        _layers[where] = data
        return data


# ── Capacidad libre de la red ───────────────────────────────────


def _number(text: str | None) -> float:
    """«1.040,64» → 1040.64; vacío, 0."""
    return float((text or "0").strip().replace(".", "").replace(",", ".") or 0)


def parse_capacity(text: str) -> list[dict]:
    """Subestaciones andaluzas del CSV: ``x``, ``y`` (UTM), ``name`` y ``mw``, el mayor hueco
    de sus barras (no se suman: comparten el límite de la subestación)."""
    nodes: dict[str, dict] = {}
    for row in csv.DictReader(io.StringIO(text.lstrip("\ufeff")), delimiter=";"):
        if "Andaluc" not in (row.get("Comunidad Autónoma") or ""):
            continue
        node = nodes.setdefault(
            row["Subestación"],
            {
                "x": _number(row["Coordenada UTM X"]),
                "y": _number(row["Coordenada UTM Y"]),
                "name": row["Nombre Subestación"].strip(),
                "mw": 0.0,
            },
        )
        node["mw"] = max(node["mw"], _number(row["Capacidad disponible (MW)"]))
    return list(nodes.values())


def _download_capacity(cfg: dict) -> dict:
    page = cfg["apis"].get("capacity_page", DEFAULT_CAPACITY_PAGE)
    # Un enlace por mes y gestor; el nombre empieza por la fecha. R1299 es e-Distribución.
    links = re.findall(
        r'href="([^"]*/(\d{4}_\d\d_\d\d)_R1299[^"/]*\.csv)"',
        http_get(page, {}, cfg, timeout=_TIMEOUT_S).text,
    )
    if not links:
        raise ValueError("la página no enlaza el fichero")
    link, day = max(links, key=lambda found: found[1])
    raw = http_get(urljoin(page, quote(link, safe="/:%")), {}, cfg, timeout=_TIMEOUT_S).content
    try:
        csv_text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:  # por si un mes sale en la codificación de Excel
        csv_text = raw.decode("cp1252")
    nodes = parse_capacity(csv_text)
    return {"date": "-".join(reversed(day.split("_"))), "nodes": nodes} if nodes else {}


def capacity_note(lat: float, lon: float, cfg: dict) -> str:
    """Aviso de la capacidad libre cercana. Con ``capacity_page`` vacía no se mira."""
    if not in_andalusia(lat, lon) or not cfg["apis"].get("capacity_page", DEFAULT_CAPACITY_PAGE):
        return ""
    data = _layer(cfg, "capacidad_edistribucion_v1", 15, _download_capacity)
    if not data:
        return ""
    x, y = to_utm(lat, lon, _ZONE)

    def km(node: dict) -> float:
        return math.hypot(node["x"] - x, node["y"] - y) / 1000

    near = min(data["nodes"], key=km)
    where = f"{near['name']}, a {km(near):.1f} km,"
    if near["mw"] >= MIN_MW:
        said = f"{where} tiene {near['mw']:.1f} MW libres"
    else:
        said = f"{where} no tiene potencia libre"
        free = [n for n in data["nodes"] if n["mw"] >= MIN_MW]
        if free:
            other = min(free, key=km)
            said += (
                f"; la más próxima con hueco es {other['name']} ({other['mw']:.1f} MW), "
                f"a {km(other):.1f} km"
            )
    return (
        f"Capacidad para verter a la red (e-Distribución, {data['date']}): la subestación más "
        f"cercana, {said}. Es orientativo: solo vale el permiso de acceso."
    )


# ── Vías pecuarias ──────────────────────────────────────────────


def parse_ways(features: list[dict]) -> list[list]:
    """``[nombre, caja, trazados]`` de cada vía del inventario."""
    out = []
    for f in features:
        g = f.get("geometry") or {}
        parts = g.get("coordinates") or []
        if g.get("type") == "LineString":
            parts = [parts]
        paths = [
            [(round(c[0], 5), round(c[1], 5)) for c in part] for part in parts if len(part) > 1
        ]
        if paths:
            name = (f["properties"].get("NOMBRE") or "").strip().title()
            out.append([name, shapes.bbox(paths), paths])
    return out


def _download_ways(cfg: dict) -> list[list]:
    log.info("Descargando las vías pecuarias de la Junta (24 MB, solo la primera vez)…")
    url = cfg["apis"].get("natura_junta_wfs", DEFAULT_JUNTA_WFS)
    features: list[dict] = []
    full = 0  # lo que trae una página llena: el servicio puede dar menos de lo que se le pide
    while True:
        params = {
            "service": "WFS",
            "version": "2.0.0",
            "request": "GetFeature",
            "typeNames": "ms:inventario_vvpp",
            "srsName": "urn:ogc:def:crs:EPSG::4326",
            "outputFormat": "application/json; subtype=geojson",
            "count": _WAYS_PAGE,
            "startIndex": len(features),
        }
        page = http_get(url, params, cfg, timeout=_TIMEOUT_S).json()["features"]
        if page and page[0] in features[:1]:
            raise ValueError("el servicio repite la primera página")
        features += page
        full = full or len(page)
        if len(page) < full or not page:
            return parse_ways(features)


def nearest_way(lat: float, lon: float, cfg: dict) -> dict | None:
    """``{"name", "m"}`` de la vía pecuaria más cercana a menos de ``VIAS_M``, ``{}`` si no hay
    ninguna, o ``None`` si el inventario no lo puede decir."""
    ways = in_andalusia(lat, lon) and _layer(cfg, "vias_pecuarias_v1", 180, _download_ways)
    if not ways:
        return None
    best, name = float(VIAS_M), None
    for label, box, paths in ways:
        if shapes.near_box(lon, lat, box, best):
            m = shapes.path_distance_m(lon, lat, paths)
            if m <= best:
                best, name = m, label
    return {} if name is None else {"name": name, "m": round(best)}


# ── Otras plantas ───────────────────────────────────────────────


def fetch_official_solar_raw(cfg: dict) -> dict:
    """Capa oficial de centrales solares (Agencia Andaluza de la Energía)."""
    params = {
        "service": "WFS",
        "version": "2.0.0",
        "request": "GetFeature",
        "typeNames": SOLAR_LAYER,
        "srsName": "EPSG:4326",
        "outputFormat": "application/json",
        "count": 20000,
    }
    return http_get(cfg["apis"]["substations_wfs_base"], params, cfg, timeout=_TIMEOUT_S).json()


_MW_RE = re.compile(r"([\d.,]+)\s*MW", re.IGNORECASE)


def parse_mw(text: str | None) -> float | None:
    """«49,6 MW» → 49.6 (separador de miles «.», decimal «,»)."""
    m = _MW_RE.search(text or "")
    if not m:
        return None
    return float(m.group(1).replace(".", "").replace(",", "."))


def parse_official_solar(raw: dict) -> list[dict]:
    out = []
    for f in raw.get("features", []):
        g = f.get("geometry") or {}
        coords = g.get("coordinates")
        if g.get("type") == "MultiPoint" and coords:
            lon, lat = coords[0][0], coords[0][1]
        elif g.get("type") == "Point" and coords:
            lon, lat = coords[0], coords[1]
        else:
            continue
        p = f.get("properties", {})
        out.append(
            {
                "lon": float(lon),
                "lat": float(lat),
                "name": p.get("NOMBRE", ""),
                "mw": parse_mw(p.get("POTENCIA")),
                "tech": p.get("TECNOLOGIA", ""),
            }
        )
    return out


def _download_plants(cfg: dict) -> list[dict]:
    return [
        {k: p[k] for k in ("lat", "lon", "name", "mw")}
        for p in parse_official_solar(fetch_official_solar_raw(cfg))
        if p["tech"] == "Fotovoltaica" and (p["mw"] or 0) >= MIN_MW
    ]


def nearest_plant(lat: float, lon: float, cfg: dict) -> dict | None:
    """La planta fotovoltaica oficial de 1 MW o más que queda más cerca, con su ``km``."""
    plants = _layer(cfg, "plantas_fv_v1", 30, _download_plants)
    if not plants:
        return None
    best = min(plants, key=lambda p: haversine_km(lat, lon, p["lat"], p["lon"]))
    return {**best, "km": haversine_km(lat, lon, best["lat"], best["lon"])}
