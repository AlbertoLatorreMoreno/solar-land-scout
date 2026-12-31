"""Geolocalización de la parcela a partir del anuncio (Catastro OVC).

Los portales inmobiliarios no suelen publicar la coordenada exacta del
terreno: el anuncio se geocodifica al municipio/paraje (impreciso justo para los dos criterios que
más dependen del punto exacto — pendiente y distancia a red). Este módulo
intenta obtener la coordenada REAL de la parcela a partir del anuncio:

  1. Referencia catastral (14/20 car.) hallada en la descripción → Catastro CPMRC
  2. "Polígono X Parcela Y" + municipio                          → Catastro DNPPP → CPMRC

Las fotos no se miran aquí: la referencia que lleven impresa puede ser de otra finca, y eso
lo sopesa la ficha de pruebas (:mod:`solar_agent.evidence`, que las lee con :mod:`.ocr`).

Si no logra acercarse, devuelve las coordenadas aproximadas del anuncio con
``confidence="none"`` y un mensaje. Los servicios del Catastro son gratuitos y
no requieren clave.

Como módulo: ``geolocate_listing(...)``.
Como CLI:    ``python -m solar_agent.geo.geolocate --municipio Alora --desc-file ficha.txt``
"""

from __future__ import annotations

import logging
import re
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET

import requests

from . import cache as _cache
from . import haversine_km, http_get

log = logging.getLogger(__name__)

# Servicios OVC del Catastro (REST sobre HTTP, sin clave). Sobrescribibles en
# config.yaml › apis. Devuelven XML en el namespace http://www.catastro.meh.es/
_DEF_CPMRC = (
    "http://ovc.catastro.meh.es/ovcservweb/OVCSWLocalizacionRC/OVCCoordenadas.asmx/Consulta_CPMRC"
)
_DEF_DNPPP = (
    "http://ovc.catastro.meh.es/ovcservweb/OVCSWLocalizacionRC/OVCCallejero.asmx/Consulta_DNPPP"
)

# Referencia catastral RÚSTICA: 5 díg (prov+muni) + sector(A-Z) + 8 díg = 14;
# la variante de 20 añade cargo(4)+control(2). Patrón estricto → pocos falsos
# positivos en texto libre.
_RC_RE = re.compile(r"\b(\d{5}[A-Z]\d{8}(?:[0-9A-Z]{6})?)\b")
# La misma RC partida en sus dos mitades de 7 (pc1 pc2), como suele pegarse.
_RC_SPLIT_RE = re.compile(r"\b(\d{5}[A-Z]\d)\s+(\d{7})\b")
# "Polígono 22 Parcela 223" en cualquiera de los dos órdenes.
_POLPAR_RE = re.compile(
    r"pol[ií]g(?:ono)?\.?\s*(?:n[ºo.]?\s*)?(\d{1,3})\D{0,25}?parc(?:ela)?\.?\s*(?:n[ºo.]?\s*)?(\d{1,5})",
    re.I,
)
_PARPOL_RE = re.compile(
    r"parc(?:ela)?\.?\s*(?:n[ºo.]?\s*)?(\d{1,5})\D{0,25}?pol[ií]g(?:ono)?\.?\s*(?:n[ºo.]?\s*)?(\d{1,3})",
    re.I,
)
# Lo que cierra una referencia de 20, pegado o separado: cargo y letras de control.
# Separado, el cargo empieza por 0: así «2500 de secano» no se toma por ellos.
_RC_TAIL = re.compile(r"([0-9A-Z]{6})(?![0-9A-Z])|[\s.\-–/]*(0\d{3})[\s.\-–/]*([A-Z]{2})\b")
# Pares de coordenadas decimales (p.ej. un mapa con "36.8694, -4.7440").
_LATLON_RE = re.compile(r"(-?\d{1,2}[.,]\d{3,7})\s*[,; ]\s*(-?\d{1,2}[.,]\d{3,7})")


_DMS_RE = re.compile(
    r"(\d{1,2})\s*[º°]\s*(\d{1,2})\s*['’′´]\s*(?:(\d{1,2}(?:[.,]\d+)?)\s*(?:\"|''|’’|”|″|´´)?)?"
    r"\s*([NOW])\b"
)
# «36.8694 N, 4.7440 O» y «N 36.8694, W 4.7440».
_LETTER_AFTER = re.compile(r"(?<![\d.,-])(\d{1,2}[.,]\d{3,7})\s*[º°]?\s*([NOW])\b")
_LETTER_BEFORE = re.compile(
    r"\bN\s*:?\s*(\d{2}[.,]\d{3,7})\s*[º°]?[\s,;]*[OW]\s*:?\s*(\d[.,]\d{3,7})\b"
)
_UTM_RE = re.compile(
    r"(?<![\d.,])([1-8]\d{2}\.?\d{3})(?:[.,]\d{1,3})?\D{1,15}?(4\.?[01]\d{2}\.?\d{3})(?![\d.]\d)"
)


