"""Fuente pública: Subastas del BOE (subastas.boe.es).

El Portal de Subastas de la Agencia Estatal BOE publica las subastas
judiciales y administrativas en curso. Es una fuente **pública y oficial** de
terrenos (a menudo baratos) que trae algo que los portales casi nunca dan: la
**referencia catastral**, con la que el agente localiza la parcela real.

Flujo: búsqueda de inmuebles en subasta de una provincia → detalle de cada
finca rústica o que parezca suelo (pestañas «información general» y «bienes») →
geocodificación por localidad/paraje → :class:`~solar_agent.models.Parcel`.

Uso responsable: volumen bajo (por defecto 12 fichas), pausas entre
peticiones, caché de 1 día y un User-Agent identificable.
"""

from __future__ import annotations

import html as htmllib
import logging
import re
import time

from ..geo import get_session
from ..geo.cache import get_json, put_json
from ..geo.geocode import geocode
from ..geo.geolocate import normalize_ref, wrong_control
from ..listing_signals import POINT_EXACT
from ..models import PARTIAL_SALE, PRECISION_APPROX, PRECISION_EXACT, Parcel
from ..pii import redact
from ..textparse import (
    _WORDS_RE,
    _deaccent,
    polygon_parcel_from_text,
    refs_from_text,
    surface_m2_from_text,
    toponyms_from_text,
    words_to_number,
)
from ..verification import validate_location

log = logging.getLogger(__name__)

DEFAULT_BASE = "https://subastas.boe.es/"

# Códigos INE de provincia (los usa el buscador del BOE) — Andalucía.
PROVINCES = {
    "almeria": ("04", "Almería"),
    "cadiz": ("11", "Cádiz"),
    "cordoba": ("14", "Córdoba"),
    "granada": ("18", "Granada"),
    "huelva": ("21", "Huelva"),
    "jaen": ("23", "Jaén"),
    "malaga": ("29", "Málaga"),
    "sevilla": ("41", "Sevilla"),
}

# Subtipo «Finca rústica» del buscador del BOE.
RUSTIC_SUBTYPE = "507"

# Palabras que indican que el bien subastado es suelo. Ojo: «finca» sola NO
# vale («FINCA REGISTRAL nº…» se usa también para pisos y locales).
_LAND_RE = re.compile(
    r"\b(r[úu]stic[ao]s?|terrenos?|parcelas?|olivar|secano|regad[íi]o|"
    r"labor|erial|almendr\w*|cortijo)\b",
    re.I,
)
# Bienes edificados o urbanos: se descartan salvo que se diga «rústica».
_BUILT_RE = re.compile(
    r"\b(vivienda|apartamento|piso|local|garaje|aparcamiento|trastero|nave|"
    r"edificaci[óo]n|urbana|escalera|portal|torre\s+\d+)\b"
    r"|\b\d{1,2}\s*[ºª]\s*-?\s*[A-Z]\b",  # «1º B»: un piso, aunque esté en la «parcela IX-4»
    re.I,
)
_RUSTIC_RE = re.compile(r"\br[úu]stic", re.I)
# «Lotes 9» en la información general («Sin lotes» si no los tiene).
_LOTS_RE = re.compile(r"\bLotes\s+(\d{1,3})\b(?=\s+[A-ZÁÉÍÓÚ])")
MAX_LOTS = 30  # una ficha por lote, con su pausa

