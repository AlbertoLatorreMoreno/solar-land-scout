"""Fuente pública: Subastas del BOE (subastas.boe.es).

El Portal de Subastas de la Agencia Estatal BOE publica las subastas
judiciales y administrativas en curso. Es una fuente **pública y oficial** de
terrenos (a menudo baratos) que trae algo que los portales casi nunca dan: la
**referencia catastral**, con la que el agente localiza la parcela real.

Flujo: búsqueda de inmuebles en subasta de una provincia → detalle de cada
subasta que parezca suelo (pestañas «información general» y «bienes») →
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
from ..geo.geolocate import cadastral_ref_details, cadastral_ref_to_coords, normalize_ref
from ..models import PRECISION_APPROX, PRECISION_EXACT, Parcel
from ..textparse import surface_m2_from_text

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


def parse_detail(html: str) -> dict:
    """Extrae valor, localidad, descripción, RC y superficie de una ficha."""
    plain = _plain(html)
    d: dict = {}
    m = re.search(r"Valor [Ss]ubasta\s*([\d.,]+)\s*€", plain) or re.search(
        r"Valor de tasaci[óo]n\s*([\d.,]+)\s*€", plain, re.I
    )
    if m:
        d["valor"] = parse_eur(m.group(1))
    m = re.search(r"Localidad\s+([A-ZÁÉÍÓÚÑa-záéíóúñ .'()-]+?)\s+Provincia", plain)
    if not m:
        m = re.search(r"\b\d{5}\s*-?\s*([A-ZÁÉÍÓÚÑ .'-]{3,40}?)\s*\(", plain)
    if m:
        d["localidad"] = m.group(1).strip().title()
    m = re.search(r"Referencia catastral\s*([0-9A-Z]{14,20})", plain, re.I)
    if m:
        d["ref_catastral"] = m.group(1)
    # La descripción útil es la del bien («Datos del bien subastado … Descripción
    # …»); antes hay avisos legales que también contienen la palabra.
    m = re.search(
        r"Datos del bien subastado.*?Descripci[óo]n\s*(.{30,600}?)"
        r"(?:IDUFIR|Referencia catastral|Direcci[óo]n|Localidad|Ver cartograf|$)",
        plain,
        re.I,
    ) or re.search(
        r"Descripci[óo]n\s*(.{30,600}?)(?:Direcci[óo]n|Localidad|Ver cartograf)", plain, re.I
    )
    if m:
        d["descripcion"] = m.group(1).strip()
    if looks_like_land(d.get("descripcion") or plain[:4000]):
        d["tipo"] = "terreno"
    size = surface_m2_from_text(d.get("descripcion", "")) or surface_m2_from_text(plain[:4000])
    d["size_m2"] = int(size) if size else None
    return d


# ── Descarga ────────────────────────────────────────────────────────


def _get(session, url: str, params: dict | None = None, pause: float = 1.2) -> str:
    time.sleep(pause)  # cortesía con el servidor público
    r = session.get(url, params=params, timeout=35)
    r.raise_for_status()
    return r.text


def fetch_auctions(cfg: dict, province: str = "malaga", max_details: int = 12) -> list[dict]:
    """Subastas de suelo en curso en una provincia andaluza (cacheado 1 día).

    Devuelve dicts con las columnas del CSV del clasificador (sin coordenadas:
    se geocodifican después por localidad).
    """
    if province not in PROVINCES:
        raise ValueError(f"Provincia desconocida: {province!r}. Opciones: {', '.join(PROVINCES)}")
    code, name = PROVINCES[province]
    key = f"boe_subastas:v1:{province}:{max_details}"
    cached = get_json(cfg, key, ttl_days=1)
    if cached:  # una lista vacía no se da por buena
        return cached

    base = cfg["apis"].get("boe_subastas_base", DEFAULT_BASE)
    session = get_session(cfg)
    params = {
        "campo[2]": "SUBASTA.ESTADO.CODIGO",
        "dato[2]": "EJ",  # celebrándose
        "campo[3]": "BIEN.TIPO",
        "dato[3]": "I",  # inmuebles
        "campo[8]": "BIEN.COD_PROVINCIA",
        "dato[8]": code,
        "page_hits": "50",
        "accion": "Buscar",
    }
    results = parse_search(_get(session, base + "subastas_ava.php", params, pause=0))
    log.info("BOE: %d subastas de inmuebles en %s", len(results), name)

    out: list[dict] = []
    for ref, ctx in results:
        if len(out) >= max_details:
            break
        if ctx and not looks_like_land(ctx):
            continue
        url = f"{base}detalleSubasta.php?idSub={ref}"
        try:
            # ver=1: información general; ver=3: bienes (localidad, RC, descripción)
            det = parse_detail(_get(session, url + "&ver=1"))
            for k, v in parse_detail(_get(session, url + "&ver=3")).items():
                if v and not det.get(k):
                    det[k] = v
        except Exception as e:  # noqa: BLE001
            log.debug("BOE detalle %s: %s", ref, e)
            continue
        if det.get("tipo") != "terreno":
            continue
        loc = det.get("localidad", "")
        out.append(
            {
                "id": f"boe-{ref}",
                "title": f"Subasta de terreno en {loc or name} ({ref})",
                "size_m2": det.get("size_m2"),
                "price_eur": det.get("valor"),
                "municipality": loc,
                "url": url,
                "descripcion": det.get("descripcion", ""),
                "ref_catastral": det.get("ref_catastral", ""),
                "source": "subastas-boe",
            }
        )
    if out:
        put_json(cfg, key, out)
    return out


def load_auctions(cfg: dict, province: str = "malaga", max_details: int = 12) -> list[Parcel]:
    """Subastas de suelo como parcelas listas para evaluar.

    Si la subasta trae referencia catastral, la parcela se localiza desde el
    principio en el Catastro (coordenada exacta, superficie oficial y clase).
    Las que el Catastro clasifica como urbanas NO se omiten: el evaluador las
    descarta con el motivo «suelo urbano según el Catastro», así todas aparecen
    en el resultado. Sin referencia, las coordenadas se aproximan por
    localidad/paraje y el veredicto es provisional hasta verificar la parcela.
    """
    _, name = PROVINCES[province]
    parcels: list[Parcel] = []
    for row in fetch_auctions(cfg, province, max_details):
        lat = lon = None
        precision, size, cls = PRECISION_APPROX, row["size_m2"], ""
        rc = normalize_ref(row.get("ref_catastral"))
        det = cadastral_ref_details(rc, cfg) if len(rc) == 14 else None
        if det:
            cls = det["cls"]
            if cls == "UR":
                log.info("%s: el Catastro la clasifica como urbana; se descartará", row["id"])
            xy = cadastral_ref_to_coords(rc, cfg)
            if xy:
                lat, lon, precision = xy["lat"], xy["lon"], PRECISION_EXACT
            size = det["surface_m2"] or size
        if lat is None:
            lat, lon, level = geocode(
                cfg, row["title"], row["municipality"], row["descripcion"], province=name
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
                url=row["url"],
                source=row["source"],
                description=row["descripcion"],
                ref_catastral=row["ref_catastral"],
                coord_precision=precision,
                catastro_class=cls,
            )
        )
    return parcels
