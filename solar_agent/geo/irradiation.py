"""Recurso solar mediante PVGIS (Comisión Europea, JRC). Gratis y sin clave."""

from __future__ import annotations

import logging

from . import cache as _cache
from . import http_get

log = logging.getLogger(__name__)


def get_pv_yield(lat: float, lon: float, cfg: dict) -> dict:
    """Producción específica anual (kWh/kWp) e irradiación anual sobre el
    plano (kWh/m²) para una ubicación, usando PVGIS PVcalc."""
    plant = cfg["plant"]
    tilt = plant.get("panel_tilt_deg", 30)
    az = plant.get("panel_azimuth_deg", 0)
    loss = plant.get("system_loss_pct", 14)
    key = f"pvgis:{lat:.4f}:{lon:.4f}:{tilt}:{az}:{loss}"
    cached = _cache.get_json(cfg, key, ttl_days=120)
    if cached is not None:
        return cached

    params = {
        "lat": lat,
        "lon": lon,
        "peakpower": 1,
        "loss": loss,
        "angle": tilt,
        "aspect": az,
        "mountingplace": "free",
        "pvtechchoice": "crystSi",
        "outputformat": "json",
    }
    try:
        r = http_get(cfg["apis"]["pvgis_base"], params, cfg)
        if not r.text.lstrip().startswith("{"):  # en mantenimiento redirige a una página
            raise ValueError("PVGIS está fuera de servicio ahora")
        fixed = r.json()["outputs"]["totals"]["fixed"]
        result = {
            "ok": True,
            "specific_yield": float(fixed["E_y"]),
            "plane_irradiation": float(fixed["H(i)_y"]),
        }
        _cache.put_json(cfg, key, result)
        return result
    except Exception as e:  # noqa: BLE001
        log.debug("PVGIS no disponible: %s", e)
        return {"ok": False, "error": str(e)}