# Se vende una parte de la finca o un derecho sobre ella (texto sin tildes y en minúsculas).
_OWN = r"(?:pleno\s+dominio|dominio(?!\s+public)|nuda\s+propiedad|usufructo|propiedad)"
_ORDINAL = r"(?:tercio|(?:tercer|cuart|quint|sext|septim|octav|noven|decim)as?\s+partes?)"
_PERCENT = (  # «50 %», «cincuenta (50) por ciento»
    rf"(?<![\d,])(?<!\d\.)(\d{{1,3}}(?:[.,]\d+)?|\b(?:{_WORDS_RE}))\s*(?:\([^)]{{0,40}}\)\s*)?"
    r"(?:enteros\s+)?(?:%|por\s+(?:cien(?:to)?|100)\b)"
)
_FRACTION = r"(?<![\d/.,])(\d{1,3}\s*/\s*\d{1,4})(?![\d/])"
# «50 % (…) del pleno dominio», «1/3 partes indivisas».
_THEN_OWN = (
    r"[\s)]*(?:\([^)]{0,40}\)\s*)?(?:partes?\s+)?"
    r"(?:(?:con\s+caracter\s+)?(?:privativ[oa]|ganancial(?:es)?)\s+)?"
    rf"(?:(?:de|del|en)\s+)?(?:(?:la|el)\s+)?(?:{_OWN}|(?:pro[\s-]*)?indivis)"
)
# «50 % de finca…». Con artículo («el 30 % de la finca») puede ser lo que ocupa el olivar.
_THEN_FINCA = r"[\s)]*(?:de:?\s*)?(?:finca|parcela)\b"
# Una cuota que abre la descripción es lo que se vende.
_AT_START = r"^[\s.:-]*(?:descripcion[\s.:-]*)?(?:el\s+)?"
# «pleno dominio: 50 %», «una participación del 25 %» (la «cuota de participación» es otra cosa).
_OWN_THEN = (
    rf"\b(?:{_OWN}|titularidad|(?<!cuota de )participacion)\s*[:(-]?\s*"
    r"(?:(?:de|del|al|en)\s+)?(?:(?:el|un)\s+)?"
)
# «por mitad y proindiviso» dice cómo la tienen los dueños, no que se venda la mitad.
_INDIVISA = (
    rf"(?<!\bpor )\b(?:mitad|{_ORDINAL}|partes?|cuotas?|participacion(?:es)?|porcion)\s+"
    r"(?:(?:parte|intelectual|y|en)\s+){0,2}(?:pro[\s-]*)?indivis[ao]s?\b|\bindivisa\s+mitad\b"
)
_HALF_OF = (
    rf"(?<!\bpor )\b(?:mitad|{_ORDINAL})\s+(?:(?:de|del)\s+)?(?:(?:la|su)\s+)?{_OWN}"
    rf"|\b{_OWN}\s+de\s+(?:una|la)\s+(?:mitad|{_ORDINAL})"
)
# «La mitad de la finca», si es lo que se vende y no lo que ocupa el olivar.
_HALF_FINCA = (
    rf"(?:{_AT_START}(?:la|una)?\s*|\b(?:subasta|venden?|venta|enajenan?|embargad[oa]|adjudica)\s+"
    rf"(?:de\s+)?(?:la|una)\s+)(?:mitad|{_ORDINAL})\s+del?\s+(?:(?:la|esta|una)\s+)?"
    r"(?:finca|parcela|suerte|terreno|olivar)\b(?!\s+(?:es|esta|son|se|tiene)\b)"
)
# La parte es de un anejo (el pozo, el camino), no de la finca.
_ANNEX_RE = re.compile(
    r"[\s,)]*(?:\(?(?:de\s+)?(?:un[ao]?\s+)?(?:[\d.,]+\s*(?:%|por\s+ciento)|\d+\s*/\s*\d+)\)?\s*)?"
    r"(?:partes?\s+)?(?:del|de|en|sobre)\s+(?:(?:el|la|los|las|un|una)\s+)?"
    r"(?:pozo|sondeo|alberca|balsa|camino|carril|era\b|aguas?\b|manantial|fuente|caudal|"
    r"elementos?\s+comunes|zonas?\s+comunes|transformador)"
)
# «usufructo», salvo extinguido o ya unido a la nuda propiedad.
_RIGHT_RE = re.compile(r"\b(?:nuda\s+propiedad|usufructo)\b")
_NO_RIGHT_RE = re.compile(
    r"(?:(?:extinci|extinguid|consolida|cancela)\w*\s+(?:(?:de|del)\s+)?(?:el\s+)?"
    r"|libre\s+de\s+|usufructo\s+(?:con|y)\s+la\s+)$"
)


# ── Parseo (funciones puras, testeables sin red) ────────────────────


def parse_eur(s: str) -> int | None:
    """Importe en formato español con céntimos: ``'192.675,00'`` → 192675."""
    s = s.strip().replace(".", "").split(",")[0]
    return int(s) if s.isdigit() else None


