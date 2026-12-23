"""Nomenclátor Geográfico de Andalucía (NGA, del IECA): topónimos rurales.

OpenStreetMap apenas tiene la toponimia menor del campo andaluz (parajes,
cortijos, arroyos). El NGA, con unos 232.000 nombres, sí: en los lotes del
piloto encontró «Los Montoya», «Los Pozuelos» o «El Encinar», que OSM no
conocía. Servicio WFS público y sin clave (deegree), tipo ``app:Entidad``.

Las respuestas se cachean en disco como el resto de servicios públicos.
"""

from __future__ import annotations

import logging
import re
import time
import unicodedata
from xml.sax.saxutils import escape

from . import http_get
from .cache import get_json, put_json

log = logging.getLogger(__name__)

NGA_WFS = "http://www.ideandalucia.es/wfs-nga/services"
_NS = "http://www.deegree.org/app"
_FEATURE = re.compile(r"<app:Entidad\b.*?</app:Entidad>", re.S)
_POS = re.compile(
    r"<gml:pos[^>]*>\s*([-\d.]+)\s+([-\d.]+)\s*<|<gml:coordinates[^>]*>([-\d.]+),([-\d.]+)"
)
_last_call = [0.0]


def plain(s: str) -> str:
    """Mayúsculas sin tildes ni signos: «Mitación» → «MITACION»."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).upper()
    return " ".join(re.sub(r"[^A-Z0-9Ñ]", " ", s).split())


def _pattern(word: str) -> str:
    """Patrón LIKE tolerante a tildes: las vocales pasan a comodín de un carácter."""
    w = escape(re.sub(r"[*.!]", "", word))
    return re.sub(r"[AEIOUÁÉÍÓÚÜaeiouáéíóúü]", ".", w)


def _like(prop: str, value: str) -> str:
    return (
        '<ogc:PropertyIsLike wildCard="*" singleChar="." escapeChar="!" matchCase="false">'
        f"<ogc:PropertyName>app:{prop}</ogc:PropertyName><ogc:Literal>*{value}*</ogc:Literal>"
        "</ogc:PropertyIsLike>"
    )


def _longest(words: list[str]) -> str:
    return max(words, key=len) if words else ""


# Palabras que acompañan a muchos topónimos («Hoyo de…», «Cortijo de…»): no
# sirven como clave de búsqueda si el nombre tiene otra más distintiva.
_WEAK = {
    "HOYO", "HAZA", "CORTIJO", "CORTIJADA", "LOMA", "CERRO", "LEVANTE", "PONIENTE", "PAGO",
    "SITIO", "PARAJE", "CAMINO", "ARROYO", "HUERTA", "VEGA", "DEHESA", "HACIENDA", "LLANO",
    "LLANOS", "ALTO", "BAJO", "CHICO", "GRANDE", "VIEJO", "VIEJA", "NUEVO", "NUEVA", "VENTA",
    "FUENTE", "MOLINO", "TIERRA", "SUERTE", "CERCA", "FINCA",
}  # fmt: skip


def key_word(name: str) -> str:
    """La palabra más distintiva de un topónimo: «Hoyo de Montoya» → «MONTOYA»."""
    words = [w for w in plain(name).split() if len(w) >= 3]
    strong = [w for w in words if w not in _WEAK and len(w) >= 4]
    return _longest(strong or words)


def municipality_matches(nga_muni: str, listing_muni: str) -> bool:
    """¿Es el municipio del NGA el del anuncio? Tolera tildes, artículos y guiones."""
    a = {w for w in plain(nga_muni).split() if len(w) >= 4}
    b = {w for w in plain(listing_muni).split() if len(w) >= 4}
    return bool(a and b) and (a <= b or b <= a)


# Tipos del NGA que son sitios donde vive gente (no parajes, playas ni castillos).
SETTLEMENTS = {"Entidad Singular INE", "Población", "EATIM, ELA", "Capital de Municipio"}


def bare(name: str) -> tuple[str, ...]:
    """Las palabras de un nombre sin artículos ni orden: «Rinconada (La)» = «La Rinconada»."""
    return tuple(sorted(w for w in plain(name).split() if w not in {"EL", "LA", "LOS", "LAS"}))


def settlement_municipalities(cfg: dict, name: str) -> set[str]:
    """Municipios que tienen un núcleo de población llamado así.

    Los portales ponen a veces el núcleo donde va el municipio: «Castell de Ferro» es
    de Gualchos. Si el nombre ya es el de un municipio, solo devuelve ese.
    """
    target = bare(name)
    homes = {
        h["municipio"]
        for h in nga_search(cfg, name, limit=500)
        if h["tipo"] in SETTLEMENTS and bare(h["nombre"]) == target
    }
    return {m for m in homes if bare(m) == target} or homes


def _parse(xml: str) -> list[dict]:
    out = []
    for f in _FEATURE.findall(xml or ""):

        def get(tag: str, f=f) -> str:
            m = re.search(rf"<app:{tag}>([^<]*)</app:{tag}>", f)
            return m.group(1).strip() if m else ""

        pos = _POS.search(f)
        if not pos:
            continue
        x, y = (pos.group(1), pos.group(2)) if pos.group(1) else (pos.group(3), pos.group(4))
        out.append(
            {
                "nombre": get("nombre"),
                "tipo": get("tipo"),
                "municipio": get("municipio"),
                "lat": round(float(y), 6),
                "lon": round(float(x), 6),
            }
        )
    return out


def nga_search(cfg: dict, name: str, municipality: str = "", limit: int = 30) -> list[dict]:
    """Topónimos del NGA cuyo nombre contiene la palabra más distintiva de ``name``.

    Si se da ``municipality``, filtra en el servidor por su palabra más larga y
    luego comprueba el municipio sin tildes. Devuelve ``[{nombre, tipo,
    municipio, lat, lon}]`` (WGS84). Un fallo de red devuelve ``[]`` sin cachear.
    """
    kw = key_word(name)
    if not kw:
        return []
    key = f"nga:v2:{kw}|{plain(municipality)}|{limit}"
    cached = get_json(cfg, key, ttl_days=180)
    if cached is not None:
        return cached
    conds = [_like("nombre", _pattern(kw))]
    mwords = [w for w in plain(municipality).split() if len(w) >= 4]
    if mwords:
        conds.append(_like("municipio", _pattern(_longest(mwords))))
    body = conds[0] if len(conds) == 1 else "<ogc:And>" + "".join(conds) + "</ogc:And>"
    flt = (
        f'<ogc:Filter xmlns:ogc="http://www.opengis.net/ogc" xmlns:app="{_NS}">{body}</ogc:Filter>'
    )
    wait = 0.3 - (time.time() - _last_call[0])
    if wait > 0:
        time.sleep(wait)
    try:
        r = http_get(
            cfg["apis"].get("nga_wfs", NGA_WFS),
            {
                "SERVICE": "WFS",
                "VERSION": "1.1.0",
                "REQUEST": "GetFeature",
                "TYPENAME": "app:Entidad",
                "NAMESPACE": f"xmlns(app={_NS})",
                "MAXFEATURES": str(limit),
                "SRSNAME": "EPSG:4326",
                "FILTER": flt,
            },
            cfg,
        )
        _last_call[0] = time.time()
        text = r.text
    except Exception as e:  # noqa: BLE001
        log.warning("Nomenclátor de Andalucía falló para %r: %s", name, e)
        return []
    if "ServiceException" in text[:500]:
        log.warning("Nomenclátor de Andalucía: %s", text[:200])
        return []
    items = _parse(text)
    # El nombre debe contener la palabra clave (el servidor la compara sin tildes).
    items = [i for i in items if kw in plain(i["nombre"]).split()]
    if municipality:
        items = [i for i in items if municipality_matches(i["municipio"], municipality)]
    put_json(cfg, key, items)
    return items
