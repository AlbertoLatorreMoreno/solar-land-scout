"""Clase catastral (rústica o urbana) de la parcela que hay en un punto."""

from __future__ import annotations

import logging
import re
import time
import xml.etree.ElementTree as ET

from . import cache as _cache
from .geolocate import CatastroLimitError, _first_text, _ovc_get, normalize_ref, wrong_control

log = logging.getLogger(__name__)

RCCOOR_URL = (
    "http://ovc.catastro.meh.es/ovcservweb/OVCSWLocalizacionRC/OVCCoordenadas.asmx/Consulta_RCCOOR"
)
_RUSTIC_RC = re.compile(r"^\d{5}[A-Z]\d{8}$")  # PPMMM + sector + polígono(3) + parcela(5)
_URBAN_RC = re.compile(r"^\d{7}[A-Z]{2}\d{4}[A-Z]$")  # manzana-parcela(7) + hoja(7)
# Si el Catastro no contesta, no se espera a cada parcela: se le deja en paz un rato.
_PAUSE_S = 600
_down_until = [0.0]


def parse_rccoor(xml: bytes | str) -> dict:
    """Respuesta de ``Consulta_RCCOOR`` → clase catastral de la parcela.

    ``cls`` es ``"RU"`` (rústica), ``"UR"`` (urbana), ``"?"`` (otra referencia: diseminado…)
    o ``None`` si no hay parcela (mar, calles, cauces: error 16 del Catastro). En rústica,
    las parcelas 9000+ son dominio público (caminos, arroyos): ``public_domain``.
    """
    root = ET.fromstring(xml)
    pc1, pc2 = _first_text(root, "pc1"), _first_text(root, "pc2")
    if not (pc1 and pc2):
        code = _first_text(root, "cod")
        if code == "16":
            return {"ok": True, "rc": None, "cls": None, "public_domain": False}
        return {"ok": False, "error": f"Catastro {code}: {_first_text(root, 'des')}"}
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
        result = parse_rccoor(_ovc_get(url, params, cfg).content)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e), "limited": isinstance(e, CatastroLimitError)}
    if result.get("ok"):
        _cache.put_json(cfg, key, result)
    return result


def land_class(lat: float, lon: float, ref: str, cfg: dict) -> dict:
    """``cls`` del terreno, ``rc`` y, si el punto no lo aclara, ``hold``: por qué revisarlo.

    Una referencia rústica bien escrita ya lo dice, sin red. Una urbana no basta para
    descartar (puede ser la casa de la finca o estar mal copiada): decide el punto.
    """
    rc = normalize_ref(ref)
    if _RUSTIC_RC.match(rc) and int(rc[9:]) < 9000 and not wrong_control(ref):
        return {"cls": "RU", "rc": rc, "hold": ""}
    res = {"ok": False}
    if time.time() >= _down_until[0]:
        res = cadastral_class(lat, lon, cfg)
        if not res["ok"] and not res.get("limited"):
            _down_until[0] = time.time() + _PAUSE_S
            log.warning("El Catastro no dice la clase del suelo (%s)", res["error"])
    if not res["ok"]:
        why = "El Catastro no contesta y no se sabe si el suelo es rústico o urbano: "
        return {"cls": "", "rc": "", "hold": why + "vuelve a analizarla más tarde."}
    cls, rc = res["cls"] or "", res["rc"] or ""
    move = "Comprueba la coordenada: tiene que caer dentro de la finca."
    hold = ""
    if not rc:
        hold = f"En ese punto el Catastro no tiene ninguna parcela (calle, río o mar). {move}"
    elif res["public_domain"]:
        cls = ""
        hold = f"El punto cae en un camino, arroyo u otro dominio público (RC {rc}). {move}"
    elif cls == "?":
        cls = ""
        hold = (
            f"El punto cae en una construcción aislada u otra parcela especial (RC {rc}), que "
            "no dice si el suelo es rústico. Pide la referencia del terreno."
        )
    return {"cls": cls, "rc": rc, "hold": hold}