def surface_from_text(*texts: str) -> int | None:
    """Superficie en m² a partir de texto libre («2,5 ha», «12.500 m²»).

    Parser de la versión 2.1.0. Se conserva como línea base del benchmark
    (``RulesV1``); el flujo usa :func:`solar_agent.textparse.surface_m2_from_text`,
    que además entiende cifras en letra y el formato «1 ha 36 a 71 ca» y no
    confunde el verbo («en 2019 ha sido inscrita») con hectáreas.
    """
    t = " ".join(x or "" for x in texts)
    m = re.search(r"([\d.,]+)\s*(?:ha|hect[áa]reas?)\b", t, re.I)
    if m:
        try:
            v = float(m.group(1).replace(".", "").replace(",", "."))
            if 0.1 <= v <= 10000:
                return int(v * 10000)
        except ValueError:
            pass
    m = re.search(r"(\d{1,3}(?:\.\d{3})+|\d{3,})(?:,\d+)?\s*(?:m2|m²|metros)", t, re.I)
    if m:
        v = int(m.group(1).replace(".", ""))
        return v if v >= 100 else None
    return None


def _plain(html: str) -> str:
    """HTML → texto plano de una línea (sin etiquetas ni entidades)."""
    return htmllib.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))).strip()


def parse_search(html: str) -> list[tuple[str, str]]:
    """Resultados de la búsqueda: lista de ``(id_subasta, texto_del_resultado)``.

    Cada resultado es un ``<li class="resultado-busqueda">`` con la referencia,
    el órgano gestor, el estado y una línea con el bien («FINCA RUSTICA…»).
    """
    out, seen = [], set()
    for block in re.split(r'<li class="resultado-busqueda"', html)[1:]:
        m = re.search(r"detalleSubasta\.php\?idSub=([A-Z0-9-]+)", block)
        if not m or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        text = _plain(block.split("<a ", 1)[0])  # el texto va antes del enlace
        out.append((m.group(1), text))
    return out


def looks_like_land(text: str) -> bool:
    """True si el texto describe suelo (finca rústica, terreno, olivar…) y no
    un inmueble edificado o urbano (vivienda, local, «finca urbana»…)."""
    text = text or ""
    land = _LAND_RE.search(text)
    if not land:
        return False
    built = _BUILT_RE.search(text)
    if not built:
        return True
    # Con ambos tipos de palabra manda la que aparece antes: «FINCA RÚSTICA con
    # vivienda» es suelo; «URBANA: vivienda… procedente de finca rústica», no.
    rustic = _RUSTIC_RE.search(text)
    return bool(rustic) and rustic.start() < built.start()


def _cell(s: str) -> str:
    s = re.sub(r"<br\s*/?>", " ", s, flags=re.I)
    return " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", s)).split())


def parse_goods(html: str) -> list[dict]:
    """Bienes de la pestaña «Bienes»: categoría oficial y campos de su tabla.

    Cada bien es un ``<h4>Bien 1 - Inmueble (Finca rústica)</h4>`` seguido de una
    tabla ``<th>campo</th><td>valor</td>``.
    """
    out = []
    for m in re.finditer(r"<h4>\s*(Bien\s+\d+\s*-\s*[^<]+)</h4>(.*?)</table>", html, re.S):
        head = _cell(m.group(1))
        cat = re.search(r"\(([^)]+)\)\s*$", head)
        fields = {
            _cell(k): _cell(v)
            for k, v in re.findall(r"<th>(.*?)</th>\s*<td>(.*?)</td>", m.group(2), re.S)
        }
        out.append({"category": cat.group(1) if cat else head, "fields": fields})
    return out


def lot_field(fields: dict, name: str) -> str:
    """Valor del primer campo cuyo nombre empieza por ``name`` («» si no hay)."""
    return next((v for k, v in fields.items() if k.lower().startswith(name.lower())), "")


def parse_value(html: str) -> int | None:
    """Valor de la subasta (o, si falta, la tasación) de «Información general»."""
    plain = _plain(html)
    m = re.search(r"Valor subasta\s*([\d.,]+)\s*€", plain, re.I) or re.search(
        r"(?:Valor de )?tasaci[óo]n\s*([\d.,]+)\s*€", plain, re.I
    )
    return parse_eur(m.group(1)) if m else None


