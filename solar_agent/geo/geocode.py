"""Geocodificación de anuncios sin coordenadas exactas.

Muchos anuncios de terrenos solo traen el municipio y, a veces, el nombre del
paraje («Los Cerrajones, Álora»). Este módulo intenta acercarse al PARAJE real
y, si no lo consigue, cae al centro del municipio:

1. Extrae varios candidatos a topónimo del título y de la descripción.
2. Los busca en Nominatim y, si no los conoce, en OpenStreetMap/Overpass
   (muchos parajes y diseminados están como ``place=locality/hamlet``).
3. **Guardarraíl:** rechaza un acierto que caiga en OTRO municipio (topónimos
   homónimos) o a más de ``MAX_PARAJE_KM`` del centro del municipio.

Respeta la política de uso de Nominatim (máx. ~1 petición/s) y cachea todo.
"""

from __future__ import annotations

import logging
import re
import time

from . import get_session, haversine_km, overpass_query
from .cache import get_json, put_json

log = logging.getLogger(__name__)

NOMINATIM_SEARCH = "https://nominatim.openstreetmap.org/search"
NOMINATIM_REVERSE = "https://nominatim.openstreetmap.org/reverse"
DEFAULT_PROVINCE = "Málaga"
# Distancia máxima admitida entre un acierto «de paraje» y el centro del
# municipio: por encima asumimos que el geocodificador se ha ido de sitio.
MAX_PARAJE_KM = 18.0

# Palabras genéricas que NO son topónimo (se quitan al buscar el paraje).
_STOP = {
    "finca",
    "terreno",
    "terrenos",
    "parcela",
    "parcelas",
    "solar",
    "suelo",
    "rustico",
    "rústico",
    "urbano",
    "urbanizable",
    "paraje",
    "partido",
    "partida",
    "pago",
    "cortijo",
    "camino",
    "carretera",
    "ctra",
    "calle",
    "avenida",
    "plaza",
    "urbanizacion",
    "urbanización",
    "diseminado",
    "diseminados",
    "zona",
    "sector",
    "poligono",
    "polígono",
    "entrada",
    "salida",
    "km",
    "km.",
    "por",
    "para",
    "con",
    "sin",
    "cerca",
    "junto",
    "ciudad",
    "pueblo",
    "venta",
    "vendo",
    "magnificas",
    "magníficas",
    "magnifico",
    "espectacular",
    "vistas",
    "mar",
    "playa",
    "campo",
    "monte",
    "montes",
    "de",
    "del",
    "la",
    "el",
    "los",
    "las",
    "en",
    "y",
    "o",
    "a",
    "un",
    "una",
    "al",
    "su",
    "sus",
    "este",
    "esta",
    "subasta",
}

# Vocales → clase insensible a tildes (OSM suele tildar: «Antón», no «Anton»).
_ACCENT = {"a": "[aá]", "e": "[eé]", "i": "[ií]", "o": "[oó]", "u": "[uúü]", "n": "[nñ]"}
_DEACC = str.maketrans("áàäéèëíìïóòöúùüñç", "aaaeeeiiiooouuunc")

_last_call = [0.0]


# ── Candidatos a topónimo ───────────────────────────────────────────


def _clean_segment(seg: str) -> str:
    """Quita ruido (s/n, números de portal, «Diseminado») de un segmento."""
    s = re.sub(r"\bs/?n\b", " ", seg, flags=re.I)
    s = re.sub(r"\bdiseminad[oa]s?\b", " ", s, flags=re.I)
    s = re.sub(r"\b\d+\b", " ", s)  # números sueltos (portal, km...)
    s = re.sub(r"\s+", " ", s).strip(" ,-")
    return s


def topo_candidates(title: str, description: str, muni: str) -> list[str]:
    """Posibles topónimos (paraje) del anuncio, de mejor a peor.

    Primero los segmentos del título (sin el municipio); después secuencias de
    palabras «propias» de la descripción (p. ej. «PINARES SAN ANTON ...» →
    «Pinares San Anton»). Devuelve como máximo 6.
    """
    muni_words = {w for w in re.split(r"\W+", (muni or "").lower()) if w}
    cands: list[str] = []

    def add(phrase: str) -> None:
        p = re.sub(r"\s+", " ", phrase).strip()
        letters = re.sub(r"[^a-zá-úñ]", "", p, flags=re.I)
        if len(letters) >= 4 and p.lower() not in {c.lower() for c in cands}:
            cands.append(p)

    # 1) segmentos del título (sin el municipio, que va tras la última coma)
    body = re.sub(r"^\s*terreno\s+en\s+", "", title or "", flags=re.I)
    parts = [p.strip() for p in body.split(",") if p.strip()]
    for seg in parts[:-1] if len(parts) > 1 else parts:
        words = [
            w
            for w in _clean_segment(seg).split()
            if w.lower() not in _STOP and w.lower() not in muni_words
        ]
        if words:
            add(" ".join(words))

    # 2) secuencias de palabras «propias» de la descripción
    if description:
        text = re.sub(r"[^\wáéíóúñÁÉÍÓÚÑ ]+", " ", description)
        run: list[str] = []
        for tok in text.split():
            low = tok.lower()
            if low in _STOP or low in muni_words or low.isdigit() or len(tok) < 3:
                if len(run) >= 2:
                    add(" ".join(run[:3]))
                run = []
            else:
                run.append(tok.title())
                if len(run) == 3:
                    add(" ".join(run))
        if len(run) >= 2:
            add(" ".join(run[:3]))
    return cands[:6]


