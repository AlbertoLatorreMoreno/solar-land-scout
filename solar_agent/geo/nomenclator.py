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

from . import haversine_km, http_get
from .cache import get_json, put_json
from .municipios import (
    PROVINCIA,
    municipality_matches,
    municipio_oficial,
    municipios_oficiales,
    palabras_municipio,
)

log = logging.getLogger(__name__)

NGA_WFS = "http://www.ideandalucia.es/wfs-nga/services"
_NS = "http://www.deegree.org/app"
_FEATURE = re.compile(r"<app:Entidad\b.*?</app:Entidad>", re.S)
_POS = re.compile(
    r"<gml:pos[^>]*>\s*([-\d.]+)\s+([-\d.]+)\s*<|<gml:coordinates[^>]*>([-\d.]+),([-\d.]+)"
)
# La respuesta entera: con el cierre, que una cortada a medias no lleva.
_COLLECTION = re.compile(
    r"[^<]*(?:<\?.*?\?>\s*|<!--.*?-->\s*)*"
    r"<((?:\w+:)?)FeatureCollection\b(?:[^>]*/>|.*</\1FeatureCollection>)\s*",
    re.S,
)
_last_call = [0.0]


def plain(s: str) -> str:
    """Mayúsculas sin tildes ni signos: «Mitación» → «MITACION»."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).upper()
    return " ".join(re.sub(r"[^A-Z0-9Ñ]", " ", s).split())


def _pattern(word: str) -> str:
    """Patrón LIKE tolerante a tildes: vocales y ñ pasan a comodín de un carácter."""
    w = escape(re.sub(r"[*.!]", "", word))
    return re.sub(r"[AEIOUÁÉÍÓÚÜÑaeiouáéíóúüñ]", ".", w)


def _with_enye(word: str, name: str) -> str:
    """``word``, que sale de ``plain(name)``, con la ñ que tuviera: «CANADA» → «CAÑADA»."""
    # plain() quita la ñ, pero respeta las cifras: se marca con un 0.
    marked = plain(re.sub("ñ", "0", unicodedata.normalize("NFC", name), flags=re.I))
    for w in marked.split():
        if w.replace("0", "N") == word:
            return w.replace("0", "Ñ")
    return word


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


# Tipos del NGA que son sitios donde vive gente (no parajes, playas ni castillos).
SETTLEMENTS = {"Entidad Singular INE", "Población", "EATIM, ELA", "Capital de Municipio"}


ARTICLES = {"EL", "LA", "LOS", "LAS"}


def bare(name: str) -> tuple[str, ...]:
    """Las palabras de un nombre sin artículos ni orden: «Rinconada (La)» = «La Rinconada»."""
    return tuple(sorted(w for w in plain(name).split() if w not in ARTICLES))


def settlement_municipalities(cfg: dict, name: str) -> set[str] | None:
    """Municipios que tienen un núcleo de población llamado así; None si no se sabe.

    Los portales ponen a veces el núcleo donde va el municipio: «Castell de Ferro» es
    de Gualchos. Si el nombre ya es el de un municipio, solo devuelve ese. No se sabe si el
    nomenclátor no contesta o si su lista puede venir cortada.
    """
    items = _search(cfg, name, "", 500, whole=True)
    if items is None:
        return None
    target, said = bare(name), palabras_municipio(name)
    towns = [(h["nombre"], h["municipio"]) for h in items if h["tipo"] in SETTLEMENTS]
    homes = {m for n, m in towns if bare(n) == target}
    own = {m for m in homes if bare(m) == target}
    exact = {m for m in own if palabras_municipio(m) == said}
    if exact:
        return exact
    # Al municipio que solo cambia en el artículo no se le toma por otro: «La Granada» es, en
    # la lista oficial, La Granada de Riotinto, y los sitios que empiezan por «La Cala» están
    # en otra provincia que Cala. «La Pizarra» no tiene otro, y es Pizarra.
    listed = municipios_oficiales(name)
    extra_article = said[0] in ARTICLES
    rivals = {
        _province(m)
        for n, m in towns
        if extra_article and m not in own and palabras_municipio(n)[: len(said)] == said
    }
    other = {
        m
        for m in own
        if (listed and municipio_oficial(m) not in listed)
        or (rivals and _province(m) not in rivals)
    }
    return (homes if extra_article else own or homes) - other


def nearest_home(cfg: dict, name: str, lat: float, lon: float) -> str:
    """De los núcleos que se llaman así, el municipio del más cercano al punto, o «»."""
    target = bare(name)
    towns = [
        h
        for h in _search(cfg, name, "", 500, whole=True) or ()
        if h["tipo"] in SETTLEMENTS and bare(h["nombre"]) == target
    ]
    near = min(towns, key=lambda h: haversine_km(lat, lon, h["lat"], h["lon"]), default=None)
    return near["municipio"] if near else ""


def _province(municipality: str) -> str:
    return PROVINCIA.get(municipio_oficial(municipality) or "", "")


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


def _in_municipality(items: list[dict], municipality: str) -> list[dict]:
    """Los de ese municipio; también de lo guardado, que pudo filtrarse con otra regla."""
    if not municipality:
        return items
    return [i for i in items if municipality_matches(i["municipio"], municipality)]


def nga_search(cfg: dict, name: str, municipality: str = "", limit: int = 30) -> list[dict]:
    """Topónimos del NGA cuyo nombre contiene la palabra más distintiva de ``name``.

    Si se da ``municipality``, filtra en el servidor por su palabra más larga y
    luego comprueba el municipio sin tildes. Devuelve ``[{nombre, tipo,
    municipio, lat, lon}]`` (WGS84). Un fallo devuelve ``[]`` sin cachear.
    """
    return _search(cfg, name, municipality, limit) or []


def _search(
    cfg: dict, name: str, municipality: str, limit: int, whole: bool = False
) -> list[dict] | None:
    """Lo de :func:`nga_search`, o None si no contesta.

    Con ``whole`` se piden solo los núcleos (los parajes llamados «San José» pasan de 500), y
    también es None si trae tantos como se pidieron: puede faltar alguno.
    """
    kw = key_word(name)
    if not kw:
        return None
    query = f"{kw}|{plain(municipality)}|{limit}"
    key = f"nga:{'nucleos' if whole else 'v3'}:{query}"
    cached = get_json(cfg, key, ttl_days=180)
    if cached is None:  # las vacías de la v2 pudieron ser un fallo
        cached = get_json(cfg, f"nga:v2:{query}", ttl_days=180) or None
    if cached is not None and not (whole and len(cached) >= limit):
        return _in_municipality(cached, municipality)
    conds = [_like("nombre", _pattern(_with_enye(kw, name)))]
    mwords = [w for w in plain(municipality).split() if len(w) >= 4]
    if mwords:
        conds.append(_like("municipio", _pattern(_with_enye(_longest(mwords), municipality))))
    if whole:
        kinds = "".join(_like("tipo", _pattern(t)) for t in sorted(SETTLEMENTS))
        conds.append(f"<ogc:Or>{kinds}</ogc:Or>")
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
        return None
    if not _COLLECTION.fullmatch(text):
        log.warning("Nomenclátor de Andalucía, respuesta inesperada: %s", text[:200])
        return None
    if whole and len(_FEATURE.findall(text)) >= limit:
        log.warning("Nomenclátor de Andalucía: más de %d topónimos para %r", limit - 1, name)
        return None
    items = _parse(text)
    # El nombre debe contener la palabra clave (el servidor la compara sin tildes).
    items = [i for i in items if kw in plain(i["nombre"]).split()]
    items = _in_municipality(items, municipality)
    put_json(cfg, key, items)
    return items