# Una referencia sola, sin separadores; también de una construcción («5011501DISEMIN»).
_ONE_REF_RE = re.compile(r"(?:\d{5}[A-Z]\d{8}|(?!\d{14})\d{7}[0-9A-Z]{7})(?:\d{4}[A-Z]{2})?")


def parse_ref(field: str) -> tuple[str, list[str]]:
    """``(la referencia, todas si hay varias)`` del campo «Referencia catastral»."""
    one = re.sub(r"[\s.\-/]+", "", field).upper()
    if _ONE_REF_RE.fullmatch(one):
        return one, []
    # Con algo más escrito («RC …»), o varias. Las mal copiadas no se cuentan.
    refs = refs_from_text(field)
    if len(refs) > 1:
        return "", refs
    miscopied = _ONE_REF_RE.search(one)
    return refs[0] if refs else miscopied.group() if miscopied else "", []


def parse_detail(html: str) -> dict:
    """Localidad, descripción, RC y superficie del bien que interesa.

    Entre varios bienes elige el primero que el BOE clasifica como finca
    rústica; si no hay ninguno, el primero cuyo texto describe suelo. ``tipo``
    es «terreno» solo en esos dos casos. Sin tabla de bienes devuelve ``{}``.

    La descripción sale ya **anonimizada**: el texto original no se guarda.
    """
    goods = parse_goods(html)
    if not goods:
        return {}
    rustic = [g for g in goods if _RUSTIC_RE.search(g["category"])]
    land = rustic or [g for g in goods if looks_like_land(lot_field(g["fields"], "Descripci"))]
    fields = (land or goods)[0]["fields"]
    raw = lot_field(fields, "Descripci")
    given = lot_field(fields, "Referencia cat")
    ref, several = parse_ref(given)
    text = redact(raw)
    if several or (not ref and polygon_parcel_from_text(given)):  # lo lee la ficha de pruebas
        # Aparte: tras «Linda: sur, Fulano», el anonimizador la tomaría por otro lindero.
        text = f"{text}\n\n{redact(f'Referencia catastral: {given}.')}"
    size = surface_m2_from_text(raw) or surface_m2_from_text(
        lot_field(fields, "Información adicional")
    )
    return {
        "tipo": "terreno" if land else "",
        "rustica": bool(rustic),
        "localidad": lot_field(fields, "Localidad").title(),
        "ref_catastral": ref,
        "referencias": several,
        "descripcion": text,
        "parcial": partial_right(raw),
        "size_m2": int(size) if size else None,
    }


def _shares(text: str):
    """Las partes de la finca que nombra el texto, de la más precisa a la menos."""

    def found(pattern: str):
        return (m for m in re.finditer(pattern, text) if not _ANNEX_RE.match(text, m.end()))

    percents = (_PERCENT + _THEN_OWN, _OWN_THEN + _PERCENT, _PERCENT + _THEN_FINCA)
    for pattern in (*percents, _AT_START + _PERCENT):
        for m in found(pattern):
            raw = m[1]
            if raw[0].isdigit():
                value = float(raw.replace(",", "."))
            else:
                value = words_to_number(re.sub(r"^una?\s+", "", raw))
            if value and value < 100:
                yield f"el {value:g} %".replace(".", ",")
    for pattern in (_FRACTION + _THEN_OWN, _OWN_THEN + _FRACTION, _AT_START + _FRACTION):
        for m in found(pattern):
            num, den = (int(x) for x in m[1].split("/"))
            if 0 < num < den:
                yield f"{num}/{den}"
    for m in found(_INDIVISA):
        yield "mitad indivisa" if "mitad" in m[0] else "parte indivisa"
    for m in found(rf"{_HALF_OF}|{_HALF_FINCA}"):
        yield "la mitad" if "mitad" in m[0] else "una parte"