def osm_name_regex(name: str) -> str | None:
    """Regex de Overpass para un topónimo, insensible a tildes.

    Une las palabras significativas con ``.*`` (tolera «de/la» intermedios):
    «Pinares San Anton» → ``P[ií]n[aá]r[eé]s.*S[aá][nñ].*[aá][nñ]t[oó][nñ]``.
    """
    words = re.findall(r"[a-záéíóúñ]{3,}", name, re.I)
    if not words:
        return None
    return ".*".join("".join(_ACCENT.get(ch, ch) for ch in w.lower()) for w in words)


def normalize_muni(s: str) -> str:
    """Nombre de municipio comparable: minúsculas, sin tildes ni espacios."""
    return re.sub(r"[^a-z]", "", (s or "").lower().translate(_DEACC))


# ── Servicios externos (con caché) ──────────────────────────────────


def _throttle_nominatim() -> None:
    """Cortesía con Nominatim: como máximo ~1 petición por segundo."""
    dt = time.time() - _last_call[0]
    if dt < 1.1:
        time.sleep(1.1 - dt)


def nominatim_search(cfg: dict, query: str) -> tuple[float, float] | None:
    """Geocodifica una consulta de texto (España). Cachea también los fallos."""
    key = "nominatim:" + query.lower()
    cached = get_json(cfg, key, ttl_days=180)
    if cached is not None:
        return (cached[0], cached[1]) if cached else None
    _throttle_nominatim()
    try:
        r = get_session(cfg).get(
            cfg["apis"].get("nominatim_base", NOMINATIM_SEARCH),
            params={
                "q": query,
                "format": "json",
                "limit": 1,
                "countrycodes": "es",
                "accept-language": "es",
            },
            timeout=cfg["apis"].get("request_timeout_s", 30),
        )
        _last_call[0] = time.time()
        r.raise_for_status()
        data = r.json()
    except Exception as e:  # noqa: BLE001
        log.warning("Nominatim falló para %r: %s", query, e)
        return None
    if not data:
        put_json(cfg, key, [])  # cachea el «no encontrado»
        return None
    lat, lon = float(data[0]["lat"]), float(data[0]["lon"])
    put_json(cfg, key, [lat, lon])
    return lat, lon


def nominatim_candidates(cfg: dict, query: str, limit: int = 5) -> list[dict]:
    """Varios resultados de Nominatim para un topónimo, con su nombre completo.

    Lo usa el agente verificador: ante un paraje ambiguo necesita ver las
    alternativas (nombre, tipo y coordenadas), no solo la primera.
    """
    key = f"nominatim_n{limit}:" + query.lower()
    cached = get_json(cfg, key, ttl_days=180)
    if cached is not None:
        return cached
    _throttle_nominatim()
    try:
        r = get_session(cfg).get(
            cfg["apis"].get("nominatim_base", NOMINATIM_SEARCH),
            params={
                "q": query,
                "format": "json",
                "limit": limit,
                "countrycodes": "es",
                "accept-language": "es",
            },
            timeout=cfg["apis"].get("request_timeout_s", 30),
        )
        _last_call[0] = time.time()
        r.raise_for_status()
        data = r.json()
    except Exception as e:  # noqa: BLE001
        log.warning("Nominatim falló para %r: %s", query, e)
        return []
    out = [
        {
            "nombre": d.get("display_name", ""),
            "tipo": f"{d.get('class', '')}/{d.get('type', '')}",
            "lat": round(float(d["lat"]), 6),
            "lon": round(float(d["lon"]), 6),
        }
        for d in data
    ]
    put_json(cfg, key, out)
    return out


