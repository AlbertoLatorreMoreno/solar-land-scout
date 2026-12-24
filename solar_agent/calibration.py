"""Calibración del motor de puntuación con preferencia revelada.

Los pesos de ``config.yaml`` son criterio experto. Las plantas fotovoltaicas
ya construidas son la mejor verdad pública sobre dónde es viable una planta:
alguien hizo números y la construyó. Este módulo construye un conjunto
etiquetado reproducible con datos públicos, lo puntúa con el motor real
(:func:`~solar_agent.scoring.evaluate_parcel`) y mide cuánto separa la
puntuación las plantas reales del suelo rústico tomado al azar.

* **Positivos:** plantas FV en suelo de OpenStreetMap (``power=plant`` +
  ``plant:source=solar``; sin termosolares, flotantes ni cubiertas) de al
  menos 2 ha, en un punto interior del polígono.
* **Negativos difíciles:** puntos al azar en suelo rústico según el Catastro
  (y agrícola o forestal según CORINE), lejos de cualquier planta, con el
  mismo número por provincia que los positivos.
* **Negativos claros:** puntos dentro de Red Natura 2000, en pendiente > 30 % y
  en suelo urbano según el Catastro (los dos primeros los descarta el motor con
  sus propios datos: son una comprobación de cableado, no una prueba).

Uso, desde la raíz del repositorio::

    python -m solar_agent.calibration build     # conjunto etiquetado → points.jsonl
    python -m solar_agent.calibration prefetch  # precarga la caché (Overpass por lotes)
    python -m solar_agent.calibration score     # evaluate_parcel por punto → scored.jsonl
    python -m solar_agent.calibration analyze   # AUC, fuga, validación → report.json/.md

Las respuestas de las APIs pasan por la caché del motor (``.cache/``) y las
fuentes descargadas se guardan en ``output/calibration/raw/``: repetir un paso
no vuelve a llamar a las APIs. ``output/`` está ignorado por git; solo se
publican agregados (docs/CALIBRATION.md).
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import random
import re
import statistics
import sys
import threading
import time
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import stats
from .config import load_config
from .geo import cache as _cache
from .geo import context, haversine_km, http_get, overpass_query, shapes
from .geo.flood import get_flood
from .geo.grid import (
    Line,
    fetch_official_lines,
    fetch_official_substations,
    get_grid,
    with_near_line,
)
from .geo.irradiation import get_pv_yield
from .geo.landcover import get_land_cover, is_rustic
from .geo.protected import get_protected
from .geo.terrain import get_slope
from .models import PRECISION_EXACT, CriterionScore, Parcel
from .scoring import evaluate_parcel, grid_criterion

log = logging.getLogger(__name__)

# ── Parámetros del experimento (fijos: forman parte del método) ────────────

SEED = 20261219
SURFACE_M2 = 100_000  # 10 ha para todos: la superficie no está en los datos
MIN_PLANT_HA = 2.0  # positivos: plantas de al menos ~1 MW
NEG_PER_POS = 1  # negativos difíciles por positivo, en cada provincia
CLEAR_PER_PROVINCE = 10  # negativos claros por tipo y provincia
PLANT_BUFFER_M = 500.0  # negativos a ≥ 500 m de cualquier polígono solar de OSM
OFFICIAL_BUFFER_KM = 1.0  # … y a ≥ 1 km de cualquier instalación FV oficial ≥ 1 MW
OFFICIAL_MIN_MW = 1.0
LEAK_RADIUS_KM = 1.0  # subestación a < 1 km de una planta: posible fuga
URBAN_JITTER_M = 400.0  # radio alrededor del nodo del núcleo para los urbanos
CELL_DEG = 0.25  # celdas (~25 km) para el bootstrap espacial
N_BOOT = 1000
MAX_TRIES_PER_POINT = 60  # candidatos máximos por punto aceptado
API_RETRIES = 3

# Regla de decisión, fijada ANTES de ver los resultados: los pesos de
# config.yaml solo se cambian si los ajustados mejoran la AUC fuera de muestra
# (validación dejando fuera una provincia) en al menos MIN_AUC_GAIN, con el
# intervalo bootstrap del 95 % de la mejora por encima de 0 y mejorando en al
# menos MIN_PROVINCES_IMPROVED de las 8 provincias.
MIN_AUC_GAIN = 0.02
MIN_PROVINCES_IMPROVED = 6

PROVINCES = {  # ISO 3166-2 → (relación OSM, nombre)
    "ES-AL": (348997, "Almería"),
    "ES-CA": (349017, "Cádiz"),
    "ES-CO": (349016, "Córdoba"),
    "ES-GR": (349026, "Granada"),
    "ES-H": (348995, "Huelva"),
    "ES-J": (348998, "Jaén"),
    "ES-MA": (5275848, "Málaga"),
    "ES-SE": (349008, "Sevilla"),
}

# Nombre del criterio en el motor → clave del peso en config.yaml.
CRITERIA = {
    "Superficie": "surface",
    "Pendiente": "slope",
    "Irradiación": "irradiation",
    "Conexión a red": "grid_distance",
    "Espacios protegidos": "protected_area",
    "Acceso / núcleos": "access_urban",
    "Inundabilidad": "flood",
}
# Criterios que varían entre puntos (la superficie es fija: no se calibra).
FEATURES = ["slope", "irradiation", "grid_distance", "protected_area", "access_urban", "flood"]
# Los que puntúan en todos los puntos: la inundabilidad calla donde no hay estudio oficial, así
# que tampoco se le puede ajustar un peso.
FITTED = FEATURES[:-1]
GROUPS = ["plant", "rustic", "natura", "steep", "urban"]
NEGATIVE_GROUPS = GROUPS[1:]

PLANTS_QUERY = """[out:json][timeout:180];
area["ISO3166-2"="ES-AN"]->.a;
(
  way["power"="plant"]["plant:source"="solar"](area.a);
  relation["power"="plant"]["plant:source"="solar"](area.a);
);
out geom;"""

PLACES_QUERY = """[out:json][timeout:120];
area["ISO3166-2"="ES-AN"]->.a;
node["place"~"^(city|town|village)$"](area.a);
out;"""

NOMINATIM_LOOKUP = "https://nominatim.openstreetmap.org/lookup"
SOLAR_LAYER = "MIEA:csolares"
RCCOOR_URL = (
    "http://ovc.catastro.meh.es/ovcservweb/OVCSWLocalizacionRC/OVCCoordenadas.asmx/Consulta_RCCOOR"
)
OFFICIAL_GRID_SOURCE = "Agencia Andaluza de la Energía (oficial)"

_RUSTIC_RC = re.compile(r"^\d{5}[A-Z]\d{8}$")  # PPMMM + sector + polígono(3) + parcela(5)
_URBAN_RC = re.compile(r"^\d{7}[A-Z]{2}\d{4}[A-Z]$")  # manzana-parcela(7) + hoja(7)


# ── Fuentes de datos ───────────────────────────────────────────────────────


def _snapshot(path: Path, refresh: bool, fetch):
    """Lee la copia local de una fuente o la descarga y la guarda."""
    if path.exists() and not refresh:
        return json.loads(path.read_text(encoding="utf-8"))
    data = fetch()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def fetch_provinces_raw(cfg: dict) -> list:
    """Contornos simplificados (~100 m) de las 8 provincias: una sola petición."""
    url = cfg["apis"].get("nominatim_lookup", NOMINATIM_LOOKUP)
    params = {
        "osm_ids": ",".join(f"R{rid}" for rid, _ in PROVINCES.values()),
        "format": "json",
        "polygon_geojson": 1,
        "polygon_threshold": 0.001,
    }
    return http_get(url, params, cfg).json()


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
    return http_get(cfg["apis"]["substations_wfs_base"], params, cfg).json()


def parse_provinces(raw: list) -> dict[str, list[shapes.Ring]]:
    by_id = {rid: iso for iso, (rid, _) in PROVINCES.items()}
    out: dict[str, list[shapes.Ring]] = {}
    for e in raw:
        iso = by_id.get(int(e.get("osm_id", 0)))
        g = e.get("geojson") or {}
        if not iso or g.get("type") not in ("Polygon", "MultiPolygon"):
            continue
        polys = [g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"]
        out[iso] = [[(float(x), float(y)) for x, y in ring] for poly in polys for ring in poly]
    missing = set(PROVINCES) - set(out)
    if missing:
        raise RuntimeError(f"faltan contornos de provincia: {sorted(missing)}")
    return out


def parse_plants(raw: dict) -> list[dict]:
    """Polígonos de plantas solares de OSM (vías y multipolígonos)."""
    plants = []
    for e in raw.get("elements", []):
        tags = e.get("tags", {})
        if e.get("type") == "way":
            outer_ways = [[(p["lon"], p["lat"]) for p in e.get("geometry") or []]]
            inner_ways: list = []
        elif e.get("type") == "relation":
            outer_ways, inner_ways = [], []
            for m in e.get("members", []):
                if m.get("type") != "way" or not m.get("geometry"):
                    continue
                pts = [(p["lon"], p["lat"]) for p in m["geometry"] if p]
                (inner_ways if m.get("role") == "inner" else outer_ways).append(pts)
        else:
            continue
        outers = shapes.assemble_rings(outer_ways)
        inners = shapes.assemble_rings(inner_ways)
        if not outers:
            continue  # vía sin cerrar: error de datos
        rings = outers + inners
        lon, lat = shapes.interior_point(outers, rings)
        plants.append(
            {
                "osm_id": f"{e['type']}/{e['id']}",
                "name": tags.get("name", ""),
                "method": tags.get("plant:method", ""),
                "floating": tags.get("floating") == "yes",
                "location": tags.get("location", ""),
                "area_ha": round(shapes.polygon_area_ha(outers, inners), 2),
                "lon": lon,
                "lat": lat,
                "rings": rings,
                "bbox": shapes.bbox(rings),
            }
        )
    return plants


def is_ground_pv(plant: dict) -> bool:
    """Fotovoltaica en suelo: fuera termosolares, flotantes y cubiertas."""
    return (
        plant["method"] != "thermal"
        and not plant["floating"]
        and plant["location"] not in ("roof", "rooftop", "indoor", "underground")
    )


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


def parse_places(raw: dict) -> list[dict]:
    return [
        {
            "lon": e["lon"],
            "lat": e["lat"],
            "name": e.get("tags", {}).get("name", ""),
            "place": e.get("tags", {}).get("place", ""),
        }
        for e in raw.get("elements", [])
        if e.get("type") == "node" and "lat" in e
    ]


@dataclass
class Sources:
    """Fuentes ya analizadas que necesita el muestreo."""

    provinces: dict[str, list[shapes.Ring]]
    plants: list[dict]
    official: list[dict]
    places: list[dict] = field(default_factory=list)
    timestamps: dict = field(default_factory=dict)

    def __post_init__(self):
        self.prov_bbox = {iso: shapes.bbox(r) for iso, r in self.provinces.items()}
        self.official_big = [
            o
            for o in self.official
            if o["tech"] == "Fotovoltaica" and (o["mw"] or 0) >= OFFICIAL_MIN_MW
        ]
        self.places_by_province: dict[str, list[dict]] = defaultdict(list)
        for pl in self.places:
            iso = self.province_of(pl["lon"], pl["lat"])
            if iso:
                self.places_by_province[iso].append(pl)

    def province_of(self, lon: float, lat: float) -> str | None:
        """Provincia del punto; cerca de una frontera (contorno simplificado)
        se acepta la provincia más próxima a menos de 2 km."""
        for iso, (x0, y0, x1, y1) in self.prov_bbox.items():
            if x0 <= lon <= x1 and y0 <= lat <= y1:
                if shapes.point_in_rings(lon, lat, self.provinces[iso]):
                    return iso
        d, iso = min(
            (shapes.boundary_distance_m(lon, lat, rings), iso)
            for iso, rings in self.provinces.items()
        )
        return iso if d < 2000 else None

    def near_plant(self, lon: float, lat: float) -> bool:
        """¿A menos del margen de exclusión de alguna planta conocida?"""
        pad_lat = PLANT_BUFFER_M / shapes.M_PER_DEG
        pad_lon = pad_lat / max(math.cos(math.radians(lat)), 0.1)
        for p in self.plants:
            x0, y0, x1, y1 = p["bbox"]
            if x0 - pad_lon <= lon <= x1 + pad_lon and y0 - pad_lat <= lat <= y1 + pad_lat:
                if shapes.distance_to_polygon_m(lon, lat, p["rings"]) < PLANT_BUFFER_M:
                    return True
        for o in self.official_big:
            if abs(o["lat"] - lat) < 0.02 and abs(o["lon"] - lon) < 0.025:
                if haversine_km(lat, lon, o["lat"], o["lon"]) < OFFICIAL_BUFFER_KM:
                    return True
        return False


def load_sources(cfg: dict, out_dir: Path, refresh: bool = False) -> Sources:
    raw = out_dir / "raw"
    plants_raw = _snapshot(
        raw / "osm_plants.json", refresh, lambda: overpass_query(PLANTS_QUERY, cfg)
    )
    places_raw = _snapshot(
        raw / "osm_places.json", refresh, lambda: overpass_query(PLACES_QUERY, cfg)
    )
    prov_raw = _snapshot(raw / "provinces.json", refresh, lambda: fetch_provinces_raw(cfg))
    solar_raw = _snapshot(raw / "aae_solar.json", refresh, lambda: fetch_official_solar_raw(cfg))
    _snapshot(raw / "aae_substations.json", refresh, lambda: fetch_official_substations(cfg))
    _snapshot(raw / "aae_lines.json", refresh, lambda: fetch_official_lines(cfg))
    return Sources(
        provinces=parse_provinces(prov_raw),
        plants=parse_plants(plants_raw),
        official=parse_official_solar(solar_raw),
        places=parse_places(places_raw),
        timestamps={
            "osm_plants": plants_raw.get("osm3s", {}).get("timestamp_osm_base"),
            "osm_places": places_raw.get("osm3s", {}).get("timestamp_osm_base"),
        },
    )


# ── Catastro: clase de la parcela en un punto ─────────────────────────────


def _xml_text(root: ET.Element, local: str) -> str | None:
    for el in root.iter():
        if el.tag == local or el.tag.endswith("}" + local):
            return (el.text or "").strip()
    return None


def parse_rccoor(xml: bytes | str) -> dict:
    """Respuesta de ``Consulta_RCCOOR`` → clase catastral de la parcela.

    ``cls`` es ``"RU"`` (rústica), ``"UR"`` (urbana) o ``None`` si no hay
    parcela (mar, calles, cauces: error 16 del Catastro). En rústica, las
    parcelas 9000+ son dominio público (caminos, arroyos): ``public_domain``.
    """
    root = ET.fromstring(xml)
    pc1, pc2 = _xml_text(root, "pc1"), _xml_text(root, "pc2")
    if not (pc1 and pc2):
        code = _xml_text(root, "cod")
        if code == "16":
            return {"ok": True, "rc": None, "cls": None, "public_domain": False}
        return {"ok": False, "error": f"Catastro {code}: {_xml_text(root, 'des')}"}
    rc = (pc1 + pc2).upper()
    if _RUSTIC_RC.match(rc):
        return {"ok": True, "rc": rc, "cls": "RU", "public_domain": int(rc[9:14]) >= 9000}
    if _URBAN_RC.match(rc):
        return {"ok": True, "rc": rc, "cls": "UR", "public_domain": False}
    return {"ok": True, "rc": rc, "cls": "?", "public_domain": False}


def cadastral_class(lat: float, lon: float, cfg: dict) -> dict:
    """Clase catastral en el punto (Catastro OVC, gratis y sin clave)."""
    key = f"catastro:rccoor:{lat:.5f}:{lon:.5f}"
    cached = _cache.get_json(cfg, key, ttl_days=365)
    if cached is not None:
        return cached
    url = cfg["apis"].get("catastro_rccoor", RCCOOR_URL)
    params = {"SRS": "EPSG:4326", "Coordenada_X": f"{lon:.6f}", "Coordenada_Y": f"{lat:.6f}"}
    try:
        result = parse_rccoor(http_get(url, params, cfg).content)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}
    if result.get("ok"):
        _cache.put_json(cfg, key, result)
    return result


# ── Construcción del conjunto etiquetado ───────────────────────────────────


def _polite(fn, *args, pause: float = 0.2):
    """Llama a ``fn`` reintentando fallos; si ha salido a la red, pausa."""
    res: dict = {}
    for attempt in range(API_RETRIES):
        t = time.monotonic()
        res = fn(*args)
        if time.monotonic() - t > 0.05:
            time.sleep(pause)
        if res.get("ok"):
            return res
        time.sleep(2.0 * (attempt + 1))
    return res


def cell_of(lat: float, lon: float) -> str:
    """Celda espacial de ~25 km para el bootstrap por conglomerados."""
    return f"{math.floor(lat / CELL_DEG)}:{math.floor(lon / CELL_DEG)}"


def _point(group: str, iso: str, idx: int, lon: float, lat: float, **extra) -> dict:
    return {
        "id": f"{group}:{iso}:{idx:03d}",
        "label": 1 if group == "plant" else 0,
        "group": group,
        "province": iso,
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "cell": cell_of(lat, lon),
        **extra,
    }


def _accept(group: str, lat: float, lon: float, cfg: dict) -> tuple[bool | None, dict]:
    """¿Vale el candidato para el grupo? ``None`` si una API no respondió."""
    if group in ("rustic", "urban"):
        cat = _polite(cadastral_class, lat, lon, cfg)
        if not cat.get("ok"):
            return None, {}
        if group == "urban":
            return cat["cls"] == "UR", {"catastro": cat["cls"]}
        if cat["cls"] != "RU" or cat["public_domain"]:
            return False, {}
        lc = _polite(get_land_cover, lat, lon, cfg)
        if not lc.get("ok"):
            return None, {}
        return is_rustic(lc["code"]), {"catastro": "RU", "clc": lc["code"]}
    if group == "natura":
        prot = _polite(get_protected, lat, lon, cfg)
        if not prot.get("ok"):
            return None, {}
        return bool(prot.get("inside")), {"natura": prot.get("code", "")}
    if group == "steep":
        sl = _polite(get_slope, lat, lon, cfg)
        if not sl.get("ok"):
            return None, {}
        return sl["slope_pct"] > cfg["thresholds"]["slope"]["max_pct"], {
            "slope_pct": sl["slope_pct"]
        }
    raise ValueError(f"grupo desconocido: {group}")


def sample_group(
    group: str, iso: str, quota: int, src: Sources, cfg: dict, seed: int = SEED
) -> tuple[list[dict], Counter]:
    """Muestrea ``quota`` puntos del grupo en la provincia.

    Cada (grupo, provincia) tiene su propio generador aleatorio derivado de la
    semilla: cambiar una cuota no altera los demás estratos.
    """
    rng = random.Random(f"{seed}:{group}:{iso}")
    rejected: Counter = Counter()
    accepted: list[dict] = []
    towns = src.places_by_province.get(iso, [])
    tries = 0
    while len(accepted) < quota and tries < quota * MAX_TRIES_PER_POINT:
        tries += 1
        if group == "urban":
            if not towns:
                break
            town = towns[rng.randrange(len(towns))]
            lon, lat = shapes.offset_point(
                town["lon"],
                town["lat"],
                rng.uniform(0, URBAN_JITTER_M),
                rng.uniform(0, 2 * math.pi),
            )
            if src.province_of(lon, lat) != iso:
                rejected["other_province"] += 1
                continue
        else:
            lon, lat = shapes.random_point_in(src.provinces[iso], rng, src.prov_bbox[iso])
        lon, lat = round(lon, 6), round(lat, 6)
        if src.near_plant(lon, lat):
            rejected["near_plant"] += 1
            continue
        ok, info = _accept(group, lat, lon, cfg)
        if ok is None:
            rejected["api_error"] += 1
            continue
        if not ok:
            rejected["not_" + group] += 1
            continue
        accepted.append(_point(group, iso, len(accepted), lon, lat, candidate=tries, **info))
    if len(accepted) < quota:
        log.warning("%s/%s: %d de %d puntos", group, iso, len(accepted), quota)
    return accepted, rejected


def positives(src: Sources) -> tuple[list[dict], Counter]:
    """Un punto interior por planta FV en suelo de al menos MIN_PLANT_HA."""
    points, skipped = [], Counter()
    by_prov: Counter = Counter()
    for p in sorted(src.plants, key=lambda q: q["osm_id"]):
        if not is_ground_pv(p):
            skipped["not_ground_pv"] += 1
            continue
        if p["area_ha"] < MIN_PLANT_HA:
            skipped["small"] += 1
            continue
        iso = src.province_of(p["lon"], p["lat"])
        if iso is None:
            skipped["no_province"] += 1
            continue
        official = any(
            shapes.distance_to_polygon_m(o["lon"], o["lat"], p["rings"]) <= 1000
            for o in src.official
            if o["tech"] == "Fotovoltaica"
            and abs(o["lat"] - p["lat"]) < 0.1
            and abs(o["lon"] - p["lon"]) < 0.12
        )
        points.append(
            _point(
                "plant",
                iso,
                by_prov[iso],
                p["lon"],
                p["lat"],
                osm_id=p["osm_id"],
                area_ha=p["area_ha"],
                official_match=official,
            )
        )
        by_prov[iso] += 1
    return points, skipped


def describe_land(points: list[dict], cfg: dict, workers: int = 3) -> None:
    """Añade clase catastral y cubierta CORINE a los puntos que no la tengan
    (descriptivo: permite comparar sobre qué suelo están las plantas)."""

    def one(pt: dict) -> None:
        if "catastro" not in pt:
            cat = _polite(cadastral_class, pt["lat"], pt["lon"], cfg)
            pt["catastro"] = cat.get("cls") if cat.get("ok") else "error"
        if "clc" not in pt:
            lc = _polite(get_land_cover, pt["lat"], pt["lon"], cfg)
            pt["clc"] = lc.get("code") if lc.get("ok") else "error"

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(one, points))


def build_dataset(
    cfg: dict, out_dir: Path, seed: int = SEED, refresh: bool = False, workers: int = 3
) -> tuple[list[dict], dict]:
    """Construye el conjunto etiquetado. Los estratos (grupo, provincia) son
    independientes y se muestrean en paralelo; el resultado no depende del
    orden en que terminen."""
    src = load_sources(cfg, out_dir, refresh)
    points, skipped = positives(src)
    n_pos = Counter(p["province"] for p in points)
    log.info("Positivos: %d plantas (%s)", len(points), dict(sorted(n_pos.items())))
    strata = [
        (group, iso, n_pos[iso] * NEG_PER_POS if group == "rustic" else CLEAR_PER_PROVINCE)
        for group in NEGATIVE_GROUPS
        for iso in sorted(PROVINCES)
    ]

    def run(stratum):
        group, iso, quota = stratum
        got, rej = sample_group(group, iso, quota, src, cfg, seed)
        log.info("%s/%s: %d de %d puntos (rechazos %s)", group, iso, len(got), quota, dict(rej))
        return got, rej

    rejected: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for (group, iso, _), (got, rej) in zip(strata, ex.map(run, strata), strict=True):
            points.extend(got)
            rejected[f"{group}:{iso}"] = dict(rej)
    describe_land(points, cfg, workers)
    meta = {
        "seed": seed,
        "built": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "osm_timestamps": src.timestamps,
        "plants_parsed": len(src.plants),
        "positives_skipped": dict(skipped),
        "official_pv_points": sum(o["tech"] == "Fotovoltaica" for o in src.official),
        "official_pv_ge_1mw": len(src.official_big),
        "rejected": rejected,
        "params": {
            "surface_m2": SURFACE_M2,
            "min_plant_ha": MIN_PLANT_HA,
            "neg_per_pos": NEG_PER_POS,
            "clear_per_province": CLEAR_PER_PROVINCE,
            "plant_buffer_m": PLANT_BUFFER_M,
            "official_buffer_km": OFFICIAL_BUFFER_KM,
            "urban_jitter_m": URBAN_JITTER_M,
        },
        "counts": {g: sum(p["group"] == g for p in points) for g in GROUPS},
    }
    _write_jsonl(out_dir / "points.jsonl", points)
    (out_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), "utf-8")
    return points, meta


# ── Precarga de la caché (consultas por lotes) ─────────────────────────────
#
# Overpass público va muy cargado (5-40 s por consulta de contexto) y es el
# cuello de botella: ~1.100 consultas sueltas son horas. La precarga lanza la
# MISMA consulta del motor para varios puntos en una sola petición, separados
# por marcadores, y guarda cada bloque —analizado con la misma función del
# motor— con la misma clave de caché. ``evaluate_parcel`` lo encuentra después
# como si lo hubiera pedido él (un test comprueba que el texto es idéntico).


def batch_context_query(points: list[tuple[float, float]], cfg: dict) -> str:
    """Consulta de contexto del motor para varios puntos, con separadores."""
    radius = context.urban_radius_m(cfg)
    blocks = []
    for i, (lat, lon) in enumerate(points):
        lines = context.build_context_query(lat, lon, radius).strip().splitlines()
        body = "\n".join(line for line in lines if not line.strip().startswith("[out:json]"))
        blocks.append(f'{body}\nmake sep idx="{i}";\nout;')
    return f"[out:json][timeout:{60 * len(points)}];\n" + "\n".join(blocks)


def split_batch(elements: list[dict], n: int) -> list[list[dict]] | None:
    """Reparte la salida por puntos; ``None`` si faltan separadores (salida
    cortada por el servidor)."""
    blocks: list[list[dict]] = []
    cur: list[dict] = []
    for e in elements:
        if e.get("type") == "sep":
            blocks.append(cur)
            cur = []
        else:
            cur.append(e)
    return blocks if len(blocks) == n else None


def prefetch_contexts(
    points: list[dict],
    cfg: dict,
    batch: int = 5,
    mirrors: list[str] | None = None,
    pause: float = 2.0,
    max_failures: int = 10,
) -> dict:
    """Precarga el contexto OSM de los puntos sin caché, un hilo por espejo.

    Un lote fallido vuelve a la cola con espera exponencial (lo que pide
    Overpass cuando está saturado) y se abandona tras ``max_failures``.
    """
    todo = [
        (p["lat"], p["lon"])
        for p in points
        if _cache.get_json(cfg, context.cache_key(p["lat"], p["lon"]), ttl_days=30) is None
    ]
    queue = deque((todo[i : i + batch], 0) for i in range(0, len(todo), batch))
    lock = threading.Lock()
    done = {"points": 0, "failed_batches": 0, "dropped_points": 0}
    mirrors = mirrors or list(cfg["apis"]["overpass_mirrors"][:2])

    def worker(mirror: str) -> None:
        apis = {**cfg["apis"], "overpass_mirrors": [mirror], "overpass_base": None}
        apis["overpass_timeout_s"] = 60 + 40 * batch
        pinned = {**cfg, "apis": apis}
        while True:
            with lock:
                if not queue:
                    return
                chunk, fails = queue.popleft()
            try:
                data = overpass_query(batch_context_query(chunk, cfg), pinned, retries=1)
                blocks = split_batch(data.get("elements", []), len(chunk))
                if blocks is None:
                    raise RuntimeError("salida incompleta")
            except Exception as e:  # noqa: BLE001
                log.info("Lote de contexto fallido en %s (%s)", mirror.split("/")[2], e)
                with lock:
                    done["failed_batches"] += 1
                    if fails + 1 < max_failures:
                        queue.append((chunk, fails + 1))
                    else:
                        done["dropped_points"] += len(chunk)
                time.sleep(min(pause * 5 * 2**fails, 120.0))
                continue
            for (lat, lon), elements in zip(chunk, blocks, strict=True):
                _cache.put_json(
                    cfg, context.cache_key(lat, lon), context.parse_context(lat, lon, elements)
                )
            with lock:
                done["points"] += len(chunk)
                if done["points"] % 50 < len(chunk):
                    log.info("Contexto OSM: %d/%d puntos", done["points"], len(todo))
            time.sleep(pause)

    threads = [threading.Thread(target=worker, args=(m,), daemon=True) for m in mirrors]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return {"needed": len(todo), **done}


def warm_point_caches(points: list[dict], cfg: dict, workers: int = 2, pause: float = 0.2) -> int:
    """Precarga las demás fuentes del motor (Natura, pendiente, PVGIS, red, inundación),
    en paralelo con la de Overpass. Devuelve cuántos puntos las tienen todas."""

    lock = threading.Lock()
    done = [0]

    def one(p: dict) -> bool:
        ok = True
        for fn in (get_protected, get_slope, get_pv_yield, get_grid, get_flood):
            ok = _polite(fn, p["lat"], p["lon"], cfg, pause=pause).get("ok", False) and ok
        with lock:
            done[0] += 1
            if done[0] % 100 == 0:
                log.info("Otras fuentes: %d/%d puntos", done[0], len(points))
        return ok

    with ThreadPoolExecutor(max_workers=workers) as ex:
        return sum(ex.map(one, points))


def prefetch(
    points: list[dict],
    cfg: dict,
    batch: int = 5,
    mirrors: list[str] | None = None,
    warm_workers: int = 3,
) -> dict:
    """Precarga toda la caché que necesita ``score``: Overpass por lotes y el
    resto de fuentes a la vez (servicios distintos, sin competir entre sí)."""
    with ThreadPoolExecutor(max_workers=1) as ex:
        warm = ex.submit(warm_point_caches, points, cfg, warm_workers)
        ctx = prefetch_contexts(points, cfg, batch=batch, mirrors=mirrors)
        complete = warm.result()
    log.info("Precarga: contexto %s; otras fuentes completas en %d puntos", ctx, complete)
    return {"context": ctx, "other_sources_complete": complete}


# ── Puntuación con el motor real ───────────────────────────────────────────


def is_missing(c: CriterionScore) -> bool:
    return c.detail.startswith("No disponible")


def result_row(point: dict, res) -> dict:
    """Fila serializable con la puntuación del motor y cada criterio."""
    crit = {}
    for c in res.criteria:
        crit[CRITERIA[c.name]] = {
            "score": c.score,
            "value": c.value,
            "hard_fail": c.hard_fail,
            "needs_review": c.needs_review,
            "missing": is_missing(c),
            "detail": c.detail,
            "source": c.source,
            "status": c.meta.get("status"),
        }
    return {
        **point,
        "score": res.overall_score,
        "verdict": res.verdict,
        "criteria": crit,
        "missing": [k for k, v in crit.items() if v["missing"]],
    }


def score_point(point: dict, cfg: dict, ctx: dict | None = None) -> dict:
    parcel = Parcel(
        id=point["id"],
        title=point["id"],
        lat=point["lat"],
        lon=point["lon"],
        size_m2=SURFACE_M2,
        source="calibration",
        coord_precision=PRECISION_EXACT,
    )
    return result_row(point, evaluate_parcel(parcel, cfg, ctx))


def score_points(
    points: list[dict], cfg: dict, workers: int = 2, pause: float = 0.5, passes: int = 3
) -> list[dict]:
    """Puntúa todos los puntos; repite los que se quedaron sin algún dato."""

    def one(pt):
        t = time.monotonic()
        row = score_point(pt, cfg)
        if time.monotonic() - t > 0.3:  # ha salido a la red: pausa cortés
            time.sleep(pause)
        return row

    rows: dict[str, dict] = {}
    todo = list(points)
    for attempt in range(passes):
        done = 0
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for row in ex.map(one, todo):
                rows[row["id"]] = row
                done += 1
                if done % 50 == 0:
                    log.info("Puntuados %d/%d", done, len(todo))
        todo = [pt for pt in points if rows[pt["id"]]["missing"]]
        log.info("Pasada %d: %d puntos con datos incompletos", attempt + 1, len(todo))
        if not todo:
            break
        time.sleep(30.0 * (attempt + 1))
    return [rows[pt["id"]] for pt in points]


# ── Análisis ───────────────────────────────────────────────────────────────


def current_weights(cfg: dict) -> dict[str, float]:
    """Pesos de config.yaml con las claves de :data:`CRITERIA`."""
    w = cfg["weights"]
    return {k: float(w.get(k, 0.0)) for k in CRITERIA.values()}


def combined_score(criteria: dict[str, float], weights: dict[str, float]) -> float:
    """Media ponderada 0-100 como en ``evaluate_parcel`` (pesos normalizados
    sobre los criterios presentes)."""
    wsum = sum(weights.get(k, 0.0) for k in criteria) or 1.0
    return round(sum(s * weights.get(k, 0.0) for k, s in criteria.items()) / wsum, 1)


def exact_verdict(score: float, hard_fail: bool, held: bool, cfg: dict) -> str:
    """Veredicto del motor para una coordenada EXACTA (las de la calibración):
    descarte automático primero, después umbrales. ``held``: algo impide el
    VIABLE por alta que sea la nota. Se comprueba contra ``evaluate_parcel`` en
    cada análisis (``consistency``)."""
    v = cfg["verdict"]
    if hard_fail:
        return "DESCARTAR"
    if score >= v["viable_min_score"]:
        return "REVISAR" if held else "VIABLE"
    return "REVISAR" if score >= v["review_min_score"] else "DESCARTAR"


@dataclass
class Scenario:
    """Puntuaciones de una fila bajo un supuesto (catálogo de red, pesos…)."""

    scores: dict[str, float]  # criterio → 0-100 (falta el que no puntúa)
    hard: dict[str, bool]  # criterio → descarte automático
    review: dict[str, bool]  # criterio → lo deja como mucho en REVISAR
    grid_km: float | None = None

    def total(self, weights: dict[str, float], drop: tuple[str, ...] = ()) -> float:
        return combined_score({k: s for k, s in self.scores.items() if k not in drop}, weights)

    def hard_fail(self, drop: tuple[str, ...] = ()) -> bool:
        return any(h for k, h in self.hard.items() if k not in drop)

    def verdict(self, weights: dict[str, float], cfg: dict) -> str:
        held = any(self.review.values())
        return exact_verdict(self.total(weights), self.hard_fail(), held, cfg)

    def engine_key(self, weights: dict[str, float], drop: tuple[str, ...] = ()) -> float:
        """Orden del motor: lo descartado por regla dura, siempre al final."""
        return self.total(weights, drop) - (1000.0 if self.hard_fail(drop) else 0.0)


def row_scenario(row: dict, km: float | None = None) -> Scenario:
    """Las puntuaciones guardadas de una fila, tal como salieron del motor."""
    crit = row["criteria"]
    return Scenario(
        {k: c["score"] for k, c in crit.items() if c["score"] is not None},
        {k: c["hard_fail"] for k, c in crit.items()},
        {k: c["needs_review"] for k, c in crit.items()},
        km,
    )


def nearest_substation(lat: float, lon: float, subs: list[dict]) -> tuple[float, dict]:
    best_d, best = math.inf, {}
    for s in subs:
        d = haversine_km(lat, lon, s["lat"], s["lon"])
        if d < best_d:
            best_d, best = d, s
    return best_d, best


def grid_result(lat: float, lon: float, subs: list[dict]) -> dict:
    """Lo que devolvería ``get_grid`` con otro catálogo de subestaciones."""
    d, s = nearest_substation(lat, lon, subs)
    return {
        "ok": True,
        "substation_km": round(d, 2),
        "substation_name": s.get("name", ""),
        "substation_voltage": s.get("voltage", ""),
        "substation_owner": s.get("owner", ""),
        "powerline_km": None,
        "source": OFFICIAL_GRID_SOURCE,
    }


def _grid(
    lat: float, lon: float, subs: list[dict], lines: list[Line], cfg: dict
) -> tuple[CriterionScore, float]:
    """Criterio de red del motor con otro catálogo, y la distancia en km sin
    el redondeo a 0,1 km del criterio (para la AUC del valor bruto)."""
    res = with_near_line(grid_result(lat, lon, subs), lat, lon, lines, cfg)
    return grid_criterion(res, cfg), res["substation_km"]


def plant_edge_km(plant: dict, subs: list[dict]) -> float:
    """Distancia (km) del borde del polígono de la planta a la subestación más cercana."""
    near = [
        s
        for s in subs
        if abs(s["lat"] - plant["lat"]) < 0.3 and abs(s["lon"] - plant["lon"]) < 0.35
    ]
    return min(
        (shapes.distance_to_polygon_m(s["lon"], s["lat"], plant["rings"]) / 1000.0 for s in near),
        default=math.inf,
    )


def leak_suspects(subs: list[dict], plants: list[dict], radius_km: float = LEAK_RADIUS_KM):
    """Subestaciones a menos de ``radius_km`` del polígono de alguna planta."""
    out = []
    pad = radius_km / 111.0 * 1.5
    for s in subs:
        for p in plants:
            x0, y0, x1, y1 = p["bbox"]
            if not (x0 - pad <= s["lon"] <= x1 + pad and y0 - pad <= s["lat"] <= y1 + pad):
                continue
            if shapes.distance_to_polygon_m(s["lon"], s["lat"], p["rings"]) < radius_km * 1000:
                out.append(s)
                break
    return out


def lines_to(subs: list[dict], lines: list[Line], radius_km: float = LEAK_RADIUS_KM) -> list[Line]:
    """Líneas que empiezan o acaban a menos de ``radius_km`` de alguna de esas subestaciones."""

    def ends_there(line: Line) -> bool:
        ends = [path[i] for path in line[0] for i in (0, -1)]
        return any(
            haversine_km(y, x, s["lat"], s["lon"]) < radius_km for x, y in ends for s in subs
        )

    return [line for line in lines if ends_there(line)]


def _auc_ci(pos_neg_rows: list[dict], key, n_boot: int, seed: int) -> dict:
    """AUC y su intervalo del 95 % por bootstrap de celdas espaciales."""
    labels = [r["label"] for r in pos_neg_rows]
    scores = [key(r) for r in pos_neg_rows]
    value = stats.auc_labels(scores, labels)
    cells = [r["cell"] for r in pos_neg_rows]
    lo, hi = stats.interval(stats.auc_replicas(scores, labels, cells, n_boot, seed))
    return {
        "auc": round(value, 3),
        "ci": [round(lo, 3), round(hi, 3)],
        "n_pos": sum(labels),
        "n_neg": len(labels) - sum(labels),
    }


def _share(values: list[bool]) -> float | None:
    return round(sum(values) / len(values), 3) if values else None


def _median(values: list[float]) -> float | None:
    return round(statistics.median(values), 2) if values else None


def bin_table(pos: list[float], neg: list[float], edges: list[float]) -> list[dict]:
    """Reparto de positivos y negativos por tramos y su cociente («lift»)."""
    rows = []
    bounds = [-math.inf, *edges, math.inf]
    for lo, hi in zip(bounds, bounds[1:], strict=False):
        sp = sum(lo < v <= hi for v in pos) / len(pos) if pos else 0.0
        sn = sum(lo < v <= hi for v in neg) / len(neg) if neg else 0.0
        label = (
            f"≤ {hi:g}"
            if lo == -math.inf
            else (f"> {lo:g}" if hi == math.inf else f"{lo:g}–{hi:g}")
        )
        rows.append(
            {
                "bin": label,
                "plants": round(sp, 3),
                "rustic": round(sn, 3),
                "lift": round(sp / sn, 2) if sn else None,
            }
        )
    return rows


def _features(r: dict, scen: dict[str, Scenario]) -> list[float]:
    return [scen[r["id"]].scores[k] / 100.0 for k in FITTED]


def fit_weights(rows: list[dict], scen: dict[str, Scenario], current: dict[str, float]) -> dict:
    """Pesos ajustados con todos los puntos (sin validar: solo informativos)."""
    X, y = [_features(r, scen) for r in rows], [r["label"] for r in rows]
    _, beta = stats.fit_nonneg_logistic(X, y)
    return _normalize(dict(zip(FITTED, beta, strict=True)), current)


def lopo_weights(
    rows: list[dict],
    scen: dict[str, Scenario],
    current: dict[str, float],
    n_boot: int = N_BOOT,
    seed: int = SEED,
) -> dict:
    """Validación dejando fuera cada provincia: pesos ajustados frente a los
    actuales y a pesos iguales, siempre puntuando la provincia no vista."""

    def x_of(r):
        return _features(r, scen)

    def lin(w, x):
        return sum(wi * xi for wi, xi in zip(w, x, strict=True))

    w_cur = [current[k] for k in FITTED]
    w_eq = [1.0] * len(FITTED)
    held: list[dict] = []
    per_prov = {}
    fold_weights = {}
    for iso in sorted(PROVINCES):
        train = [r for r in rows if r["province"] != iso]
        test = [r for r in rows if r["province"] == iso]
        if not test or not any(r["label"] for r in test):
            continue
        _, beta = stats.fit_nonneg_logistic([x_of(r) for r in train], [r["label"] for r in train])
        fold_weights[iso] = _normalize(dict(zip(FITTED, beta, strict=True)), current)
        for r in test:
            x = x_of(r)
            held.append(
                {
                    "label": r["label"],
                    "cell": r["cell"],
                    "province": iso,
                    "current": lin(w_cur, x),
                    "equal": lin(w_eq, x),
                    "fitted": lin(beta, x),
                }
            )
        sub = [h for h in held if h["province"] == iso]
        per_prov[iso] = {
            name: round(stats.auc_labels([h[name] for h in sub], [h["label"] for h in sub]), 3)
            for name in ("current", "equal", "fitted")
        } | {"n_pos": sum(h["label"] for h in sub), "n_neg": sum(1 - h["label"] for h in sub)}

    def pooled(name, sample):
        return stats.auc_labels([h[name] for h in sample], [h["label"] for h in sample])

    def replicas(name):
        labels, cells = [h["label"] for h in held], [h["cell"] for h in held]
        return stats.auc_replicas([h[name] for h in held], labels, cells, n_boot, seed)

    gain = pooled("fitted", held) - pooled("current", held)
    lo, hi = stats.interval(
        [f - c for f, c in zip(replicas("fitted"), replicas("current"), strict=True)]
    )
    improved = sum(v["fitted"] > v["current"] for v in per_prov.values())
    adopt = adopt_new_weights(gain, lo, improved)
    return {
        "pooled": {name: round(pooled(name, held), 3) for name in ("current", "equal", "fitted")},
        "gain_fitted_vs_current": round(gain, 3),
        "gain_ci": [round(lo, 3), round(hi, 3)],
        "provinces_improved": improved,
        "per_province": per_prov,
        "fold_weights": fold_weights,
        "fitted_weights_all": fit_weights(rows, scen, current),
        "decision_rule": {
            "min_gain": MIN_AUC_GAIN,
            "ci_lower_above_zero": True,
            "min_provinces_improved": MIN_PROVINCES_IMPROVED,
        },
        "adopt": adopt,
    }


def adopt_new_weights(gain: float, ci_low: float, provinces_improved: int) -> bool:
    """Regla de decisión fijada antes de ver los resultados (ver constantes)."""
    return gain >= MIN_AUC_GAIN and ci_low > 0 and provinces_improved >= MIN_PROVINCES_IMPROVED


def _normalize(beta: dict[str, float], current: dict[str, float]) -> dict[str, float]:
    """Coeficientes → pesos que suman lo mismo que los actuales de esos criterios."""
    budget = sum(current[k] for k in beta)
    total = sum(beta.values()) or 1.0
    return {k: round(budget * v / total, 3) for k, v in beta.items()}


def analyze(
    rows: list[dict],
    cfg: dict,
    plants: list[dict],
    subs: list[dict],
    lines: list[Line],
    n_boot: int = N_BOOT,
) -> dict:
    weights = current_weights(cfg)
    report: dict = {"counts": {}, "excluded_incomplete": {}}
    complete = [r for r in rows if not r["missing"]]
    for g in GROUPS:
        report["counts"][g] = sum(r["group"] == g for r in complete)
        report["excluded_incomplete"][g] = sum(r["group"] == g and bool(r["missing"]) for r in rows)
    report["grid_not_official"] = sum(
        r["criteria"]["grid_distance"]["source"] != OFFICIAL_GRID_SOURCE for r in complete
    )

    # 1) Coherencia: recombinar lo guardado reproduce exactamente al motor.
    bad_score = bad_verdict = bad_grid = 0
    for r in complete:
        s = row_scenario(r)
        bad_score += s.total(weights) != r["score"]
        bad_verdict += s.verdict(weights, cfg) != r["verdict"]
    # 2) Supuestos de red: catálogo completo, y sin subestaciones sospechosas ni las líneas
    #    que llegan a ellas (también se tendieron, quizá, para la planta).
    big = [p for p in plants if p["area_ha"] >= MIN_PLANT_HA]
    suspects = leak_suspects(subs, big)
    suspect_ids = {id(s) for s in suspects}
    clean_subs = [s for s in subs if id(s) not in suspect_ids]
    suspect_lines = lines_to(suspects, lines)
    suspect_line_ids = {id(line) for line in suspect_lines}
    clean_lines = [line for line in lines if id(line) not in suspect_line_ids]
    orig: dict[str, Scenario] = {}
    clean: dict[str, Scenario] = {}
    for r in complete:
        g_orig, km_orig = _grid(r["lat"], r["lon"], subs, lines, cfg)
        g_clean, km_clean = _grid(r["lat"], r["lon"], clean_subs, clean_lines, cfg)
        base = orig[r["id"]] = row_scenario(r, km_orig)
        stored = r["criteria"]["grid_distance"]
        bad_grid += (g_orig.score, g_orig.hard_fail, g_orig.needs_review) != (
            stored["score"],
            stored["hard_fail"],
            stored["needs_review"],
        )
        clean[r["id"]] = Scenario(
            {**base.scores, "grid_distance": g_clean.score},
            {**base.hard, "grid_distance": g_clean.hard_fail},
            {**base.review, "grid_distance": g_clean.needs_review},
            km_clean,
        )
    report["consistency"] = {
        "score_mismatches": bad_score,
        "verdict_mismatches": bad_verdict,
        "grid_mismatches": bad_grid,
    }

    P = [r for r in complete if r["group"] == "plant"]
    R = [r for r in complete if r["group"] == "rustic"]
    seed = SEED

    # 3) AUC de la puntuación (motor completo y solo la media ponderada).
    aucs = {}
    for neg in ["rustic", *NEGATIVE_GROUPS[1:], "all"]:
        sub = P + [r for r in complete if r["label"] == 0 and (neg == "all" or r["group"] == neg)]
        aucs[neg] = {
            "engine": _auc_ci(sub, lambda r: orig[r["id"]].engine_key(weights), n_boot, seed),
            "weighted": _auc_ci(sub, lambda r: orig[r["id"]].total(weights), n_boot, seed),
        }
    report["auc"] = aucs
    agri = P + [r for r in R if str(r.get("clc", "")).startswith("2")]
    report["auc_agricultural_rustic"] = {
        "engine": _auc_ci(agri, lambda r: orig[r["id"]].engine_key(weights), n_boot, seed),
        "weighted": _auc_ci(agri, lambda r: orig[r["id"]].total(weights), n_boot, seed),
    }
    # Robustez: plantas confirmadas por el registro oficial y por tamaño (las
    # pequeñas suelen ser del boom de 2008, cerca de núcleos; las grandes,
    # recientes y conectadas a subestaciones de transporte).
    subsets = {
        "official_match": [r for r in P if r.get("official_match")],
        "2-10 ha": [r for r in P if r.get("area_ha", 0) < 10],
        "10-50 ha": [r for r in P if 10 <= r.get("area_ha", 0) < 50],
        ">= 50 ha": [r for r in P if r.get("area_ha", 0) >= 50],
    }
    report["auc_plant_subsets"] = {
        name: {
            "engine": _auc_ci(sub + R, lambda r: orig[r["id"]].engine_key(weights), n_boot, seed),
            "weighted": _auc_ci(sub + R, lambda r: orig[r["id"]].total(weights), n_boot, seed),
            "grid_raw_clean": _auc_ci(
                sub + R, lambda r: -(clean[r["id"]].grid_km or 0.0), n_boot, seed
            ),
        }
        for name, sub in subsets.items()
    }

    # 4) AUC por criterio (plantas frente a rústico), puntuación y valor bruto.
    passing = [r for r in P + R if not clean[r["id"]].hard_fail()]
    raw = {
        "slope": lambda r: -(r["criteria"]["slope"]["value"] or 0.0),
        "irradiation": lambda r: r["criteria"]["irradiation"]["value"] or 0.0,
        "grid_distance": lambda r: -(orig[r["id"]].grid_km or 0.0),
        "access_urban": lambda r: -(r["criteria"]["access_urban"]["value"] or 99.0),
    }
    per_crit = {}
    for k in FEATURES:
        with_score = [r for r in P + R if k in orig[r["id"]].scores]
        per_crit[k] = {
            "score_all": _auc_ci(with_score, lambda r, k=k: orig[r["id"]].scores[k], n_boot, seed),
            "score_passing": _auc_ci(
                [r for r in with_score if not clean[r["id"]].hard_fail()],
                lambda r, k=k: clean[r["id"]].scores[k],
                n_boot,
                seed,
            ),
        }
        if k in raw:
            per_crit[k]["raw_all"] = _auc_ci(P + R, raw[k], n_boot, seed)
    per_crit["grid_distance"]["score_all_clean"] = _auc_ci(
        P + R, lambda r: clean[r["id"]].scores["grid_distance"], n_boot, seed
    )
    per_crit["grid_distance"]["raw_all_clean"] = _auc_ci(
        P + R, lambda r: -(clean[r["id"]].grid_km or 0.0), n_boot, seed
    )
    report["auc_by_criterion"] = per_crit

    # 5) Reglas de descarte: qué parte de cada grupo tumba cada una.
    rules = {}
    for k in ("protected_area", "slope", "grid_distance"):
        rules[k] = {
            g: _share([orig[r["id"]].hard[k] for r in complete if r["group"] == g]) for g in GROUPS
        }
    rules["grid_distance_clean"] = {
        g: _share([clean[r["id"]].hard["grid_distance"] for r in complete if r["group"] == g])
        for g in GROUPS
    }
    rules["any"] = {
        g: _share([orig[r["id"]].hard_fail() for r in complete if r["group"] == g]) for g in GROUPS
    }
    report["hard_rules"] = rules

    # 6) Veredictos por grupo (configuración actual).
    report["verdicts"] = {
        g: dict(Counter(r["verdict"] for r in complete if r["group"] == g)) for g in GROUPS
    }

    # 7) Fuga de información por la red eléctrica.
    def km(rs, sc):
        return [sc[r["id"]].grid_km for r in rs if sc[r["id"]].grid_km is not None]

    edge = [plant_edge_km(p, subs) for p in big if is_ground_pv(p)]
    no_grid = ("grid_distance",)
    report["leakage"] = {
        "substations": len(subs),
        "suspects": len(suspects),
        "lines": len(lines),
        "suspect_lines": len(suspect_lines),
        "suspect_owners": dict(Counter(s.get("owner", "") for s in suspects)),
        "plants_with_substation_within_1km_of_polygon": _share([d < 1.0 for d in edge]),
        "median_km": {
            "plants_orig": _median(km(P, orig)),
            "plants_clean": _median(km(P, clean)),
            "rustic_orig": _median(km(R, orig)),
            "rustic_clean": _median(km(R, clean)),
        },
        "share_le_2km": {
            "plants_orig": _share([d <= 2 for d in km(P, orig)]),
            "plants_clean": _share([d <= 2 for d in km(P, clean)]),
            "rustic_orig": _share([d <= 2 for d in km(R, orig)]),
            "rustic_clean": _share([d <= 2 for d in km(R, clean)]),
        },
        "auc_engine": {
            "orig": aucs["rustic"]["engine"],
            "clean": _auc_ci(P + R, lambda r: clean[r["id"]].engine_key(weights), n_boot, seed),
            "without_grid": _auc_ci(
                P + R, lambda r: orig[r["id"]].engine_key(weights, no_grid), n_boot, seed
            ),
        },
        "auc_weighted": {
            "orig": aucs["rustic"]["weighted"],
            "clean": _auc_ci(P + R, lambda r: clean[r["id"]].total(weights), n_boot, seed),
            "without_grid": _auc_ci(
                P + R, lambda r: orig[r["id"]].total(weights, no_grid), n_boot, seed
            ),
        },
        "verdicts_clean": {
            g: dict(
                Counter(clean[r["id"]].verdict(weights, cfg) for r in complete if r["group"] == g)
            )
            for g in ("plant", "rustic")
        },
    }

    # 8) Pesos: validación dejando fuera una provincia (red sin fuga).
    report["weights_current"] = weights
    report["lopo"] = lopo_weights(passing, clean, weights, n_boot, seed)
    report["lopo_leaky_grid"] = {"fitted_weights_all": fit_weights(passing, orig, weights)}

    # 9) Diagnóstico de umbrales: reparto por tramos del valor bruto.
    def vals(rs, k):
        return [r["criteria"][k]["value"] for r in rs if r["criteria"][k]["value"] is not None]

    report["bins"] = {
        "grid_km_clean": bin_table(km(P, clean), km(R, clean), [1, 2, 5, 10, 15]),
        "grid_km_orig": bin_table(km(P, orig), km(R, orig), [1, 2, 5, 10, 15]),
        "slope_pct": bin_table(vals(P, "slope"), vals(R, "slope"), [5, 10, 15, 25, 30]),
        "yield_kwh_kwp": bin_table(
            vals(P, "irradiation"), vals(R, "irradiation"), [1500, 1600, 1650, 1700, 1750]
        ),
        "town_km": bin_table(
            vals(P, "access_urban"), vals(R, "access_urban"), [0.5, 1.5, 3, 5, 10, 15]
        ),
    }
    report["categorical"] = {
        "protected": {
            g: dict(
                Counter(
                    r["criteria"]["protected_area"]["status"] for r in complete if r["group"] == g
                )
            )
            for g in ("plant", "rustic")
        },
        "flood": {
            g: dict(Counter(r["criteria"]["flood"]["status"] for r in complete if r["group"] == g))
            for g in GROUPS
        },
        "catastro": {
            g: dict(Counter(str(r.get("catastro")) for r in complete if r["group"] == g))
            for g in GROUPS
        },
        "clc_level1": {
            g: dict(Counter(str(r.get("clc", "?"))[:1] for r in complete if r["group"] == g))
            for g in GROUPS
        },
        "official_match_share": _share([bool(r.get("official_match")) for r in P]),
    }
    report["by_province"] = {
        iso: {g: sum(r["province"] == iso and r["group"] == g for r in complete) for g in GROUPS}
        for iso in sorted(PROVINCES)
    }
    return report


# ── Informe en Markdown ────────────────────────────────────────────────────


def _fmt(a: dict) -> str:
    return f"{a['auc']:.3f} ({a['ci'][0]:.3f}–{a['ci'][1]:.3f})"


def render_markdown(rep: dict, meta: dict | None = None) -> str:
    lines = ["# Calibration report (generated)", ""]
    if meta:
        lines += [
            f"Built {meta.get('built')} · seed {meta.get('seed')} · OSM snapshot "
            f"{(meta.get('osm_timestamps') or {}).get('osm_plants')}",
            "",
        ]
    lines += ["## Sample", "", "| Group | Points | Excluded (incomplete data) |", "|---|---:|---:|"]
    for g in GROUPS:
        lines.append(f"| {g} | {rep['counts'][g]} | {rep['excluded_incomplete'][g]} |")
    c = rep["consistency"]
    lines += [
        "",
        f"Consistency with `evaluate_parcel`: {c['score_mismatches']} score, "
        f"{c['verdict_mismatches']} verdict and {c['grid_mismatches']} grid mismatches; "
        f"{rep['grid_not_official']} points scored without the official grid catalogue.",
        "",
        "## AUC (95 % spatial bootstrap CI)",
        "",
        "| Plants vs | Engine (hard rules + score) | Weighted score only |",
        "|---|---|---|",
    ]
    for neg, a in rep["auc"].items():
        lines.append(f"| {neg} | {_fmt(a['engine'])} | {_fmt(a['weighted'])} |")
    a = rep["auc_agricultural_rustic"]
    lines.append(f"| rustic, agricultural only | {_fmt(a['engine'])} | {_fmt(a['weighted'])} |")
    lines += [
        "",
        "Plant subsets vs rustic:",
        "",
        "| Plants | n | Engine | Weighted | Grid distance (no suspects) |",
        "|---|---:|---|---|---|",
    ]
    for name, a in rep.get("auc_plant_subsets", {}).items():
        lines.append(
            f"| {name} | {a['engine']['n_pos']} | {_fmt(a['engine'])} | {_fmt(a['weighted'])} | "
            f"{_fmt(a['grid_raw_clean'])} |"
        )
    lines += [
        "",
        "## AUC by criterion (plants vs rustic)",
        "",
        "| Criterion | Score, all | Score, passing hard rules | Raw value |",
        "|---|---|---|---|",
    ]
    for k, v in rep["auc_by_criterion"].items():
        rawv = _fmt(v["raw_all"]) if "raw_all" in v else "—"
        n = v["score_all"]
        # El que no puntúa en todas partes solo se mide donde puntúa: hay que decirlo.
        partial = n["n_pos"] + n["n_neg"] < rep["counts"]["plant"] + rep["counts"]["rustic"]
        name = f"{k} (only {n['n_pos']} plants and {n['n_neg']} rustic points have it)"
        lines.append(
            f"| {name if partial else k} | {_fmt(n)} | {_fmt(v['score_passing'])} | {rawv} |"
        )
    g = rep["auc_by_criterion"]["grid_distance"]
    lines.append(
        f"| grid_distance (no suspect substations) | {_fmt(g['score_all_clean'])} | — | "
        f"{_fmt(g['raw_all_clean'])} |"
    )
    lines += ["", "## Hard rules: share of each group discarded", ""]
    lines += ["| Rule | " + " | ".join(GROUPS) + " |", "|---|" + "---:|" * len(GROUPS)]
    for rule, shares in rep["hard_rules"].items():
        lines.append(f"| {rule} | " + " | ".join(f"{shares[g]}" for g in GROUPS) + " |")
    lines += [
        "",
        "## Verdicts",
        "",
        "| Group | VIABLE | REVISAR | DESCARTAR |",
        "|---|---:|---:|---:|",
    ]
    for grp, v in rep["verdicts"].items():
        lines.append(
            f"| {grp} | {v.get('VIABLE', 0)} | {v.get('REVISAR', 0)} | {v.get('DESCARTAR', 0)} |"
        )
    zones = ["inundable 10", "inundable 100", "inundable 500", "seco", "sin estudiar"]
    lines += ["", "## Official flood zones", "", "| Group | " + " | ".join(zones) + " |"]
    lines.append("|---|" + "---:|" * len(zones))
    for grp, n in rep["categorical"]["flood"].items():
        lines.append(f"| {grp} | " + " | ".join(str(n.get(z, 0)) for z in zones) + " |")
    lk = rep["leakage"]
    lines += [
        "",
        "## Grid leakage",
        "",
        f"{lk['suspects']} of {lk['substations']} substations lie within "
        f"{LEAK_RADIUS_KM:g} km of a plant polygon; "
        f"{lk['plants_with_substation_within_1km_of_polygon']} of plants have one that close. "
        f"«Without suspects» also drops the {lk['suspect_lines']} of {lk['lines']} power lines "
        "that end at one of them.",
        "",
        "| | Original catalogue | Without suspects | Without grid criterion |",
        "|---|---|---|---|",
        f"| Engine AUC | {_fmt(lk['auc_engine']['orig'])} | {_fmt(lk['auc_engine']['clean'])} | "
        f"{_fmt(lk['auc_engine']['without_grid'])} |",
        f"| Weighted AUC | {_fmt(lk['auc_weighted']['orig'])} | {_fmt(lk['auc_weighted']['clean'])} | "
        f"{_fmt(lk['auc_weighted']['without_grid'])} |",
        "",
        f"Median distance to substation (km): plants {lk['median_km']['plants_orig']} → "
        f"{lk['median_km']['plants_clean']}, rustic {lk['median_km']['rustic_orig']} → "
        f"{lk['median_km']['rustic_clean']}.",
    ]
    lo = rep["lopo"]
    lines += [
        "",
        "## Weights: leave-one-province-out",
        "",
        "| Held-out province | Current | Equal | Fitted | Plants | Rustic |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for iso, v in lo["per_province"].items():
        lines.append(
            f"| {iso} | {v['current']} | {v['equal']} | {v['fitted']} | {v['n_pos']} | {v['n_neg']} |"
        )
    p = lo["pooled"]
    lines += [
        f"| **pooled** | **{p['current']}** | **{p['equal']}** | **{p['fitted']}** | | |",
        "",
        f"Gain fitted − current: {lo['gain_fitted_vs_current']} (95 % CI {lo['gain_ci'][0]} to "
        f"{lo['gain_ci'][1]}); better in {lo['provinces_improved']} of {len(lo['per_province'])} "
        f"provinces → **{'adopt' if lo['adopt'] else 'keep current weights'}**.",
        "",
        "| Criterion | Current | Fitted (all data, clean grid) | Fitted (leaky grid) |",
        "|---|---:|---:|---:|",
    ]
    for k in FITTED:
        lines.append(
            f"| {k} | {rep['weights_current'][k]} | {lo['fitted_weights_all'][k]} | "
            f"{rep['lopo_leaky_grid']['fitted_weights_all'][k]} |"
        )
    lines += ["", "## Threshold diagnostics (share of plants vs rustic per bin)", ""]
    for name, table in rep["bins"].items():
        lines += [f"**{name}**", "", "| Bin | Plants | Rustic | Lift |", "|---|---:|---:|---:|"]
        lines += [f"| {b['bin']} | {b['plants']} | {b['rustic']} | {b['lift']} |" for b in table]
        lines.append("")
    return "\n".join(lines) + "\n"


# ── Entrada/salida y CLI ───────────────────────────────────────────────────


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _read_jsonl(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m solar_agent.calibration",
        description="Calibra los pesos del motor con plantas FV ya construidas.",
    )
    ap.add_argument("step", choices=["build", "prefetch", "score", "analyze", "all"])
    ap.add_argument("--config", help="config.yaml alternativo")
    ap.add_argument("--out-dir", default="output/calibration")
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--refresh", action="store_true", help="volver a descargar las fuentes")
    ap.add_argument("--workers", type=int, default=2, help="hilos al puntuar (Overpass)")
    ap.add_argument("--build-workers", type=int, default=3, help="estratos en paralelo")
    ap.add_argument("--pause", type=float, default=0.5, help="pausa (s) tras cada llamada")
    ap.add_argument("--boot", type=int, default=N_BOOT, help="réplicas bootstrap")
    ap.add_argument("--batch", type=int, default=5, help="puntos por consulta Overpass")
    ap.add_argument(
        "--mirror", action="append", help="espejo Overpass a usar (repetible; por defecto, dos)"
    )
    ap.add_argument("--warm-workers", type=int, default=3, help="hilos para las demás fuentes")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("urllib3").setLevel(logging.ERROR)
    cfg = load_config(args.config)
    out = Path(args.out_dir)
    if args.step in ("build", "all"):
        build_dataset(cfg, out, seed=args.seed, refresh=args.refresh, workers=args.build_workers)
    if args.step in ("prefetch", "all"):
        prefetch(
            _read_jsonl(out / "points.jsonl"),
            cfg,
            batch=args.batch,
            mirrors=args.mirror,
            warm_workers=args.warm_workers,
        )
    if args.step in ("score", "all"):
        rows = score_points(_read_jsonl(out / "points.jsonl"), cfg, args.workers, args.pause)
        _write_jsonl(out / "scored.jsonl", rows)
    if args.step in ("analyze", "all"):
        rows = _read_jsonl(out / "scored.jsonl")
        src = load_sources(cfg, out)
        subs = json.loads((out / "raw" / "aae_substations.json").read_text(encoding="utf-8"))
        lines = json.loads((out / "raw" / "aae_lines.json").read_text(encoding="utf-8"))
        rep = analyze(rows, cfg, src.plants, subs, lines, n_boot=args.boot)
        meta_path = out / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else None
        (out / "report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2), "utf-8")
        (out / "report.md").write_text(render_markdown(rep, meta), "utf-8")
        print(render_markdown(rep, meta))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