def partial_right(text: str) -> str:
    """Aviso de que no se vende la finca entera, con palabras nuestras; '' si no lo dice.

    No copia la frase de la ficha, que suele llevar el nombre del dueño.
    """
    t = " ".join(_deaccent(text or "").replace("\u2044", "/").split())  # «½»
    share = next(_shares(t), "")
    rights = [
        " ".join(m[0].split())
        for m in _RIGHT_RE.finditer(t)
        if not _NO_RIGHT_RE.search(t, max(0, m.start() - 40), m.start())
    ]
    found = [share] * bool(share) + list(dict.fromkeys(rights))
    if not found:
        return ""
    return f"{PARTIAL_SALE} {'una parte' if share else 'un derecho'}: {' y '.join(found)}"


def place_names(description: str) -> list[str]:
    """Lo único del texto registral que se consulta en servicios externos.

    Solo lo que el texto presenta como lugar («paraje…», «al sitio de…»), y sin
    marcas de anonimizado: el anonimizador no reconoce todos los nombres.
    """
    return [p for p in toponyms_from_text(description, limit=6) if "[" not in p and "]" not in p]


# ── Descarga ────────────────────────────────────────────────────────


def _get(session, url: str, params: dict | None = None, pause: float = 1.2) -> str:
    time.sleep(pause)  # cortesía con el servidor público
    r = session.get(url, params=params, timeout=35)
    r.raise_for_status()
    return r.text


def _search(session, base: str, province_code: str, subtype: str = "") -> list[tuple[str, str]]:
    """Subastas de inmuebles en curso de una provincia, de un subtipo o de todos."""
    params = {
        "campo[2]": "SUBASTA.ESTADO.CODIGO",
        "dato[2]": "EJ",  # celebrándose
        "campo[3]": "BIEN.TIPO",
        "dato[3]": "I",  # inmuebles
        "campo[8]": "BIEN.COD_PROVINCIA",
        "dato[8]": province_code,
        "page_hits": "500",
        "accion": "Buscar",
    }
    if subtype:
        params.update({"campo[4]": "BIEN.SUBTIPO", "dato[4]": subtype})
    return parse_search(_get(session, base + "subastas_ava.php", params))


def _read_lots(session, url: str, general: str) -> list[tuple[int, int | None, dict]]:
    """``[(nº de lote o 0, valor, datos del bien)]`` de una subasta.

    Cada lote se subasta aparte y tiene su ficha, con su valor. La de bienes, sin decir
    lote, solo enseña el primero.
    """
    lots = _LOTS_RE.search(_plain(general))
    total = int(lots[1]) if lots else 0
    if total < 2:
        return [(0, parse_value(general), parse_detail(_get(session, url + "&ver=3")))]
    if total > MAX_LOTS:
        log.warning("BOE: solo se miran %d de los %d lotes de %s", MAX_LOTS, total, url)
    out = []
    for n in range(1, min(total, MAX_LOTS) + 1):
        page = _get(session, f"{url}&ver=3&idLote={n}")
        out.append((n, parse_value(page), parse_detail(page)))
    return out


def _row(ref: str, url: str, province: str, lot: int, value: int | None, det: dict) -> dict:
    loc = det["localidad"]
    title = f"Subasta de terreno en {loc or province} ({ref})"
    extras = [f"lote {lot}" if lot else "", det["parcial"]]
    return {
        "id": f"boe-{ref}-lote-{lot}" if lot else f"boe-{ref}",
        "title": " · ".join([title, *filter(None, extras)]),
        "size_m2": det["size_m2"],
        "price_eur": value,
        "municipality": loc,
        "url": f"{url}&ver=3&idLote={lot}" if lot else url,
        "descripcion": det["descripcion"],
        "ref_catastral": det["ref_catastral"],
        "referencias": det["referencias"],
        "parcial": det["parcial"],
        "rustica": det["rustica"],
        "source": "subastas-boe",
    }