def reverse_municipality(cfg: dict, lat: float, lon: float) -> str:
    """Municipio en el que cae una coordenada (Nominatim reverse, cacheado)."""
    key = f"revmuni:{lat:.4f}:{lon:.4f}"
    cached = get_json(cfg, key, ttl_days=180)
    if cached is not None:
        return cached
    _throttle_nominatim()
    try:
        r = get_session(cfg).get(
            cfg["apis"].get("nominatim_reverse", NOMINATIM_REVERSE),
            params={"lat": lat, "lon": lon, "format": "json", "zoom": 10, "accept-language": "es"},
            timeout=cfg["apis"].get("request_timeout_s", 30),
        )
        _last_call[0] = time.time()
        r.raise_for_status()
        a = r.json().get("address", {})
        muni = (
            a.get("municipality")
            or a.get("city")
            or a.get("town")
            or a.get("village")
            or a.get("county")
            or ""
        )
    except Exception as e:  # noqa: BLE001
        log.debug("Nominatim reverse falló (%s, %s): %s", lat, lon, e)
        return ""  # no se cachea un fallo de red
    put_json(cfg, key, muni)
    return muni


def same_municipality(cfg: dict, lat: float, lon: float, muni: str) -> bool:
    """True si la coordenada cae en el municipio esperado.

    Evita aceptar un topónimo homónimo de OTRO municipio (p. ej. «Fuente
    Amarga» de Almogía cuando la parcela es de Antequera).
    """
    if not muni:
        return True  # sin municipio de referencia no se puede comprobar
    want = normalize_muni(muni)
    got = normalize_muni(reverse_municipality(cfg, lat, lon))
    if not got:
        return True
    return want == got or want in got or got in want


def overpass_place(
    cfg: dict, name: str, anchor: tuple[float, float], radius_km: float = 22.0
) -> tuple[float, float] | None:
    """Busca un topónimo en OSM (place/natural) cerca del municipio.

    Devuelve la coordenada del elemento más cercano al ancla. Cacheado.
    """
    key = f"osm_place:{name.lower()}:{anchor[0]:.3f}:{anchor[1]:.3f}"
    cached = get_json(cfg, key, ttl_days=180)
    if cached is not None:
        return (cached[0], cached[1]) if cached else None
    rx = osm_name_regex(name)
    if not rx:
        return None
    r_m = int(radius_km * 1000)
    q = f"""
    [out:json][timeout:25];
    (
      node["place"](around:{r_m},{anchor[0]},{anchor[1]})["name"~"{rx}",i];
      node["natural"](around:{r_m},{anchor[0]},{anchor[1]})["name"~"{rx}",i];
      way["place"](around:{r_m},{anchor[0]},{anchor[1]})["name"~"{rx}",i];
    );
    out center 25;
    """
    try:
        data = overpass_query(q, cfg)
    except Exception as e:  # noqa: BLE001
        log.debug("Overpass place %r: %s", name, e)
        return None
    best = None
    for e in data.get("elements", []):
        c = e.get("center") or e
        if "lat" not in c or "lon" not in c:
            continue
        d = haversine_km(anchor[0], anchor[1], c["lat"], c["lon"])
        if best is None or d < best[0]:
            best = (d, c["lat"], c["lon"])
    if best is None:
        put_json(cfg, key, [])
        return None
    put_json(cfg, key, [best[1], best[2]])
    return best[1], best[2]


# ── API pública ─────────────────────────────────────────────────────


def geocode(
    cfg: dict,
    title: str,
    muni: str,
    description: str = "",
    province: str = DEFAULT_PROVINCE,
    places: list[str] | None = None,
) -> tuple[float | None, float | None, str]:
    """Coordenadas aproximadas de un anuncio: ``(lat, lon, nivel)``.

    ``nivel`` es ``"paraje"`` (se encontró el topónimo dentro del municipio),
    ``"municipio"`` (centro del municipio) o ``"?"`` (no se pudo geocodificar).

    ``places`` son topónimos ya extraídos: si se dan, solo se consultan esos.
    Es lo que hay que usar con textos registrales, donde cualquier otro grupo de
    palabras puede ser el nombre de una persona.
    """
    anchor = nominatim_search(cfg, f"{muni}, {province}, España") if muni else None
    candidates = topo_candidates(title, description, muni) if places is None else places

    def plausible(pt: tuple[float, float] | None) -> bool:
        return bool(
            pt
            and haversine_km(pt[0], pt[1], anchor[0], anchor[1]) <= MAX_PARAJE_KM
            and same_municipality(cfg, pt[0], pt[1], muni)
        )

    if anchor:
        # 1) Nominatim por cada candidato (preciso si lo conoce).
        for cand in candidates:
            pt = nominatim_search(cfg, f"{cand}, {muni}, {province}, España")
            if plausible(pt):
                return pt[0], pt[1], "paraje"
        # 2) OSM/Overpass (parajes y diseminados que Nominatim no resuelve).
        for cand in candidates:
            pt = overpass_place(cfg, cand, anchor)
            if plausible(pt):
                return pt[0], pt[1], "paraje"
        return anchor[0], anchor[1], "municipio"

    # Sin ancla del municipio (raro): el primer paraje que se encuentre.
    for cand in candidates:
        pt = nominatim_search(cfg, f"{cand}, {province}, España")
        if pt:
            return pt[0], pt[1], "paraje"
    return None, None, "?"
