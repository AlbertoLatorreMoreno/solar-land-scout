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
from ..models import PRECISION_APPROX, PRECISION_EXACT, Parcel
from ..pii import redact
from ..textparse import surface_m2_from_text, toponyms_from_text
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
    r"edificaci[óo]n|urbana)\b",
    re.I,
)
_RUSTIC_RE = re.compile(r"\br[úu]stic", re.I)
# «SUBASTA SUB-JA-2026-000001 (9 lotes)» en los resultados del buscador.
_LOTS_RE = re.compile(r"\((\d+) lotes\)", re.I)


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
    ref = re.match(
        r"[0-9A-Z]{14,20}", re.sub(r"[\s.\-/]+", "", lot_field(fields, "Referencia cat"))
    )
    size = surface_m2_from_text(raw) or surface_m2_from_text(
        lot_field(fields, "Información adicional")
    )
    return {
        "tipo": "terreno" if land else "",
        "rustica": bool(rustic),
        "localidad": lot_field(fields, "Localidad").title(),
        "ref_catastral": ref.group() if ref else "",
        "descripcion": redact(raw),
        "size_m2": int(size) if size else None,
    }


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
    # v2: descripción anonimizada. La v1 la guardaba tal cual: no se reutiliza.
    key = f"boe_subastas:v2:{province}:{max_details}"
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
    failed = 0
    for n, ref in enumerate(picks):
        if len(out) >= max_details:
            log.warning(
                "BOE: quedan %d subastas sin mirar por el tope de %d (--max-subastas)",
                len(picks) - n,
                max_details,
            )
            break
        url = f"{base}detalleSubasta.php?idSub={ref}"
        try:
            # ver=1: información general (valor); ver=3: bienes (todo lo demás)
            value = parse_value(_get(session, url + "&ver=1"))
            det = parse_detail(_get(session, url + "&ver=3"))
        except Exception as e:  # noqa: BLE001
            log.warning("BOE: no se pudo leer la ficha %s (%s)", ref, e)
            failed += 1
            continue
        if not det:
            log.warning("BOE: la ficha %s no trae la tabla de bienes; se omite: %s", ref, url)
            failed += 1
            continue
        if ref in rustic and not det["rustica"]:
            # La finca rústica va en otro lote y la ficha solo enseña el primero.
            log.warning("BOE: %s tiene una finca rústica en otro lote; mírala en %s", ref, url)
        if det["tipo"] != "terreno":
            log.info("BOE: la ficha de %s no describe suelo; se omite", ref)
            continue
        lots = _LOTS_RE.search(everything[ref])
        if lots:
            log.warning("BOE: %s tiene %s lotes y solo se evalúa uno: %s", ref, lots.group(1), url)
        loc = det["localidad"]
        out.append(
            {
                "id": f"boe-{ref}",
                "title": f"Subasta de terreno en {loc or name} ({ref})",
                "size_m2": det["size_m2"],
                "price_eur": value,
                "municipality": loc,
                "url": url,
                "descripcion": det["descripcion"],
                "ref_catastral": det["ref_catastral"],
                "source": "subastas-boe",
            }
        )
    if out and not failed:
        put_json(cfg, key, out)
    return out


def reference_doubt(val: dict, municipality: str, listed_m2: float | None) -> str:
    """Por qué la parcela de la referencia puede no ser lo que se subasta («» si cuadra).

    ``val`` es lo que devuelve :func:`~solar_agent.verification.validate_location`.
    Lo que no se puede comparar (la subasta no da superficie) no cuenta como duda.
    """
    out = []
    if val.get("unavailable"):
        out.append(f"{val['reasons'][0]}. Vuelve a comprobarlo más tarde.")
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


def load_auctions(cfg: dict, province: str = "malaga", max_details: int = 12) -> list[Parcel]:
    """Subastas de suelo como parcelas listas para evaluar.

    Si la subasta trae referencia catastral, la parcela se localiza desde el
    principio en el Catastro (coordenada exacta, superficie oficial y clase) y se
    contrasta con lo que dice la subasta: si el municipio o la superficie no
    cuadran, la parcela lleva la duda anotada y su veredicto será provisional.
    Las que el Catastro clasifica como urbanas NO se omiten: el evaluador las
    descarta con el motivo «suelo urbano según el Catastro», así todas aparecen
    en el resultado (si la urbana es de otro municipio, no se usa: queda la duda). Sin referencia, las coordenadas se aproximan por
    localidad/paraje y el veredicto es provisional hasta verificar la parcela.
    """
    _, name = PROVINCES[province]
    parcels: list[Parcel] = []
    for row in fetch_auctions(cfg, province, max_details):
        lat = lon = None
        listed = row["size_m2"]
        precision, size, cls, doubt = PRECISION_APPROX, listed, "", ""
        rc = normalize_ref(row.get("ref_catastral"))
        val = {}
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
        if val.get("cls") == "UR" and val["checks"].get("municipality") is False:
            # Urbana y de otro municipio: la referencia está mal. No sirve ni para descartar.
            doubt = reference_doubt(val, row["municipality"], listed)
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
                row["title"],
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
                ref_catastral=row["ref_catastral"],
                coord_precision=precision,
                catastro_class=cls,
                doubt=doubt,
                listed_m2=listed or 0.0,
            )
        )
    return parcels