def fetch_auctions(cfg: dict, province: str = "malaga", max_details: int = 12) -> list[dict]:
    """Subastas de suelo en curso en una provincia andaluza (cacheado 1 día).

    Entran las que el BOE clasifica como «Finca rústica» y las que lo parecen
    por su texto: ninguna de las dos señales basta sola. Lo que se queda fuera
    se dice en la consola, y una lista a la que le falta alguna ficha por un
    fallo no se guarda.

    Devuelve dicts con las columnas del CSV del clasificador (sin coordenadas:
    se geocodifican después por localidad).
    """
    if province not in PROVINCES:
        raise ValueError(f"Provincia desconocida: {province!r}. Opciones: {', '.join(PROVINCES)}")
    code, name = PROVINCES[province]
    # Cambia cuando cambia lo que se guarda. v5: el anonimizador tapa más nombres.
    key = f"boe_subastas:v5:{province}:{max_details}"
    cached = get_json(cfg, key, ttl_days=1)
    if cached:  # una lista vacía no se da por buena
        return cached

    base = cfg["apis"].get("boe_subastas_base", DEFAULT_BASE)
    session = get_session(cfg)
    rustic = dict(_search(session, base, code, RUSTIC_SUBTYPE))
    everything = {**rustic, **dict(_search(session, base, code))}
    # Primero las rústicas oficiales, para que el tope de fichas no las deje fuera.
    picks = list(rustic) + [
        ref for ref, ctx in everything.items() if ref not in rustic and looks_like_land(ctx)
    ]
    log.info(
        "BOE: %d subastas de inmuebles en %s: %d con finca rústica según el BOE, %d más que "
        "parecen suelo por su texto y %d que no lo parecen y se omiten",
        len(everything),
        name,
        len(rustic),
        len(picks) - len(rustic),
        len(everything) - len(picks),
    )

    out: list[dict] = []
    failed = entered = 0
    for n, ref in enumerate(picks):
        if entered >= max_details:
            log.warning(
                "BOE: quedan %d subastas sin mirar por el tope de %d (--max-subastas)",
                len(picks) - n,
                max_details,
            )
            break
        url = f"{base}detalleSubasta.php?idSub={ref}"
        try:
            # ver=1: información general (valor); ver=3: bienes (todo lo demás)
            general = _get(session, url + "&ver=1")
            pages = _read_lots(session, url, general)
        except Exception as e:  # noqa: BLE001
            log.warning("BOE: no se pudo leer la ficha %s (%s)", ref, e)
            failed += 1
            continue
        if not all(det for _, _, det in pages):
            log.warning("BOE: la ficha %s no trae la tabla de bienes; se omite: %s", ref, url)
            failed += 1
            continue
        land = [page for page in pages if page[2]["tipo"] == "terreno"]
        if not land:
            log.info("BOE: la ficha de %s no describe suelo; se omite", ref)
            continue
        entered += 1
        out += [_row(ref, url, name, *page) for page in land]
    if out and not failed:
        put_json(cfg, key, out)
    return out


def reference_doubt(val: dict, municipality: str, listed_m2: float | None) -> str:
    """Por qué la parcela de la referencia puede no ser lo que se subasta («» si cuadra).

    ``val`` es lo que devuelve :func:`~solar_agent.verification.validate_location`.
    Lo que no se puede comparar (la subasta no da superficie) no cuenta como duda.
    """
    out = []
    if unknown := val.get("town_unknown") or (val.get("unavailable") and val["reasons"][0]):
        out.append(f"{unknown}. Vuelve a comprobarlo más tarde.")
    if val["checks"].get("municipality") is False:
        out.append(
            f"la referencia catastral es de {val['municipality']} y la subasta dice "
            f"{municipality}. Puede ser otra finca: comprueba la referencia."
        )
    # En suelo urbano el Catastro da la superficie construida: no se compara.
    if val["checks"].get("surface") is False and val["cls"] != "UR":
        official = val["surface_m2"]
        figures = f"{official:,.0f} m² en el Catastro y {listed_m2:,.0f} m² en la subasta"
        figures = figures.replace(",", ".")
        why = (
            "Puede tener más parcelas: pide todas las referencias."
            if official < listed_m2
            else "Puede que solo se venda una parte: confirma qué se vende."
        )
        out.append(f"la superficie no cuadra, {figures}. {why}")
    return " Además, ".join(out)


# «5011501DISEMIN» y «001800100UG63E»: construcciones en diseminado, fuera del casco.
_SCATTERED_RE = re.compile(r"\d{7}(?:DISEMIN|00[A-Z]{2}\d{2}[A-Z])")