# ── Utilidades de texto ──────────────────────────────────────────


def _deaccent_upper(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.upper().strip()


def wrong_control(ref: str | None) -> bool:
    """¿Es una referencia de 20 caracteres cuyas letras de control no cuadran? Avisa."""
    from .ocr import control_letters  # (ocr importa este módulo)

    ref = re.sub(r"[\s.\-–/]+", "", ref or "").upper()
    if not re.fullmatch(r"[0-9A-Z]{20}", ref) or control_letters(ref) == ref[18:]:
        return False
    log.warning("La referencia %s no cuadra con sus letras de control: está mal copiada", ref)
    return True


def find_refs(up: str) -> list[tuple[str, int]]:
    """Referencias rústicas de un texto en mayúsculas: ``(14 caracteres, dónde acaban)``."""
    found = [(m.group(1)[:14], m.start() + 14) for m in _RC_RE.finditer(up)]
    # "29012A0 2200223" → "29012A02200223"
    return found + [(m.group(1) + m.group(2), m.end()) for m in _RC_SPLIT_RE.finditer(up)]


def sealed_refs(up: str, found: list[tuple[str, int]]) -> set[str]:
    """Las que el texto escribe con sus 20 caracteres y letras de control que cuadran."""
    return {
        rc
        for rc, end in found
        if (tail := _RC_TAIL.match(up, end))
        and not wrong_control(rc + "".join(filter(None, tail.groups())))
    }


def check_refs(up: str, found: list[tuple[str, int]]) -> tuple[list[str], list[str]]:
    """``(buenas, mal copiadas)``, sin repetir, de las halladas en un texto en mayúsculas.

    Las escritas con sus 20 caracteres se comprueban: si las letras de control no cuadran,
    la referencia está mal copiada, salvo que el texto la repita con las que sí cuadran.
    """
    checks: dict[str, set[bool]] = {}
    for rc, end in dict.fromkeys(found):  # dos patrones pueden dar la misma
        seen = checks.setdefault(rc, set())
        if tail := _RC_TAIL.match(up, end):
            seen.add(wrong_control(rc + "".join(filter(None, tail.groups()))))
    wrong = [rc for rc, seen in checks.items() if seen == {True}]
    return [rc for rc in checks if rc not in wrong], wrong


def _own_refs(text: str) -> tuple[list[str], list[str]]:
    """``(buenas, mal copiadas)`` del texto, sin las de un lindero."""
    from ..textparse import _without_borders  # (textparse importa este módulo)

    up = _without_borders(text or "").upper()
    return check_refs(up, find_refs(up))


def parse_cadastral_refs(text: str) -> list[str]:
    """Extrae referencias catastrales (normalizadas a 14 car.) del texto.

    Sin las mal copiadas ni las de un lindero.
    """
    return _own_refs(text)[0]


def parse_poligono_parcela(text: str) -> list[tuple[str, str]]:
    """Extrae pares (polígono, parcela) del texto, en ambos órdenes."""
    if not text:
        return []
    pairs: list[tuple[str, str]] = []
    for m in _POLPAR_RE.finditer(text):
        pairs.append((m.group(1), m.group(2)))
    for m in _PARPOL_RE.finditer(text):
        pairs.append((m.group(2), m.group(1)))  # (pol, par)
    # dedupe conservando orden
    seen, uniq = set(), []
    for p in pairs:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def _signed(text: str) -> str:
    """Las coordenadas en grados, minutos y segundos o con N/O/W, como decimales con signo."""

    def dms(m) -> str:
        deg = int(m[1]) + int(m[2]) / 60 + float((m[3] or "0").replace(",", ".")) / 3600
        return f" {'-' if m[4] in 'OW' else ''}{deg:.6f} "

    out = _DMS_RE.sub(dms, text)
    out = _LETTER_BEFORE.sub(r" \1 , -\2 ", out)
    out = _LETTER_AFTER.sub(lambda m: f" {'-' if m[2] in 'OW' else ''}{m[1]} ", out)
    return re.sub(r"(?<=\d)\s*[º°]", "", out)


def _utm_hints(text: str) -> list[tuple[float, float]]:
    """Pares X/Y en UTM, si el texto dice que lo son."""
    if not re.search(r"\b(?:UTM|ETRS\s*-?89|HUSO)\b", text, re.I):
        return []
    from .catastro_atom import from_utm  # (importa este módulo)

    zone = re.search(r"\b(?:huso|zona|H)\s*:?\s*(29|30)\b|\b(29|30)\s*[NS]\b", text, re.I)
    said = int(zone[1] or zone[2]) if zone else None
    pairs = [[float(n.replace(".", "")) for n in pair] for pair in _UTM_RE.findall(text)]
    # En el 30, una X de más de 630 km cae en el mar: es de Huelva, en el 29.
    return [from_utm(x, y, said or (29 if x > 630_000 else 30)) for x, y in pairs]


def parse_latlon_hints(text: str) -> list[tuple[float, float]]:
    """Puntos del sur de España escritos en el texto: decimales, grados o UTM."""
    text = text or ""
    found = []
    for a, b in _LATLON_RE.findall(_signed(text)):
        x, y = float(a.replace(",", ".")), float(b.replace(",", "."))
        # Decide cuál es lat (≈36-38) y cuál lon (≈-7..-1) para Andalucía.
        found.append((x, y) if x > y else (y, x))
    found += _utm_hints(text)
    good = (p for p in found if 35.0 <= p[0] <= 39.0 and -8.0 <= p[1] <= 0.0)
    return list(dict.fromkeys(good))


# «Transformador en 37.1, -5.2», «a 3 km de la subestación (37.1, -5.2)»: no es la finca.
_OF_ELSE = re.compile(
    r"\b(?:sub-?estaci[oó]n|transformador|aeropuerto|gasolinera|estaci[oó]n|punto de conexi[oó]n"
    r"|oficinas?|inmobiliaria|\d\s*(?:km|kil[oó]metros|min(?:utos)?))\b[^.;\n\d]*$",
    re.I,
)
_NUMBER_START = re.compile(r"(?<![\d.,])-?\d{1,2}(?:[.,]\d{3,}|\s*[º°])")


def _own_points(text: str) -> str:
    """El texto hasta la primera coordenada que es de otra cosa, sin las de esa frase."""
    out, start = "", 0
    for m in _NUMBER_START.finditer(text):
        if m.start() < start:
            continue
        if _OF_ELSE.search(text[start : m.start()]):
            end = re.search(r"[.;\n](?!\d)", text[m.start() :])
            out += text[start : m.start()] + ". "
            start = m.start() + end.end() if end else len(text)
    return out + text[start:]


def written_point(text: str) -> tuple[float, float] | None:
    """El punto que da el texto, o el centro si da las esquinas de la finca.

    Con puntos a más de 1 km entre sí no se sabe cuál es el suyo: None.
    """
    points = parse_latlon_hints(_own_points(text or ""))
    if not points or any(haversine_km(*points[0], *p) > 1 for p in points):
        return None
    return tuple(sum(c) / len(points) for c in zip(*points, strict=True))


# ── Cliente Catastro ─────────────────────────────────────────────


_failures = threading.local()


def service_failures() -> int:
    """Consultas al Catastro sin contestar (caída, red o límite) en este hilo.

    Las funciones de este módulo devuelven None tanto si algo no existe como si el
    servicio no contesta. Quien tenga que distinguirlo compara esta cuenta antes y
    después: «no contesta» nunca debe acabar contado como «no existe».
    """
    return getattr(_failures, "n", 0)


def note_failures(n: int = 1) -> None:
    """Suma fallos a la cuenta de este hilo (también los que vieron sus hilos de trabajo)."""
    _failures.n = service_failures() + n


def _localname(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _first_text(root: ET.Element, name: str) -> str | None:
    for el in root.iter():
        if _localname(el.tag) == name and el.text and el.text.strip():
            return el.text.strip()
    return None


def _catastro_errors(root: ET.Element) -> list[tuple[str, str]]:
    """Errores ``(código, descripción)`` de una respuesta del Catastro; [] si es buena."""
    # cuerr = nº de errores; lerr/err/des = descripción. 'des' también aparece en
    # respuestas válidas (uso del suelo), así que solo se mira la de dentro de <lerr>.
    lists = [el for el in root.iter() if _localname(el.tag) == "lerr" and len(el)]
    errors = [
        (_first_text(err, "cod") or "", _first_text(err, "des") or "error desconocido")
        for el in lists
        for err in el
    ]
    count = _first_text(root, "cuerr") or ""
    if not errors and count.isdigit() and int(count) > 0:
        return [("", "error desconocido")]
    return errors


# Lo único que significa «no existe»: que el error lo diga con todas las letras de lo que
# se ha pedido. De un servicio, una provincia o un municipio (que puede estar mal escrito)
# no dice nada de la parcela.
_THING = r"(INMUEBLE|PARCELA|REFERENCIA( CATASTRAL)?|POLIGONO)"
_NOT_FOUND = re.compile(
    rf"\bNO (EXISTE|HAY) NINGUNA? {_THING}\b|\bNO EXISTE ((EL|LA) )?{_THING}\b"
    rf"|\b{_THING}( (INDICAD|SOLICITAD|CONSULTAD|INTRODUCID)[AO])? NO EXISTE\b"
)
# Al preguntar por un punto: ahí no hay parcela (mar, calles, cauces).
_NO_PARCEL_AT_POINT = "16"
# Así se guarda un «no existe». Lo vacío que haya en la caché lo dejó una versión que
# guardaba de esa forma cualquier fallo: no vale y se vuelve a preguntar.
_ABSENT = {"no_existe": True}


class CatastroError(RuntimeError):
    """El Catastro ha contestado, pero con un error o sin lo que se le pedía."""


def _not_found(root: ET.Element, by_point: bool = False) -> bool:
    """True si el Catastro dice que lo pedido no existe. Con cualquier otro error, lanza."""
    errors = _catastro_errors(root)
    for code, des in errors:
        if by_point and code == _NO_PARCEL_AT_POINT:
            continue
        if not _NOT_FOUND.search(_deaccent_upper(des)):
            raise CatastroError(f"{code} {des}".strip())
    return bool(errors)


def cadastral_ref_to_coords(rc14: str, cfg: dict) -> dict | None:
    """RC (≥14 car.) → {lat, lon, ref, address} vía CPMRC. None si inválida."""
    rc = re.sub(r"\s+", "", rc14 or "").upper()[:14]
    if len(rc) < 14:
        return None
    ckey = f"catastro:cpmrc:{rc}"
    cached = _cache.get_json(cfg, ckey, ttl_days=365)
    if cached:
        return None if cached == _ABSENT else cached
    url = cfg["apis"].get("catastro_cpmrc", _DEF_CPMRC)
    try:
        r = _ovc_get(url, {"Provincia": "", "Municipio": "", "SRS": "EPSG:4326", "RC": rc}, cfg)
        root = ET.fromstring(r.content)
        if _not_found(root):
            _cache.put_json(cfg, ckey, _ABSENT)
            return None
        xc, yc = _first_text(root, "xcen"), _first_text(root, "ycen")
        if not xc or not yc:
            raise CatastroError("respuesta sin coordenadas")
        res = {
            "lat": float(yc),
            "lon": float(xc),
            "ref": rc,
            "address": _first_text(root, "ldt") or "",
        }
        _cache.put_json(cfg, ckey, res)
        return res
    except Exception as e:  # noqa: BLE001
        log.debug("Catastro CPMRC falló (%s): %s", rc, e)
        note_failures()
        return None


def poligono_parcela_to_ref(
    provincia: str, municipio: str, poligono: str, parcela: str, cfg: dict
) -> str | None:
    """(provincia, municipio, polígono, parcela) → referencia catastral (14)."""
    prov = _deaccent_upper(provincia)
    muni = _deaccent_upper(municipio)
    ckey = f"catastro:dnppp:{prov}:{muni}:{poligono}:{parcela}"
    cached = _cache.get_json(cfg, ckey, ttl_days=365)
    if cached:
        return None if cached == _ABSENT else cached
    url = cfg["apis"].get("catastro_dnppp", _DEF_DNPPP)
    try:
        r = _ovc_get(
            url,
            {"Provincia": prov, "Municipio": muni, "Poligono": poligono, "Parcela": parcela},
            cfg,
        )
        root = ET.fromstring(r.content)
        if _not_found(root):
            _cache.put_json(cfg, ckey, _ABSENT)
            return None
        pc1, pc2 = _first_text(root, "pc1"), _first_text(root, "pc2")
        if not (pc1 and pc2):
            raise CatastroError("respuesta sin referencia")
        _cache.put_json(cfg, ckey, pc1 + pc2)
        return pc1 + pc2
    except Exception as e:  # noqa: BLE001
        note_failures()
        log.debug(
            "Catastro DNPPP falló (%s/%s pol %s par %s): %s", prov, muni, poligono, parcela, e
        )
        return None


_DEF_DNPRC = (
    "http://ovc.catastro.meh.es/ovcservweb/OVCSWLocalizacionRC/OVCCallejero.asmx/Consulta_DNPRC"
)
_DEF_RCCOOR_DIST = (
    "http://ovc.catastro.meh.es/ovcservweb/OVCSWLocalizacionRC/"
    "OVCCoordenadas.asmx/Consulta_RCCOOR_Distancia"
)


def normalize_ref(value: str | None) -> str:
    """Referencia catastral de parcela (14 car., mayúsculas, sin separadores)."""
    return re.sub(r"[\s.\-/]+", "", value or "").upper()[:14]


# Formato de referencia de parcela rústica: municipio (5) + sector (letra) +
# polígono (3) + parcela (5). Las urbanas empiezan por 7 dígitos.
_RUSTIC_REF = re.compile(r"^\d{5}[A-Z]\d{8}$")


class CatastroLimitError(RuntimeError):
    """El Catastro ha cortado por su límite de peticiones por hora."""


# Hasta cuándo no se le vuelve a preguntar tras un aviso de límite.
_LIMIT_PAUSE_S = 900
_limit_until = [0.0]


# Peticiones hechas a los servicios con límite por hora (lo guardado no cuenta).
_asked = [0]
_asked_lock = threading.Lock()


def catastro_requests() -> int:
    return _asked[0]


def catastro_limited() -> bool:
    return time.time() < _limit_until[0]


def _ovc_get(url: str, params: dict, cfg: dict):
    """GET a un servicio OVC del Catastro. Todos comparten el límite por hora: si uno
    corta, los demás tampoco preguntan (contestan tarde y con un error)."""
    if catastro_limited():
        raise CatastroLimitError("en pausa por el límite de peticiones por hora")
    with _asked_lock:
        _asked[0] += 1
    try:
        return http_get(url, params, cfg)
    except requests.HTTPError as e:
        # 403 «Ha superado el limite de peticiones por hora»: insistir solo lo alarga.
        if e.response is not None and "peticiones por hora" in e.response.text:
            if not catastro_limited():
                log.warning(
                    "El Catastro ha cortado por su límite de peticiones por hora: no se le "
                    "pregunta más en %d min y las fichas que faltan quedan sin comprobar.",
                    _LIMIT_PAUSE_S // 60,
                )
            _limit_until[0] = time.time() + _LIMIT_PAUSE_S
            raise CatastroLimitError(str(e)) from e
        raise


def _dnprc(rc: str, cfg: dict):
    url = cfg["apis"].get("catastro_dnprc", _DEF_DNPRC)
    r = _ovc_get(url, {"Provincia": "", "Municipio": "", "RC": rc}, cfg)
    return ET.fromstring(r.content)


def _names_and_buildings(root) -> tuple[list[str], list[str]]:
    """Nombres de lugar (paraje y vías) y construcciones de una ficha del Catastro.

    La vía de un diseminado suele ser el nombre rural de la zona («QUILIN» en
    una finca cuyo paraje es LAS PUENTEZUELAS). Cada inmueble distinto del suelo
    (cargo ≠ 0000) es una construcción, aunque la lista no diga de qué uso.
    """
    names: list[str] = []
    buildings: list[str] = []
    for el in root.iter():
        tag, txt = _localname(el.tag), (el.text or "").strip()
        if tag in ("npa", "nv") and txt and txt not in names:
            names.append(txt)
        elif tag == "lcd" and txt and txt not in buildings:
            buildings.append(txt)
        elif tag == "rcdnp" and _first_text(el, "car") not in (None, "0000"):
            if "INMUEBLE" not in buildings:
                buildings.append("INMUEBLE")
    return names, buildings


def cadastral_ref_details(rc14: str, cfg: dict) -> dict | None:
    """Ficha de una parcela en el Catastro (``Consulta_DNPRC``).

    Devuelve ``{ref, cls, municipality, province, use, surface_m2, poligono,
    parcela, paraje, crops}`` o None si la referencia no existe. ``cls`` es la
    clase catastral: ``"RU"`` (rústica) o ``"UR"`` (urbana). En rústica, la
    superficie es la suma de las subparcelas (``ssp``).

    Si la parcela tiene varios inmuebles (p. ej. la finca y una construcción),
    el Catastro devuelve una lista sin clase ni superficie: se consulta el
    inmueble del suelo (cargo ``0000``) con su referencia de 20 caracteres.
    """
    rc = normalize_ref(rc14)
    if len(rc) < 14:
        return None
    ckey = f"catastro:dnprc:v3:{rc}"
    cached = _cache.get_json(cfg, ckey, ttl_days=365)
    if cached:
        return None if cached == _ABSENT else cached
    try:
        root = _dnprc(rc, cfg)
        if _not_found(root):
            _cache.put_json(cfg, ckey, _ABSENT)
            return None
        if not _first_text(root, "pc1"):
            raise CatastroError("respuesta sin referencia")
        names, buildings = _names_and_buildings(root)
        if not _first_text(root, "cn"):
            items = [el for el in root.iter() if _localname(el.tag) == "rcdnp"]
            land = next(
                (i for i in items if _first_text(i, "car") == "0000"), items[0] if items else None
            )
            if land is not None:
                parts = [_first_text(land, t) or "" for t in ("pc1", "pc2", "car", "cc1", "cc2")]
                if len("".join(parts)) == 20:
                    sub = _dnprc("".join(parts), cfg)
                    # Sin ella la ficha saldría sin clase ni superficie: no se guarda.
                    if _catastro_errors(sub) or not _first_text(sub, "pc1"):
                        raise CatastroError("no da la ficha del suelo")
                    root = sub
                    more = _names_and_buildings(sub)
                    names += [n for n in more[0] if n not in names]
                    buildings += [b for b in more[1] if b not in buildings]
    except Exception as e:  # noqa: BLE001
        log.debug("Catastro DNPRC falló (%s): %s", rc, e)
        note_failures()
        return None  # un fallo no se cachea
    ssp = [int(el.text) for el in root.iter() if _localname(el.tag) == "ssp" and el.text]
    crops = []
    for el in root.iter():
        if _localname(el.tag) == "dcc" and el.text and el.text.strip() not in crops:
            crops.append(el.text.strip())
    cls = _first_text(root, "cn") or ("RU" if _RUSTIC_REF.match(rc) else "UR")
    # En rústica, ``sfc`` es lo construido: sin subparcelas no se sabe la del terreno.
    sfc = None if cls == "RU" else _first_text(root, "sfc")
    res = {
        "ref": rc,
        "cls": cls,
        "municipality": _first_text(root, "nm") or "",
        "province": _first_text(root, "np") or "",
        "use": _first_text(root, "luso") or "",
        # Rústica: suelo = suma de subparcelas. Urbana: superficie construida.
        "surface_m2": float(sum(ssp)) if ssp else (float(sfc) if sfc else None),
        "poligono": _first_text(root, "cpo") or "",
        "parcela": _first_text(root, "cpa") or "",
        "paraje": _first_text(root, "npa") or "",
        "crops": crops[:4],
        "address": _first_text(root, "ldt") or "",
        # Todos los nombres de lugar de la ficha (paraje y vías) y lo construido.
        "names": names,
        "buildings": buildings,
    }
    _cache.put_json(cfg, ckey, res)
    return res


def parcels_near(lat: float, lon: float, cfg: dict) -> list[dict]:
    """Parcelas catastrales junto a un punto (``Consulta_RCCOOR_Distancia``).

    Devuelve ``[{ref, distance_m, address}]`` ordenadas por distancia (el
    servicio solo busca en un radio corto, del orden de decenas de metros).
    """
    ckey = f"catastro:rccoor_dist:{lat:.5f}:{lon:.5f}"
    cached = _cache.get_json(cfg, ckey, ttl_days=365)
    if cached:
        return [] if cached == _ABSENT else cached
    url = cfg["apis"].get("catastro_rccoor_dist", _DEF_RCCOOR_DIST)
    params = {"SRS": "EPSG:4326", "Coordenada_X": f"{lon:.6f}", "Coordenada_Y": f"{lat:.6f}"}
    try:
        r = _ovc_get(url, params, cfg)
        root = ET.fromstring(r.content)
        if _not_found(root, by_point=True):
            _cache.put_json(cfg, ckey, _ABSENT)
            return []
        if not _first_text(root, "pc1"):
            raise CatastroError("respuesta sin parcelas")
    except Exception as e:  # noqa: BLE001
        log.debug("Catastro RCCOOR_Distancia falló (%s, %s): %s", lat, lon, e)
        note_failures()
        return []
    out = []
    for pcd in (el for el in root.iter() if _localname(el.tag) == "pcd"):
        pc1, pc2 = _first_text(pcd, "pc1"), _first_text(pcd, "pc2")
        if not (pc1 and pc2):
            continue
        dis = _first_text(pcd, "dis")
        out.append(
            {
                "ref": (pc1 + pc2)[:14],
                "distance_m": float(dis) if dis else None,
                "address": _first_text(pcd, "ldt") or "",
            }
        )
    out.sort(key=lambda d: d["distance_m"] if d["distance_m"] is not None else 1e9)
    if out:
        _cache.put_json(cfg, ckey, out)
    return out


# Servicio WFS INSPIRE del Catastro (parcelas con geometría y superficie).
_DEF_WFS_CP = "http://ovc.catastro.meh.es/INSPIRE/wfsCP.aspx"
_WFS_FEATURE = re.compile(r"<cp:CadastralParcel\b.*?</cp:CadastralParcel>", re.S)
_WFS_REF = re.compile(r"<cp:nationalCadastralReference>\s*([0-9A-Z]{14})\s*<")
_WFS_AREA = re.compile(r"<cp:areaValue[^>]*>\s*([\d.]+)\s*<")
_WFS_POS = re.compile(r"<cp:referencePoint>.*?<gml:pos>\s*(-?[\d.]+)\s+(-?[\d.]+)\s*<", re.S)
# Una caja de 1 km de lado trae ~300 parcelas en ~9 s; una de 3 km, ~1.500 en
# ~36 s; más grande, el servicio deja de responder a tiempo.
WFS_MAX_RADIUS_M = 1000


def parse_wfs_parcels(xml_text: str) -> list[dict]:
    """Parcelas de una respuesta GML del WFS INSPIRE: ``[{ref, area_m2, lat, lon}]``."""
    out = []
    for feat in _WFS_FEATURE.findall(xml_text or ""):
        ref, area, pos = _WFS_REF.search(feat), _WFS_AREA.search(feat), _WFS_POS.search(feat)
        if not (ref and area and pos):
            continue
        out.append(
            {
                "ref": ref.group(1),
                "area_m2": float(area.group(1)),
                "lat": float(pos.group(1)),
                "lon": float(pos.group(2)),
            }
        )
    return out


def parcels_in_box(lat: float, lon: float, radius_m: float, cfg: dict) -> list[dict] | None:
    """Parcelas del Catastro en un cuadrado de lado 2·radio centrado en el punto.

    Usa el WFS INSPIRE (``GetFeature`` con BBOX), que da la superficie oficial de
    cada parcela. Devuelve ``[{ref, area_m2, lat, lon, distance_m}]`` por
    distancia al centro, o None si el servicio falla (no se cachea).
    """
    import math

    radius_m = max(50.0, min(float(radius_m), WFS_MAX_RADIUS_M))
    ckey = f"catastro:wfscp:{lat:.4f}:{lon:.4f}:{int(radius_m)}"
    cached = _cache.get_json(cfg, ckey, ttl_days=365)
    if cached:
        return cached
    dlat = radius_m / 111_320.0
    dlon = radius_m / (111_320.0 * max(0.1, math.cos(math.radians(lat))))
    bbox = f"{lat - dlat:.6f},{lon - dlon:.6f},{lat + dlat:.6f},{lon + dlon:.6f},EPSG::4326"
    params = {
        "service": "wfs",
        "version": "2.0.0",
        "request": "GetFeature",
        "typeNames": "CP:CadastralParcel",
        "srsName": "EPSG::4326",
        "bbox": bbox,
    }
    try:
        r = http_get(cfg["apis"].get("catastro_wfs_cp", _DEF_WFS_CP), params, cfg)
        text = r.content.decode("iso-8859-1", errors="replace")
    except Exception as e:  # noqa: BLE001
        log.debug("Catastro WFS INSPIRE falló (%s, %s): %s", lat, lon, e)
        note_failures()
        return None
    if "ExceptionReport" in text[:2000] or "FeatureCollection" not in text[:2000]:
        log.debug("Catastro WFS INSPIRE no devolvió parcelas: %s", text[:300])
        note_failures()
        return None
    items = parse_wfs_parcels(text)
    for it in items:
        it["distance_m"] = round(haversine_km(lat, lon, it["lat"], it["lon"]) * 1000)
    items.sort(key=lambda d: d["distance_m"])
    if items:
        _cache.put_json(cfg, ckey, items)
    return items


# ── API principal ────────────────────────────────────────────────


def geolocate_listing(
    parcel,
    cfg: dict,
    *,
    description: str = "",
    ref_catastral: str = "",
    coords_hint: tuple[float, float] | None = None,
) -> dict:
    """Estima la coordenada real de la parcela a partir del anuncio.

    Devuelve dict con: ok, lat, lon, source, confidence
    ('exact'|'hint'|'none'), ref_catastral, address, moved_km, message.
    Si no logra localizarla, ``ok=False`` y se conservan las coords del anuncio.
    """
    gcfg = cfg.get("geolocate", {})
    provincia = gcfg.get("province", "MALAGA")
    municipio = getattr(parcel, "municipality", "") or ""
    base_lat = getattr(parcel, "lat", None)
    base_lon = getattr(parcel, "lon", None)
    failures = service_failures()

    def _ok(lat, lon, source, ref="", address="", confidence="exact"):
        moved = haversine_km(base_lat, base_lon, lat, lon) if base_lat is not None else None
        return {
            "ok": True,
            "lat": lat,
            "lon": lon,
            "source": source,
            "confidence": confidence,
            "ref_catastral": ref,
            "address": address,
            "moved_km": round(moved, 2) if moved is not None else None,
            "message": f"Localizada vía {source}" + (f" (RC {ref})" if ref else ""),
        }

    def _try_text(t: str, refs: list[str], src_rc: str, src_pp: str):
        """Intenta sus RC y luego polígono/parcela sobre un texto. None si nada."""
        for rc in refs:
            res = cadastral_ref_to_coords(rc, cfg)
            if res:
                return _ok(res["lat"], res["lon"], src_rc, ref=res["ref"], address=res["address"])
        from ..textparse import polygon_parcel_from_text  # (textparse importa este módulo)

        for pol, par in [(a, b) for a, b, explicit in polygon_parcel_from_text(t) if explicit]:
            rc = poligono_parcela_to_ref(provincia, municipio, pol, par, cfg)
            if rc:
                res = cadastral_ref_to_coords(rc, cfg)
                if res:
                    return _ok(
                        res["lat"], res["lon"], src_pp, ref=res["ref"], address=res["address"]
                    )
        return None

    # Cascada determinista y gratuita: campo RC → texto. Cada paso corta en cuanto
    # acierta. Lo que no resuelve la cascada lo busca el agente verificador
    # (solar_agent.agents.verifier), solo para los candidatos.

    # 0) Referencia catastral explícita del CSV — gratis, 0 tokens.
    wrong = wrong_control(ref_catastral)
    if ref_catastral and not wrong:
        res = cadastral_ref_to_coords(ref_catastral, cfg)
        if res:
            return _ok(
                res["lat"],
                res["lon"],
                "Catastro (referencia catastral)",
                ref=res["ref"],
                address=res["address"],
            )

    # 1) Texto de la descripción — gratis, 0 tokens.
    refs, miscopied = _own_refs(description)
    hit = _try_text(
        description, refs, "Catastro (referencia catastral)", "Catastro (polígono/parcela)"
    )
    if hit:
        return hit

    # 2) Pista de coordenadas (parámetro o texto).
    hints = [coords_hint] if coords_hint else []
    hints += parse_latlon_hints(description)
    for lat, lon in hints:
        # Sanity: cerca del punto aproximado del anuncio (evita basura).
        if base_lat is None or haversine_km(base_lat, base_lon, lat, lon) <= 60:
            return _ok(lat, lon, "pista de coordenadas del anuncio", confidence="hint")

    # 3) Sin suerte: conservar las coordenadas aproximadas del anuncio
    #    (sea cual sea la fuente: portal, subasta del BOE, CSV manual…).
    from ..models import from_source_label, source_label

    src_name = source_label(getattr(parcel, "source", ""))
    src_from = from_source_label(getattr(parcel, "source", ""))
    if service_failures() > failures:
        why = "el Catastro no contesta ahora, así que no se sabe cuál es"
    else:
        why = "sin referencia catastral ni polígono/parcela utilizables"
    if wrong or miscopied:
        why += "; las letras de control de la referencia dada no cuadran"
    return {
        "ok": False,
        "lat": base_lat,
        "lon": base_lon,
        "source": f"{src_name} (aproximada)",
        "confidence": "none",
        "ref_catastral": "",
        "address": "",
        "moved_km": 0.0,
        "message": (
            f"No se pudo localizar la parcela exacta ({why}); se "
            f"mantienen las coordenadas aproximadas {src_from}."
        ),
    }


# ── CLI ──────────────────────────────────────────────────────────


def _main(argv=None) -> int:
    import argparse
    import sys

    from ..config import load_config

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    ap = argparse.ArgumentParser(
        description="Estima las coordenadas reales de un terreno de un anuncio "
        "(Catastro). Si no puede, devuelve las aproximadas del anuncio."
    )
    ap.add_argument("--municipio", default="", help="Municipio (para polígono/parcela)")
    ap.add_argument("--lat", type=float, help="Latitud aproximada del anuncio")
    ap.add_argument("--lon", type=float, help="Longitud aproximada del anuncio")
    ap.add_argument("--ref", default="", help="Referencia catastral (si la conoces)")
    ap.add_argument("--desc", default="", help="Texto de la descripción del anuncio")
    ap.add_argument("--desc-file", help="Fichero con la descripción del anuncio")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(message)s"
    )

    cfg = load_config()
    desc = args.desc
    if args.desc_file:
        from pathlib import Path

        desc += "\n" + Path(args.desc_file).read_text(encoding="utf-8", errors="ignore")

    from ..models import Parcel

    p = Parcel(id="cli", title="anuncio", lat=args.lat, lon=args.lon, municipality=args.municipio)
    res = geolocate_listing(p, cfg, description=desc, ref_catastral=args.ref)
    print("\n— Geolocalización —")
    print(f"  ok           : {res['ok']}")
    print(f"  confidence   : {res['confidence']}")
    print(f"  coordenadas  : {res['lat']}, {res['lon']}")
    print(f"  fuente       : {res['source']}")
    if res.get("ref_catastral"):
        print(f"  ref catastral: {res['ref_catastral']}")
    if res.get("address"):
        print(f"  dirección    : {res['address']}")
    if res.get("moved_km") is not None:
        print(f"  desplazada   : {res['moved_km']} km respecto a la posición del anuncio")
    print(f"  mensaje      : {res['message']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
