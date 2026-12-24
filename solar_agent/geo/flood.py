"""Zonas inundables oficiales, punto a punto (SNCZI del MITECO, servidas por el IGN).

Una sola petición ``GetFeatureInfo`` devuelve las cinco láminas de agua (ríos: 10, 100 y
500 años; mar: 100 y 500) y el terreno que se levantó para estudiarlas. El servicio no
documenta sus valores; se comprobaron en el Guadalquivir, el Genil y el Guadalhorce:

* un número positivo es el **calado** en metros;
* ``999`` es «dentro del estudio y seco en ese periodo»: sale en laderas diez metros por
  encima del agua, y el mapa oficial las deja sin pintar;
* ``0``, ``-9999`` y ``-3,4e38`` son «sin dato». Las láminas del mar ni siquiera salen en
  la respuesta cuando el punto está tierra adentro, fuera de su cobertura.

El mapa solo cubre las áreas de riesgo significativo (ARPSI): que un punto no salga no
prueba que no se inunde. Por eso ``studied`` separa lo estudiado y seco de lo que nadie ha
estudiado.
"""

from __future__ import annotations

import logging
import math
import re

from . import cache as _cache
from . import http_get

log = logging.getLogger(__name__)

SOURCE = "SNCZI (MITECO), mapa oficial de peligrosidad por inundación"
# Por si la config.yaml propia de alguien es anterior a este criterio y no trae la dirección.
DEFAULT_WMS = "https://servicios.idee.es/wms-inspire/riesgos-naturales/inundaciones"
CACHE_DAYS = 180  # los mapas se revisan cada seis años
DRY = 999.0
NO_DATA = 0.0

# Cómo se llama cada lámina en la respuesta → (clave, capa que se pide).
_LAYERS = {
    "FluvialT010": ("t10", "NZ.Flood.FluvialT10"),
    "FluvialT100": ("t100", "NZ.Flood.FluvialT100"),
    "FluvialT500": ("t500", "NZ.Flood.FluvialT500"),
    "MarinaT100": ("sea100", "NZ.Flood.MarinaT100"),
    "MarinaT500": ("sea500", "NZ.Flood.MarinaT500"),
    "SNCZI_MDT": ("terrain", "EL.GridCoverage"),
}
# De la más frecuente a la más rara: manda la primera que tenga agua.
_PERIODS = (("t10", 10), ("t100", 100), ("sea100", 100), ("t500", 500), ("sea500", 500))

_VALUE_RX = re.compile(r"FeatureType '[^']*:(\w+)':\s*-+\s*GRAY_INDEX = (\S+)")

# Ventana de la consulta: 1 m por píxel, para que conteste la lámina con más detalle (de
# lejos el servicio usa copias reducidas y en las orillas cambia el resultado).
_HALF_M, _PIXELS = 50, 101


def build_params(lat: float, lon: float) -> dict:
    dlat = _HALF_M / 111_320
    dlon = dlat / math.cos(math.radians(lat))
    layers = ",".join(layer for _, layer in _LAYERS.values())
    return {
        "SERVICE": "WMS",
        "VERSION": "1.3.0",
        "REQUEST": "GetFeatureInfo",
        "CRS": "CRS:84",
        "BBOX": f"{lon - dlon:.7f},{lat - dlat:.7f},{lon + dlon:.7f},{lat + dlat:.7f}",
        "WIDTH": _PIXELS,
        "HEIGHT": _PIXELS,
        "I": _PIXELS // 2,
        "J": _PIXELS // 2,
        "LAYERS": layers,
        "QUERY_LAYERS": layers,
        "STYLES": "",
        "FORMAT": "image/png",
        "INFO_FORMAT": "text/plain",
        "FEATURE_COUNT": 10,
    }


def parse_feature_info(text: str) -> dict[str, float]:
    """Valor de cada lámina en el punto; la que no llega hasta él cuenta como sin dato.

    Las de los ríos cubren toda la península. Si falta alguna es que el servicio ha cambiado
    o ha fallado, y se avisa: callado se leería como «sin estudiar»."""
    raw: dict[str, float] = {}
    for name, value in _VALUE_RX.findall(text):
        for prefix, (key, _) in _LAYERS.items():
            if name.startswith(prefix):
                raw.setdefault(key, float(value))
    missing = [key for key in ("t10", "t100", "t500") if key not in raw]
    if missing:
        raise ValueError(f"respuesta inesperada del mapa de inundación (falta {missing[0]})")
    return {key: raw.get(key, NO_DATA) for key, _ in _LAYERS.values()}


def classify(raw: dict[str, float]) -> dict:
    """Lo que dicen los valores: ``years`` (periodo más frecuente con agua, o ``None``),
    ``depth_m`` (su calado), ``sea`` y ``studied``."""
    for key, years in _PERIODS:
        if 0 < raw[key] < DRY:
            depth, sea = round(raw[key], 2), key.startswith("sea")
            return {"years": years, "depth_m": depth, "sea": sea, "studied": True}
    # Seco de verdad: marcado como tal en 500 años, o con el terreno levantado para el estudio
    # y sin agua. El terreno no está en todas las cuencas: si falta, no se da por estudiado.
    surveyed = raw["terrain"] > -1000 and raw["terrain"] != NO_DATA
    studied = raw["t500"] == DRY or surveyed
    return {"years": None, "depth_m": None, "sea": False, "studied": studied}


def get_flood(lat: float, lon: float, cfg: dict) -> dict:
    """Zona inundable oficial en el punto. En caché quedan los valores en bruto."""
    key = f"flood:v1:{lat:.5f}:{lon:.5f}"
    raw = _cache.get_json(cfg, key, ttl_days=CACHE_DAYS)
    if raw is None:
        try:
            url = cfg["apis"].get("flood_wms", DEFAULT_WMS)
            raw = parse_feature_info(http_get(url, build_params(lat, lon), cfg).text)
        except Exception as e:  # noqa: BLE001
            log.debug("Mapa de inundación no disponible: %s", e)
            return {"ok": False, "error": str(e), "source": SOURCE}
        _cache.put_json(cfg, key, raw)
    return {"ok": True, "raw": raw, **classify(raw), "source": SOURCE}