def load_auctions(cfg: dict, province: str = "malaga", max_details: int = 12) -> list[Parcel]:
    """Subastas de suelo como parcelas listas para evaluar.

    Si la subasta trae referencia catastral, la parcela se localiza desde el
    principio en el Catastro (coordenada exacta, superficie oficial y clase) y se
    contrasta con lo que dice la subasta: si el municipio o la superficie no
    cuadran, la parcela lleva la duda anotada y su veredicto será provisional.
    Las que el Catastro clasifica como urbanas NO se omiten: el evaluador las
    descarta con el motivo «suelo urbano según el Catastro», así todas aparecen
    en el resultado (si la urbana es de otro municipio, o no se sabe, no se usa: queda la
    duda). Con varias referencias se parte de la primera y las busca todas la ficha de
    pruebas. Sin referencia, las coordenadas se aproximan por localidad/paraje y el veredicto
    es provisional hasta verificar la parcela.
    """
    _, name = PROVINCES[province]
    parcels: list[Parcel] = []
    for row in fetch_auctions(cfg, province, max_details):
        lat = lon = None
        listed = row["size_m2"]
        precision, size, cls, doubt = PRECISION_APPROX, listed, "", ""
        several = row.get("referencias") or []
        rc = normalize_ref(several[0] if several else row.get("ref_catastral"))
        val, given, point = {}, row["ref_catastral"], ""
        if wrong_control(row.get("ref_catastral")):
            doubt = (
                "las letras de control de la referencia catastral no cuadran: está mal copiada. "
                "Pide la buena."
            )
        elif len(rc) == 14:
            val = validate_location(
                rc,
                municipality=row["municipality"],
                surface_m2=listed,
                cfg=cfg,
                province=name,
            )
        other_town = val.get("town_unknown") or val.get("checks", {}).get("municipality") is False
        if several:
            doubt = (
                f"la subasta da {len(several)} referencias catastrales ({', '.join(several)}). "
                "Comprueba qué parcelas se venden."
            )
            if val.get("lat") is not None and not other_town:
                lat, lon = val["lat"], val["lon"]
        elif val.get("cls") == "UR" and other_town:
            # Urbana y de otro municipio, o no se sabe: no sirve ni para descartar.
            doubt = reference_doubt(val, row["municipality"], listed)
        elif val.get("cls") == "UR" and row.get("rustica") and _SCATTERED_RE.match(rc):
            # La casa de la finca: no dice cuánto mide ni que el suelo sea urbano, pero sí
            # dónde está. La ficha de pruebas busca la parcela con ese punto.
            given = ""
            doubt = (
                "la referencia catastral es la de una construcción de la finca, no la del suelo. "
                "Pide la de la parcela."
            )
            if val["lat"] is not None:
                lat, lon, point = val["lat"], val["lon"], POINT_EXACT
        elif val.get("cls"):
            cls = val["cls"]
            if cls == "UR":
                log.info("%s: el Catastro la clasifica como urbana; se descartará", row["id"])
            size = val["surface_m2"] or listed
            doubt = reference_doubt(val, row["municipality"], listed)
            if val["lat"] is not None:
                lat, lon, precision = val["lat"], val["lon"], PRECISION_EXACT
        if lat is None:
            lat, lon, level = geocode(
                cfg,
                row["title"].split(" · ")[0],  # los avisos no son parajes
                row["municipality"],
                province=name,
                places=place_names(row["descripcion"]),
            )
            if lat is None:
                log.warning(
                    "Sin coordenadas para %s (%s); se omite", row["id"], row["municipality"] or "?"
                )
                continue
            log.debug("%s geocodificada a nivel %s", row["id"], level)
        if row.get("parcial"):  # delante: verificar la parcela no quita esta duda
            doubt = ". Además, ".join(filter(None, [row["parcial"], doubt]))
        parcels.append(
            Parcel(
                id=row["id"],
                title=row["title"],
                lat=lat,
                lon=lon,
                size_m2=size,
                price_eur=row["price_eur"],
                municipality=row["municipality"],
                province=name,
                url=row["url"],
                source=row["source"],
                description=row["descripcion"],
                ref_catastral=given,
                point_kind=point,
                coord_precision=precision,
                catastro_class=cls,
                doubt=doubt,
                listed_m2=listed or 0.0,
            )
        )
    return parcels
