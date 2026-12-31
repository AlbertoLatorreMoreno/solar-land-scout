"""Cubierta del suelo en un punto: CORINE Land Cover 2018 (Copernicus / EEA).

Servicio ArcGIS REST oficial de la Agencia Europea de Medio Ambiente, el mismo
proveedor que la Red Natura 2000 del motor. Gratis y sin clave. Se usa para la
calibración (distinguir suelo rústico de urbano o de agua al muestrear puntos);
el motor de puntuación no lo consulta.

Códigos de 3 dígitos (nomenclatura CORINE): 1xx superficies artificiales,
2xx agrícolas, 3xx forestales y seminaturales, 4xx humedales, 5xx agua. La
unidad mínima cartografiada es de 25 ha: es una clasificación del entorno del
punto, no de la parcela exacta.
"""

from __future__ import annotations

import logging

from . import cache as _cache
from . import http_get

log = logging.getLogger(__name__)

DEFAULT_CLC_URL = (
    "https://image.discomap.eea.europa.eu/arcgis/rest/services/Corine/CLC2018_WM/MapServer/0/query"
)
SOURCE = "CORINE Land Cover 2018 (Copernicus, EEA)"

# Tejido urbano continuo/discontinuo y zonas industriales o comerciales.
URBAN_CODES = frozenset({"111", "112", "121"})


def is_rustic(code: str | None) -> bool:
    """Suelo agrícola (2xx) o forestal/seminatural (3xx): aproximación al
    suelo rústico. Excluye lo artificial (1xx), humedales (4xx) y agua (5xx)."""
    return bool(code) and code[0] in "23"


def is_urban(code: str | None) -> bool:
    return code in URBAN_CODES


def get_land_cover(lat: float, lon: float, cfg: dict) -> dict:
    """Código CORINE 2018 en el punto: ``{"ok": True, "code": "211", ...}``.

    ``code`` es ``None`` si el punto no cae en ningún polígono (fuera de la
    cobertura). Solo se cachean las respuestas correctas.
    """
    key = f"clc2018:{lat:.5f}:{lon:.5f}"
    cached = _cache.get_json(cfg, key, ttl_days=365)
    if cached is not None:
        return cached
    url = cfg["apis"].get("corine_clc2018", DEFAULT_CLC_URL)
    params = {
        "geometry": f"{lon},{lat}",
        "geometryType": "esriGeometryPoint",
        "inSR": 4326,
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": "Code_18",
        "returnGeometry": "false",
        "f": "json",
    }
    try:
        data = http_get(url, params, cfg).json()
        if "error" in data:
            raise RuntimeError(f"EEA error: {data['error']}")
        if "features" not in data:
            raise RuntimeError("la EEA contesta sin la lista de polígonos")
        feats = data["features"]
        code = feats[0].get("attributes", {}).get("Code_18") if feats else None
        result = {"ok": True, "code": code, "source": SOURCE}
    except Exception as e:  # noqa: BLE001
        log.debug("CORINE no disponible: %s", e)
        return {"ok": False, "error": str(e)}
    _cache.put_json(cfg, key, result)
    return result
