"""Una parcela desde las descargas del Catastro, sin pasar por su servicio web.

El servicio web corta al llegar a un límite de peticiones por hora. La geometría
del municipio (:mod:`.catastro_atom`) y, si está, su descarga CAT
(:mod:`.catastro_cat`) ya dicen si una parcela existe, cuánto mide y dónde está.
"""

from __future__ import annotations

import re

from .catastro_atom import (
    atom_municipalities,
    find_municipality,
    from_utm,
    is_public_domain,
    municipality_parcels,
)
from .catastro_cat import cat_details

_RUSTIC = re.compile(r"^\d{5}[A-Z]\d{8}$")


def local_parcel(ref: str, cfg: dict, municipality: str = "", province: str = "") -> dict | None:
    """Ficha con las claves de ``cadastral_ref_details`` más ``lat`` y ``lon``.

    None si no está en las descargas. Una referencia urbana no dice su municipio:
    hace falta ``municipality``.
    """
    rustic = bool(_RUSTIC.match(ref))
    code = ref[:5] if rustic else find_municipality(cfg, province, municipality)
    muni = municipality_parcels(cfg, code) if code else None
    parcel = muni.parcels.get(ref) if muni else None
    if parcel is None:
        return None
    lat, lon = from_utm(parcel.x, parcel.y, muni.zone)
    det = cat_details(ref, cfg) or {}
    return {
        "ref": ref,
        "cls": "RU" if rustic else "UR",
        "municipality": atom_municipalities(cfg, code[:2]).get(code, {}).get("nombre", ""),
        "province": province,
        "use": "",
        "surface_m2": round(parcel.area_m2),
        "poligono": str(int(ref[6:9])) if rustic else "",
        "parcela": str(int(ref[9:])) if rustic else "",
        "paraje": det.get("paraje", ""),
        "crops": list(det.get("crops", []))[:4],
        "address": "",
        "names": list(det.get("names", [])),
        "buildings": list(det.get("buildings", [])),
        "lat": round(lat, 7),
        "lon": round(lon, 7),
    }


def has_cat(ref: str, cfg: dict) -> bool:
    """¿Está la parcela en la descarga CAT? Entonces no hace falta preguntar a la web."""
    return cat_details(ref, cfg) is not None


def local_ref(cfg: dict, province: str, municipality: str, polygon: str, parcel: str) -> str | None:
    """Referencia de «polígono X, parcela Y» en la geometría del municipio."""
    code = find_municipality(cfg, province, municipality)
    muni = municipality_parcels(cfg, code) if code else None
    if muni is None or not (str(polygon).isdigit() and str(parcel).isdigit()):
        return None
    tail = f"{int(polygon):03d}{int(parcel):05d}"
    hits = [
        r for r in muni.parcels if _RUSTIC.match(r) and r[6:] == tail and not is_public_domain(r)
    ]
    return hits[0] if len(hits) == 1 else None
