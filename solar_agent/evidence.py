"""Ficha de pruebas: elegir la parcela correcta entre decenas de parecidas.

Buscar cerca de un topónimo deja decenas de parcelas de superficie similar, y
comprobar solo «existe + municipio + superficie ±25 %» acepta cualquiera de
ellas. Aquí cada candidata lleva una **ficha de pruebas** y decide el código:

===============  ==========================================================
``superficie``   diferencia con la del texto (con peso, nunca como corte)
``distancia``    metros al topónimo del texto más cercano
``clase``        referencia de formato rústico o urbano
``paraje``       metros a las parcelas que llevan oficialmente el paraje del texto
``nombre``       paraje y vías del Catastro que aparecen en el texto (solo sin CAT)
``vecino``       toca el camino, carretera o arroyo que el texto llama por su nombre
``linde``        el texto linda con un camino, carretera o arroyo y ella también
``cultivo``      cultivo del texto frente al de las subparcelas
``construida``   el texto habla de una casa o nave (o no) y ella la tiene (o no)
===============  ==========================================================

Si el anuncio trae punto o planos se suman ``punto``, ``zona``, ``forma``,
``vecinas`` y, para las finalistas, ``entorno`` (:mod:`solar_agent.listing_signals`).

Es enlace probabilístico de registros (Fellegi y Sunter, 1969). Cada prueba
pesa ``m / u``: con qué frecuencia la da la parcela correcta (``m``, ajustada
con lotes de verdad conocida) frente a las demás parcelas **de ese municipio**
(``u``, contada en el momento, sin etiquetas). Un paraje que comparten todas
las candidatas no pesa nada; una superficie idéntica a la del texto, que casi
ninguna otra tiene, pesa mucho.

Con la descarga CAT de la provincia (:mod:`solar_agent.geo.catastro_cat`) todas
las pruebas menos ``linde`` se miran en el municipio entero. Sin ella, las que
salen de la ficha del Catastro solo se miran en las preseleccionadas y no hay
``vecino`` ni ``paraje``: hacen falta los nombres de todas las parcelas.

``paraje`` es una distancia y no un «se llama igual» porque el Registro y el
Catastro suelen llamar de otra manera a la misma finca: en desarrollo la mitad
no lleva el nombre que da el texto, pero está al lado de las que sí. Si ninguna
parcela del municipio lo lleva, el nombre no dice nada y no hay prueba.

Las pistas las leen reglas del texto. El agente verificador puede añadir otras
(:class:`Hints`), pero no elige parcela ni ve cuál ganaría: decide este módulo.

La probabilidad final incluye la hipótesis «la correcta no está entre las
candidatas». Solo se **acepta** si la primera supera ``accept_p``; si no, queda
**ambigua** y se devuelven las mejores para revisarlas a mano.
"""

from __future__ import annotations

import difflib
import heapq
import json
import logging
import math
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from functools import lru_cache
from itertools import combinations
from pathlib import Path

from . import listing_signals as signals
from .exact_area import POINT_REACH, same_areas
from .geo import haversine_km
from .geo.catastro_atom import (
    Municipality,
    is_public_domain,
    municipality_parcels,
    resolve_municipality,
    to_utm,
)
from .geo.catastro_cat import cat_details, cat_municipality
from .geo.geocode import nominatim_candidates
from .geo.geolocate import cadastral_ref_details, note_failures, service_failures
from .geo.nomenclator import nga_search, plain
from .geo.ocr import printed_refs
from .geo.plan_context import Scenes
from .geo.plan_shape import captures, read_plans
from .pii import redact
from .textparse import (
    areas_from_text,
    linderos_from_text,
    neighbours_from_text,
    parts_from_text,
    polygon_parcel_from_text,
    polygons_from_text,
    refs_from_text,
    sealed_refs_from_text,
    surface_m2_from_text,
    toponyms_from_text,
)

log = logging.getLogger(__name__)

WEIGHTS_FILE = Path(__file__).with_name("evidence_weights.json")
SHORTLIST = 40  # fichas del Catastro que se piden por anuncio…
SHORTLIST_NO_ANCHOR = 15  # …y si no hay topónimo: solo cuentan las de superficie casi igual
ACCEPT_P = 0.9
FINALISTS = 6  # las que se cotejan con el entorno del plano
SPLIT_CROPS = 3  # cultivos con su superficie que hacen falta para señalar una parcela…
SPLIT_TOLERANCE = 0.02  # …y lo que puede variar la parte de cada uno, sobre el total
GROUP_TOLERANCE = 0.05  # entre lo que suman las parcelas de una finca y lo anunciado
# …y si el texto da la referencia completa de todas: la superficie ya no las señala, solo no
# puede desmentirlas, como la de una parcela sola (``DEFAULT_AREA_TOLERANCE``).
SEALED_TOLERANCE = 0.25
# Previa de lo leído en una foto sin letras de control. Puesta a mano, como la de «implicita»
# (0,5) pero menor: con ella no basta la superficie, hace falta otra prueba más.
WEAK_PRIOR = 0.1
PRINTED = ("impresa", "debil")  # lo que solo dice una foto, con letras de control y sin ellas
PUBLIC_TYPES = {"camino", "carretera", "agua", "ferrocarril"}

# Niveles de cada prueba. ZONE_FEATURES se mira siempre en todo el municipio;
# CAT_FEATURES, también si hay CAT; lo demás, solo en las preseleccionadas.
ZONE_FEATURES = ("superficie", "distancia", "clase")
CAT_FEATURES = ("paraje", "nombre", "vecino", "cultivo", "construida_si", "construida_no")
LEVELS = {
    "superficie": ("igual", "<=2%", "<=10%", "<=25%", "<=50%", ">50%"),
    "distancia": ("<=250", "<=500", "<=1000", "<=2000", ">2000"),
    "clase": ("rustica", "urbana"),
    "paraje": ("dentro", "<=250", "<=1000", "<=2000", ">2000"),
    "nombre": ("todo", "parte", "nada", "sin_nombre"),
    "vecino": ("si", "no"),
    "linde": ("si", "no"),
    "cultivo": ("si", "no", "sin_dato"),
    "construida_si": ("si", "no"),  # el texto habla de una construcción
    "construida_no": ("si", "no"),  # el texto no habla de ninguna
}

# ── Pistas del texto ─────────────────────────────────────────────────

# Cultivo del texto → cómo lo llama el Catastro (sin tildes, en mayúsculas).
_CROPS = {
    "olivar": (r"OLIV", r"OLIV"),
    "vina": (r"\bVINAS?\b|VINEDO", r"\bVINA|VINEDO"),
    "almendro": (r"ALMENDR", r"ALMENDR"),
    "regadio": (r"REGADI|\bRIEGO\b", r"REGADI|RIEGO|HUERTA|INVERNADERO"),
    "secano": (r"SECANO", r"SECANO"),
    "labor": (r"\bLABOR\b|LABRADI|CEREAL|TIERRA CALMA", r"LABOR|LABRADI"),
    "pastos": (r"PASTO|ERIAL|INCULTO|MONTUOS|MANCHON", r"PASTO|PASTIZAL|ERIAL|MATORRAL|MONTE"),
    "frutal": (r"FRUTAL|HIGUER", r"FRUTAL|HIGUER"),
    "citricos": (r"CITRIC|NARANJ|LIMON", r"AGRIOS|CITRIC|NARANJ|LIMON"),
    "arbolado": (r"PINAR|ENCINA|ALCORNO|EUCALIPT", r"PINAR|ENCIN|ALCORNO|EUCALIPT|MADERABLE"),
    "invernadero": (r"INVERNADERO", r"INVERNADERO"),
}
_REGIME = {"secano", "regadio"}
_BUILT = re.compile(
    r"\b(VIVIENDAS?|CASAS?|CASERIA|EDIFICIOS?|EDIFICACION(?:ES)?|NAVES?|ALMACEN|CHALET|"
    r"CONSTRUID[AO]S?|CONSTRUCCION(?:ES)?)\b"
)
# Palabras que no distinguen un paraje de otro.
_COMMON = {
    "PAGO", "SITIO", "PARAJE", "CAMINO", "CORTIJO", "CTJO", "CMNO", "PARTIDO", "LUGAR", "FINCA",
    "TERMINO", "TIERRA", "POLIGONO", "PARCELA", "DISEMINADO", "DISEMINADOS", "CARRETERA", "CALLE",
    "ARROYO", "CERRO", "LOMA", "HUERTA", "HACIENDA", "DEHESA", "MOLINO", "FUENTE", "VENTA", "CASA",
    "CASAS", "LLANO", "LLANOS", "ALTO", "BAJO", "NORTE", "ESTE", "OESTE", "PERSONA",
    "ESPAÑA", "ANDALUCIA",  # hay parajes que se llaman así, y casi todo anuncio las nombra
}  # fmt: skip
# Cultivos y usos que también son nombre de paraje («EL OLIVAR»): véase ``name_level``.
_LAND_USE = {
    "OLIVAR", "OLIVARES", "OLIVO", "OLIVOS", "SECANO", "REGADIO", "LABOR", "ALMENDRAL",
    "ALMENDROS", "VIÑA", "VIÑAS", "VIÑEDO", "PINAR", "PINARES", "ENCINAR", "ENCINAS", "MONTE",
    "PASTOS", "ERIAL", "NARANJOS", "NARANJAL", "FRUTALES", "MATORRAL", "CAMPO", "RUSTICA",
}  # fmt: skip
# «paraje El Olivar», «sitio de la Viña»: la palabra que sigue es un lugar, no un cultivo.
_SAID_PLACE = re.compile(
    r"\b(?:PARAJE|SITIO|PAGO|PARTIDO|PARTIDA|LUGAR|(?:LLAMAD|DENOMINAD|CONOCID|NOMBRAD)[OA])S?"
    r"(?:\s+\w{1,4}){0,3}\s+(\w{4,})"
)
# Lo que no distingue un camino o arroyo de otro (ni su tipo ni «sin nombre»).
_WAY_COMMON = {
    "BARRANCO", "RAMBLA", "ACEQUIA", "CANAL", "VEREDA", "CORDEL", "COLADA", "PADRON", "REALENGA",
    "SERVIDUMBRE", "SERVICIO", "FINCAS", "VARIOS", "PUBLICO", "PUBLICA", "COMUNICACION", "VIAS",
    "AUTOVIA", "AUTOPISTA", "FERROCARRIL", "DESAGUE", "AGUA", "VECINAL", "LOCAL", "REAL",
}  # fmt: skip


@dataclass
class Hints:
    """Pistas añadidas a las del texto, ya comprobadas (véase ``agents.clues``).

    ``ways`` y ``places`` son nombres oficiales del Catastro en ese municipio.
    """

    ways: set[str] = field(default_factory=set)  # caminos, carreteras o arroyos lindantes
    places: set[str] = field(default_factory=set)  # parajes donde está la finca
    near: list[str] = field(default_factory=list)  # otros lugares: se buscan en los nomenclátores
    direct: list[tuple[str, str, bool]] = field(default_factory=list)
    refs: list[str] = field(default_factory=list)  # impresas en una foto
    plans: list[signals.PlanNumbers] = field(default_factory=list)  # números leídos en los planos
    weak: list[str] = field(default_factory=list)  # como ``refs``, sin control (``ocr.Printed``)

    def __bool__(self) -> bool:
        return any(vars(self).values())


@dataclass
class Clues:
    """Lo que las reglas leen de un anuncio para localizar su parcela."""

    toponyms: list[str]
    words: set[str]
    area_m2: float | None
    direct: list[tuple[str, str, bool]]  # (polígono, parcela, explícito)
    refs: list[str]
    borders_public: bool
    crops: set[str]
    built: bool
    hints: Hints = field(default_factory=Hints)
    areas: list[float] = field(default_factory=list)  # todas las superficies del texto
    signals: signals.Signals = field(default_factory=signals.Signals)  # punto y planos
    said: set[str] = field(default_factory=set)  # palabras que el texto da como lugar
    beside: list[tuple[str, str]] = field(default_factory=list)  # (polígono, parcela) linderas
    split: dict[str, float] = field(default_factory=dict)  # qué parte ocupa cada cultivo
    elsewhere: str = ""  # por qué el propio anuncio sitúa la finca en otro municipio
    sealed: set[str] = field(default_factory=set)  # de ``refs``, las que llevan su control


def read_clues(text: str, municipality: str = "", area_m2: float | None = None) -> Clues:
    up = plain(text)
    muni = set(plain(municipality).split())
    area_m2 = area_m2 or surface_m2_from_text(text)
    return Clues(
        toponyms=toponyms_from_text(text),
        words={w for w in up.split() if len(w) >= 3 and w not in muni},
        # La del anuncio manda: el texto puede hablar de la caseta o de lo edificable.
        area_m2=area_m2,
        direct=polygon_parcel_from_text(text),
        refs=refs_from_text(text),
        sealed=sealed_refs_from_text(text),
        borders_public=any(x["tipo"] in PUBLIC_TYPES for x in linderos_from_text(text)),
        crops={k for k, (rx, _) in _CROPS.items() if re.search(rx, _enye(up))},
        built=bool(_BUILT.search(up)),
        said=set(_SAID_PLACE.findall(up)),
        beside=neighbours_from_text(text),
        split=crop_split(text, area_m2),
        areas=areas_from_text(text),
        signals=signals.Signals(polygons=polygons_from_text(text)),
    )


def crop_split(text: str, area_m2: float | None) -> dict[str, float]:
    """Qué parte de la finca ocupa cada cultivo, si el texto la reparte entera.

    «Cuatro hectáreas, de las que 2 son de labor, 1 de frutales y el resto olivar» →
    ``{"labor": 0.5, "frutal": 0.25, "olivar": 0.25}``. ``{}`` si no cuadra con el total.
    """
    out: dict[str, float] = {}
    rest = []
    for area, kind in parts_from_text(text) if area_m2 else []:
        said = [c for c, (rx, _) in _CROPS.items() if re.search(rx, _enye(plain(kind)))]
        named = [c for c in said if c not in _REGIME]
        if len(named) != 1:
            continue  # la casa, el total de la finca, «de regadío» a secas…
        if area is None:
            rest += named
        else:
            out[named[0]] = out.get(named[0], 0.0) + area / area_m2
    left = 1.0 - sum(out.values())
    if len(rest) == 1 and rest[0] not in out and left > SPLIT_TOLERANCE:
        out[rest[0]], left = left, 0.0
    return out if not rest[1:] and abs(left) <= SPLIT_TOLERANCE else {}


def _enye(s: str) -> str:
    return s.replace("Ñ", "N")


def placed_elsewhere(muni: Municipality, clues: Clues) -> str:
    """Por qué el propio anuncio sitúa la finca fuera de ``muni``, o "" si no lo hace.

    Con el municipio mal puesto siempre hay alguna parcela que se parece, y «polígono 6,
    parcela 12» existe en casi todos. Si el anuncio trae entera la referencia de una parcela
    de aquí, el municipio es seguro. Del municipio que nombra el texto se ocupa
    :func:`.geo.municipios.municipios_del_texto`.
    """
    if any(r in muni.parcels for r in clues.refs) or not signals.outside(muni, clues.signals):
        return ""
    return "el punto que da cae fuera del municipio"


# ── Anclas ───────────────────────────────────────────────────────────


def public_names(toponyms: list[str], text: str) -> list[str]:
    """Los topónimos que siguen en ``text`` una vez anonimizado: los demás pueden ser personas."""
    shown = " ".join(redact(text).split())
    return [name for name in toponyms if redact(name) in shown]


def find_anchors(
    cfg,
    toponyms,
    municipality,
    province,
    muni: Municipality | None,
    use_osm: bool = True,
    near: list[str] | None = None,
) -> dict[str, list]:
    """Puntos de partida por fuente: ``{"nga": [(lat, lon, nombre)], "osm": [...]}``.

    Solo cuentan los que caen dentro del municipio (hay parcelas suyas a < 300 m).
    ``near``: nombres que añade el agente; las coordenadas las busca siempre el código.
    No se envía ninguno con datos personales o con marcas de anonimizado.
    """
    out: dict[str, list] = {"nga": [], "osm": []}
    names = [*toponyms[:6], *(near or [])[:4]]
    for name in (n for n in names if not {"[", "]"} & set(redact(n))):
        for h in nga_search(cfg, name, municipality):
            out["nga"].append((h["lat"], h["lon"], h["nombre"]))
        if use_osm:
            q = ", ".join(x for x in (name, municipality, province, "España") if x)
            for h in nominatim_candidates(cfg, q, limit=5):
                out["osm"].append((h["lat"], h["lon"], h["nombre"][:60]))
    for src, pts in out.items():
        seen, keep = [], []
        for lat, lon, nombre in pts:
            if muni is not None and not muni.near(lat, lon, 300):
                continue  # fuera del municipio (p. ej. otro pueblo con ese nombre)
            if any(haversine_km(lat, lon, a, b) < 0.1 for a, b in seen):
                continue
            seen.append((lat, lon))
            keep.append((lat, lon, nombre))
        out[src] = keep[:15]
    return out


# ── Niveles de cada prueba ───────────────────────────────────────────


def area_level(area: float | None, text_area: float | None) -> str | None:
    if not area or not text_area:
        return None
    r = abs(math.log(area / text_area))
    for lim, level in zip((0.002, 0.02, 0.10, 0.25, 0.50), LEVELS["superficie"], strict=False):
        if r <= lim:
            return level
    return ">50%"


def same_to_the_metre(area: float | None, text_area: float | None) -> bool:
    """¿Es la superficie del anuncio, metro a metro, la del Catastro? Una redonda no cuenta."""
    said = round(text_area or 0)
    return bool(area) and said % 100 != 0 and round(area) == said


def _same_ratio(text_area: float) -> float:
    """Cuánto pesa que coincida al metro, además de lo que ya pesa el nivel «igual».

    En ese nivel caben ``0,004 · superficie`` metros distintos: por azar se acierta uno.
    De las fincas cuya parcela está en él, coinciden al metro tres de diez en las subastas
    (donde la superficie es la del Registro) y casi todas en los portales: se usa la menor.
    """
    return max(1.0, 0.3 * 0.004 * text_area)


def distance_level(dist_m: float | None) -> str | None:
    if dist_m is None:
        return None
    for lim, level in zip((250, 500, 1000, 2000), LEVELS["distancia"], strict=False):
        if dist_m <= lim:
            return level
    return ">2000"


@lru_cache(maxsize=200_000)  # los mismos nombres se repiten en miles de parcelas
def _same_word(a: str, b: str) -> bool:
    """Iguales salvo una errata: «ZORILLO» = «ZORRILLO», «PRADO» = «PRADOS»."""
    if a == b:
        return True
    if min(len(a), len(b)) < 5 or abs(len(a) - len(b)) > 1:
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.88


def name_level(names: list[str], words: set[str], said: set[str] = frozenset()) -> str:
    """¿Está en el texto alguno de los nombres que el Catastro da a la parcela?

    «Terreno de olivar» no nombra el paraje EL OLIVAR: un nombre hecho solo de cultivos
    no pasa de «parte» si el texto no lo da como lugar (``said``).
    """
    best = "sin_nombre"
    order = ("sin_nombre", "nada", "parte", "todo")
    for name in names:
        toks = [w for w in plain(name).split() if len(w) >= 3 and not w.isdigit()]
        strong = [w for w in toks if len(w) >= 4 and w not in _COMMON]
        toks = strong or [w for w in toks if len(w) >= 4]
        if not toks:
            continue
        hits = sum(any(_same_word(t, w) for w in words) for t in toks)
        level = "todo" if hits == len(toks) else "parte" if hits else "nada"
        if level == "todo" and (not strong or _LAND_USE.issuperset(toks) and not said & set(toks)):
            level = "parte"  # «CAMINO» a secas no identifica nada
        if order.index(level) > order.index(best):
            best = level
    return best


def way_named(names: list[str], words: set[str]) -> bool:
    """¿Nombra el texto este camino, carretera o arroyo del Catastro?"""
    for name in names:
        toks = [w for w in plain(name).split() if len(w) >= 4 and not w.isdigit()]
        strong = [w for w in toks if w not in _COMMON and w not in _WAY_COMMON]
        if strong and all(any(_same_word(t, w) for w in words) for t in strong):
            return True
    return False


def crop_level(official: list[str], crops: set[str]) -> str | None:
    if not crops:
        return None
    if not official:
        return "sin_dato"
    up = _enye(plain(" ".join(official)))
    if any(re.search(_CROPS[c][1], up) for c in crops):
        return "si"
    # «ALMENDROS» a secas ni confirma ni desmiente que sea de secano.
    if crops <= _REGIME and not any(re.search(_CROPS[c][1], up) for c in _REGIME):
        return "sin_dato"
    return "no"


def borders_public_domain(muni: Municipality, ref: str) -> bool:
    return any(n["tipo"] == "dominio_publico" for n in muni.neighbours(ref))


# ── Construcción de la ficha (no usa etiquetas ni pesos) ─────────────


@dataclass
class Candidate:
    ref: str
    area_m2: float
    dist_m: float | None = None
    direct: str = ""  # quién la nombra: una clave de ``_DIRECT``, o "" si nadie
    levels: dict[str, str] = field(default_factory=dict)
    names: list[str] = field(default_factory=list)


@dataclass
class Dossier:
    """Candidatas de un anuncio con sus pruebas, y el municipio con el que se comparan."""

    status: str  # "ok" | "sin_municipio" | "sin_pistas"
    candidates: list[Candidate] = field(default_factory=list)
    zone: int = 0  # parcelas del municipio (sin dominio público)
    zone_counts: dict[str, dict[str, int]] = field(default_factory=dict)
    # Combinaciones de niveles de las parcelas no preseleccionadas: su
    # probabilidad también cuenta en el reparto.
    rest: list[tuple[list, int]] = field(default_factory=list)
    anchors: int = 0
    features: list[str] = field(default_factory=lambda: list(ZONE_FEATURES))  # orden de ``rest``
    text_area: float | None = None
    plan_group: list[str] = field(default_factory=list)  # las que señalan juntas los planos
    enclosed: list[str] = field(default_factory=list)  # las que encierran los linderos citados
    same_area: list[str] = field(default_factory=list)  # miden lo mismo al metro, y no por azar
    same_split: list[str] = field(default_factory=list)  # la que tiene el mismo reparto de cultivos
    sealed: list[str] = field(default_factory=list)  # citadas con sus letras de control
    unfound: bool = False  # el texto cita polígono y parcela, y ninguna existe en el municipio
    by_number: list[str] = field(default_factory=list)  # citadas sin su referencia
    elsewhere: str = ""  # como en ``Clues``

    @property
    def from_cat(self) -> bool:
        """¿Se han mirado las fichas de todo el municipio (hay CAT)?"""
        return bool(self.zone_counts.keys() & set(CAT_FEATURES))

    def to_dict(self) -> dict:
        return asdict(self)


def _zone_levels(p, dist: float | None, clues: Clues) -> dict[str, str]:
    raw = {
        "superficie": area_level(p.area_m2, clues.area_m2),
        "distancia": distance_level(dist),
        "clase": "rustica" if re.match(r"^\d{5}[A-Z]\d{8}$", p.ref) else "urbana",
    }
    return {k: v for k, v in raw.items() if v}


def _direct_refs(muni: Municipality, clues: Clues) -> dict[str, str]:
    """Parcelas que el anuncio nombra por su referencia o su polígono y parcela."""
    out = {r: "explicita" for r in clues.refs if r in muni.parcels}
    for r in clues.hints.refs:  # leída en una foto: puede ser la de otra finca
        if r in muni.parcels:
            out.setdefault(r, "impresa")
    for pol, par, explicit in clues.direct + clues.hints.direct:
        tail = f"{int(pol):03d}{int(par):05d}"
        for ref in muni.parcels:
            if ref[6:] == tail and ref[5].isalpha() and ref[:5].isdigit():
                out.setdefault(ref, "explicita" if explicit else "implicita")
    if not out and clues.hints.weak:  # puede tener una cifra mal: solo a falta de otra cosa
        out = {
            r: "debil"
            for r in muni.parcels
            if r[5].isalpha() and r.endswith(tuple(clues.hints.weak))
        }
    return out


def way_neighbours(muni: Municipality, cat: dict[str, dict], clues: Clues) -> set[str] | None:
    """Parcelas que tocan un camino, carretera o arroyo nombrado; None si no hay ninguno."""
    named = [
        ref
        for ref, d in cat.items()
        if ref in muni.parcels
        and is_public_domain(ref)
        and (
            way_named(d["names"], clues.words) or clues.hints.ways & {plain(n) for n in d["names"]}
        )
    ]
    if not named:
        return None
    return {near for ref in named for near in muni.touching(ref)}


def enclosed_by(muni: Municipality, clues: Clues) -> list[str]:
    """La parcela, o las dos, que tocan todas las linderas que cita el texto y miden lo suyo.

    Los registros describen muchas fincas por las parcelas de alrededor. Hacen falta tres
    para señalar una y cuatro para dos; si encaja más de una solución, ``[]``.
    """
    tails = {f"{int(pol):03d}{int(par):05d}" for pol, par in clues.beside}
    beside = {r for r in muni.parcels if r[5].isalpha() and r[6:] in tails}
    if len(beside) < 3 or not clues.area_m2:
        return []
    touches: dict[str, set[str]] = {}
    for near in beside:
        for ref in muni.touching(near) - beside:
            if not is_public_domain(ref):
                touches.setdefault(ref, set()).add(near)

    def fits(*refs) -> bool:
        total = sum(muni.parcels[r].area_m2 for r in refs)
        return set().union(*(touches[r] for r in refs)) == beside and (
            abs(total - clues.area_m2) <= GROUP_TOLERANCE * clues.area_m2
        )

    found = [[r] for r in touches if fits(r)]
    if len(beside) >= 4:
        several = [r for r, near in touches.items() if 2 <= len(near) < len(beside)]
        found += [list(pair) for pair in combinations(several, 2) if fits(*pair)]
    if len(found) != 1:
        return []
    return sorted(found[0], key=lambda r: (-muni.parcels[r].area_m2, r))


def same_split(muni: Municipality, cat: dict[str, dict] | None, clues: Clues) -> list[str]:
    """La única parcela que mide lo anunciado y se reparte entre los mismos cultivos.

    En el CAT, de cada cien parcelas con tres cultivos, menos de dos tienen en su municipio
    otra de tamaño parecido (±10 %) y el mismo reparto. Con dos cultivos son 27: no basta.
    """
    if not cat or not clues.area_m2 or len(clues.split) < SPLIT_CROPS:
        return []

    def fits(ref: str) -> bool:
        crops = cat.get(ref, {}).get("crop_areas") or {}
        total = sum(crops.values())
        for crop, share in clues.split.items():
            rx = _CROPS[crop][1]
            own = sum(a for name, a in crops.items() if re.search(rx, _enye(plain(name))))
            if not total or abs(own / total - share) > SPLIT_TOLERANCE:
                return False
        return True

    found = [
        p
        for p in muni.parcels.values()
        if area_level(p.area_m2, clues.area_m2) in ("igual", "<=2%", "<=10%")
        and not is_public_domain(p.ref)
        and fits(p.ref)
    ]
    if len(found) != 1:
        return []
    if clues.signals.point and clues.signals.point_kind:
        spot = to_utm(*clues.signals.point, muni.zone)
        if math.dist((found[0].x, found[0].y), spot) > POINT_REACH:
            return []
    return [found[0].ref]


PLACE_REACH = 2000.0


def place_distances(muni: Municipality, cat: dict[str, dict], levels_of) -> dict[str, float] | None:
    """Metros de cada parcela a la más cercana con el paraje del texto.

    ``0`` si lo lleva ella; las que quedan a más de ``PLACE_REACH`` no salen. None
    si ninguna parcela del municipio lleva un nombre que esté en el texto.
    """
    named = {
        ref
        for ref in cat
        if ref in muni.parcels
        and not is_public_domain(ref)
        and levels_of(ref).get("nombre") == "todo"
    }
    if not named:
        return None
    # Centros de casillas de 100 m, agrupados en celdas del alcance máximo.
    spots = {(round(muni.parcels[r].x / 100), round(muni.parcels[r].y / 100)) for r in named}
    cells: dict[tuple[int, int], list] = {}
    for a, b in spots:
        x, y = a * 100.0, b * 100.0
        cells.setdefault((int(x // PLACE_REACH), int(y // PLACE_REACH)), []).append((x, y))
    out = dict.fromkeys(named, 0.0)
    for ref, p in muni.parcels.items():
        if ref in out:
            continue
        i, j = int(p.x // PLACE_REACH), int(p.y // PLACE_REACH)
        near = [
            math.hypot(p.x - x, p.y - y)
            for di in (-1, 0, 1)
            for dj in (-1, 0, 1)
            for x, y in cells.get((i + di, j + dj), ())
        ]
        if near and min(near) <= PLACE_REACH:
            out[ref] = min(near)
    return out


def place_level(dist_m: float | None) -> str:
    if dist_m is None:
        return ">2000"
    if dist_m == 0:
        return "dentro"
    return "<=250" if dist_m <= 250 else "<=1000" if dist_m <= 1000 else "<=2000"


def cat_levels(cat: dict[str, dict], clues: Clues):
    """Función ``ref → pruebas`` de la ficha del CAT, sin repetir cálculos iguales."""
    memo: dict[tuple, dict[str, str]] = {}

    def levels(ref: str) -> dict[str, str]:
        det = cat.get(ref)
        if not det:
            return {}
        key = (tuple(det["names"]), tuple(det["crops"]), bool(det["buildings"]))
        if key not in memo:
            memo[key] = _detail_levels(det, clues)
        return memo[key]

    return levels


# Con el CAT, la preselección ya puede puntuar todas las pruebas. Son valores
# redondos puestos a mano, no los ajustados: quién entra en la lista no depende
# de las etiquetas, y quién gana lo deciden después los pesos.
_PRESELECT = {
    "superficie": {"igual": 0.15, "<=2%": 0.25, "<=10%": 0.25, "<=25%": 0.15, "<=50%": 0.1},
    "distancia": {"<=250": 0.25, "<=500": 0.25, "<=1000": 0.2, "<=2000": 0.15},
    "clase": {"rustica": 0.85, "urbana": 0.15},
    "paraje": {"dentro": 0.5, "<=250": 0.15, "<=1000": 0.15, "<=2000": 0.1},
    "vecino": {"si": 0.25, "no": 0.75},
    "cultivo": {"si": 0.7, "no": 0.15, "sin_dato": 0.15},
    "construida_si": {"si": 0.5, "no": 0.5},
    "construida_no": {"si": 0.2, "no": 0.8},
    **signals.WEIGHTS_M,
}


def _preselect_key(p, dist: float | None, clues: Clues, levels: dict[str, str], counts, memo: dict):
    """Orden de preselección con el CAT: lo raro que es en ese municipio lo que cumple."""
    key = tuple(levels.items())
    if key not in memo:
        memo[key] = -sum(
            math.log(
                _PRESELECT[f].get(lv, 0.1) * (sum(counts[f].values()) + 2) / (counts[f][lv] + 1)
            )
            for f, lv in key
        )
    r = abs(math.log(p.area_m2 / clues.area_m2)) if clues.area_m2 and p.area_m2 else 0.0
    return (memo[key], r / 0.10 + min(dist or 0.0, 2500.0) / 500.0, p.ref)


def _pointed_at(pool, levels: dict, counts: dict, features: list[str], n: int = 12) -> list:
    """Las parcelas que mejor encajan con el punto y los planos del anuncio."""
    memo: dict[tuple, float] = {}

    def ratio(p) -> float:
        key = tuple(levels[p.ref][f] for f in features)
        if key not in memo:
            memo[key] = math.prod(
                signals.WEIGHTS_M[f][lv] * (len(pool) + 2) / (counts[f][lv] + 1)
                for f, lv in zip(features, key, strict=True)
            )
        return memo[key]

    return [p for p in heapq.nlargest(n, pool, key=lambda p: (ratio(p), p.ref)) if ratio(p) > 5]


def _rank_key(p, dist: float | None, clues: Clues):
    """Orden de preselección sin el CAT: superficie parecida y cerca.

    Diez puntos de superficie valen lo que 500 m. Una superficie idéntica
    compensa estar lejos.
    """
    r = abs(math.log(p.area_m2 / clues.area_m2)) if clues.area_m2 and p.area_m2 else 0.0
    level = area_level(p.area_m2, clues.area_m2)
    urban = 0 if re.match(r"^\d{5}[A-Z]", p.ref) else 1
    score = r / 0.10 + min(dist or 0.0, 2500.0) / 500.0 - (5.0 if level == "igual" else 0.0)
    return (level == ">50%", urban, score, p.ref)


def distances(muni: Municipality, anchors: dict[str, list]) -> dict[str, float]:
    """Metros de cada parcela del municipio al ancla más cercana."""
    pts = [to_utm(lat, lon, muni.zone) for lat, lon, _ in anchors["nga"] + anchors["osm"]]
    if not pts:
        return {}
    return {
        ref: min(math.hypot(p.x - x, p.y - y) for x, y in pts) for ref, p in muni.parcels.items()
    }


def parcel_levels(clues: Clues, muni: Municipality, anchors: dict[str, list],
                  cat: dict[str, dict] | None = None):  # fmt: skip
    """``(distancias, función ref → pruebas)`` válidas para cualquier parcela del municipio."""
    dist = distances(muni, anchors)
    near_way = way_neighbours(muni, cat, clues) if cat else None
    from_cat = cat_levels(cat, clues) if cat else (lambda ref: {})
    place = place_distances(muni, cat, from_cat) if cat else None
    of_listing = signals.signal_levels(muni, clues.signals) if clues.signals else (lambda ref: {})

    def levels(ref: str) -> dict[str, str]:
        out = {**_zone_levels(muni.parcels[ref], dist.get(ref), clues), **from_cat(ref)}
        out.pop("nombre", None)  # con el CAT, esa pista ya es la distancia al paraje
        if place is not None:
            out["paraje"] = place_level(place.get(ref))
        if near_way is not None:
            out["vecino"] = "si" if ref in near_way else "no"
        return {**out, **of_listing(ref)}

    return dist, levels


def shortlist(clues: Clues, muni: Municipality, anchors: dict[str, list], *,
              size: int = SHORTLIST, cat: dict[str, dict] | None = None,
              known: tuple | None = None) -> Dossier:  # fmt: skip
    """Preselección en todo el municipio y pruebas geométricas (sin red).

    ``cat``: fichas del municipio entero, si se tiene la descarga CAT.
    ``known``: lo que devolvió :func:`parcel_levels`, para no calcularlo dos veces.
    """
    n_anchors = len(anchors["nga"]) + len(anchors["osm"])
    direct = _direct_refs(muni, clues)
    dist, levels_of = known or parcel_levels(clues, muni, anchors, cat)
    pool = [p for p in muni.parcels.values() if not is_public_domain(p.ref)]
    counts: dict[str, Counter] = {}
    levels: dict[str, dict] = {}
    for p in pool:
        levels[p.ref] = levels_of(p.ref)
        for f, lv in levels[p.ref].items():
            counts.setdefault(f, Counter())[lv] += 1
    from_listing = [f for f in signals.FEATURES if f in counts]
    placed = (
        n_anchors
        or from_listing
        or any(counts.get(f, {}).get(lv) for f, lv in (("vecino", "si"), ("paraje", "dentro")))
    )
    if not placed and not direct and not clues.area_m2:
        return Dossier("sin_pistas")
    ranked = []
    if placed or clues.area_m2:
        size = size if placed else min(size, SHORTLIST_NO_ANCHOR)
        memo: dict = {}

        def order(p):
            if cat:
                return _preselect_key(p, dist.get(p.ref), clues, levels[p.ref], counts, memo)
            return _rank_key(p, dist.get(p.ref), clues)

        ranked = heapq.nsmallest(size, pool, key=order)
        if from_listing:  # las que señalan el punto y los planos entran aunque no encaje lo demás
            ranked += _pointed_at(pool, levels, counts, from_listing)
    group = signals.plan_group(muni, clues.signals, clues.area_m2, GROUP_TOLERANCE)
    inside = [] if "explicita" in direct.values() else enclosed_by(muni, clues)
    spot = clues.signals.point if clues.signals.point_kind else None
    same = []
    if not direct:
        # Sin portal, el área leída puede ser la de la casa, la matriz o la finca de al lado:
        # el total solo cuenta si es la única superficie del texto.
        alone = [round(a) for a in clues.areas] == [round(clues.area_m2 or 0)]
        given = clues.signals.polygons
        named = {ref for ref, lv in levels.items() if lv.get("paraje") == "dentro"}
        same = same_areas(
            muni, clues.area_m2, clues.areas, point=spot, polygons=given, cat=cat, named=named
        )
        same = same if spot or alone or len(same) > 1 else []
    split = [] if direct else same_split(muni, cat, clues)
    seen = [ref for ref, level in clues.signals.around.items() if level != "no"]
    chosen = [*direct, *(p.ref for p in ranked), *group, *inside, *same, *split, *seen]
    chosen = list(dict.fromkeys(chosen))
    kept = set(chosen)
    features = [f for f in ZONE_FEATURES + CAT_FEATURES + signals.FEATURES if f in counts]
    rest = Counter(tuple(lv.get(f) for f in features) for r, lv in levels.items() if r not in kept)
    out = Dossier(
        "ok",
        zone=len(pool),
        zone_counts={f: dict(c) for f, c in counts.items() if c},
        rest=[(list(k), n) for k, n in rest.items()],
        anchors=n_anchors,
        features=features,
        text_area=clues.area_m2,
        plan_group=group,
        enclosed=inside,
        same_area=same,
        same_split=split,
        sealed=sorted(clues.sealed & set(direct)),
        unfound=bool(clues.direct or clues.refs)
        and not {"explicita", "implicita"} & set(direct.values()),
        elsewhere=clues.elsewhere,
        by_number=[
            r for r, how in direct.items() if how.endswith("plicita") and r not in clues.refs
        ],
    )
    for ref in chosen:
        p = muni.parcels[ref]
        c = Candidate(ref, p.area_m2, dist.get(ref), direct.get(ref, ""), dict(levels[ref]))
        c.names = list(cat[ref]["names"]) if cat and ref in cat else []
        if same_to_the_metre(p.area_m2, clues.area_m2):
            c.levels["identica"] = "si"
        if clues.borders_public:
            c.levels["linde"] = "si" if borders_public_domain(muni, ref) else "no"
        out.candidates.append(c)
    return out


def _detail_levels(det: dict, clues: Clues) -> dict[str, str]:
    """Pruebas de la ficha de una parcela: nombre, cultivo y construcciones."""
    names = list(det.get("names") or [det.get("paraje", "")])
    out = {"nombre": name_level(names, clues.words, clues.said)}
    if clues.hints.places & {plain(n) for n in names}:
        out["nombre"] = "todo"
    crop = crop_level(det.get("crops") or [], clues.crops)
    if crop:
        out["cultivo"] = crop
    out["construida_si" if clues.built else "construida_no"] = (
        "si" if det.get("buildings") else "no"
    )
    return out


def add_details(c: Candidate, det: dict | None, clues: Clues, from_cat: bool = False) -> None:
    """Pruebas que salen de la ficha del Catastro (nombre, cultivo, construcciones).

    ``from_cat``: el municipio tiene CAT, así que el nombre ya cuenta en ``paraje``.
    """
    if not det:
        return  # sin respuesta del Catastro: la prueba no suma ni resta
    c.names = list(det.get("names") or [det.get("paraje", "")])
    found = _detail_levels(det, clues)
    if from_cat:
        del found["nombre"]
    c.levels.update(found)


def has_details(c: Candidate) -> bool:
    """¿Se ha mirado ya su ficha del Catastro?"""
    return "construida_si" in c.levels or "construida_no" in c.levels


def fetch_details(refs: list[str], cfg: dict, workers: int = 4) -> dict[str, dict | None]:
    """Fichas del Catastro: del CAT local si lo hay; si no, por la web con caché.

    El servicio web tiene un límite de peticiones por hora: pocas a la vez, y lo
    que no conteste queda en None (esa prueba ni suma ni resta).
    """
    out: dict[str, dict | None] = {r: cat_details(r, cfg) for r in refs}
    web = [r for r, d in out.items() if d is None]

    def ask(ref: str) -> tuple[dict | None, int]:
        before = service_failures()
        return cadastral_ref_details(ref, cfg), service_failures() - before

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for ref, (det, failed) in zip(web, ex.map(ask, web), strict=True):
            out[ref] = det
            note_failures(failed)  # la cuenta es por hilo: la de estos, a quien pregunta
    return out


# ── Decisión ─────────────────────────────────────────────────────────


@lru_cache(maxsize=1)
def default_weights() -> dict:
    return json.loads(WEIGHTS_FILE.read_text(encoding="utf-8"))


def _u(counts: dict[str, int], feature: str, level: str, weights: dict) -> float:
    """Frecuencia del nivel en la zona, suavizada con la media de desarrollo."""
    known = LEVELS.get(feature) or signals.LEVELS[feature]
    base = weights["u"].get(feature, {}).get(level, 1 / len(known))
    n = sum(counts.values())
    return (counts.get(level, 0) + 2 * base) / (n + 2)


def _ratio(feature: str, level: str | None, counts: dict, weights: dict) -> float:
    # Que el Catastro no diga el cultivo no es una prueba. En un pueblo donde casi todas lo
    # tienen sería «raro», y pesaría más que la superficie.
    if not level or level == "sin_dato":
        return 1.0
    m = (weights["m"].get(feature) or signals.WEIGHTS_M.get(feature, {})).get(level)
    if m is None:
        return 1.0
    if feature in signals.WEIGHTS_U:
        return m / signals.WEIGHTS_U[feature][level]
    return m / _u(counts.get(feature, {}), feature, level, weights)


def cited_group(dossier: Dossier) -> list[Candidate]:
    """Las parcelas citadas, si se venden juntas: sus superficies suman la del texto.

    Muchos anuncios venden una finca formada por varias parcelas catastrales. De
    mayor a menor; ``[]`` si no hay varias citadas o la suma no cuadra. El margen es mayor
    si están todas con su referencia completa, salvo que una sola ya mida lo anunciado:
    entonces las demás pueden ser otras que también se venden.
    """
    cited = [c for c in dossier.candidates if c.direct == "explicita"]
    if len(cited) < 2 or not dossier.text_area:
        return []

    def fits(area: float, tolerance: float) -> bool:
        return abs(area - dossier.text_area) <= tolerance * dossier.text_area

    sealed = {c.ref for c in cited} <= set(dossier.sealed)
    alone = any(fits(c.area_m2, GROUP_TOLERANCE) for c in cited)
    tolerance = SEALED_TOLERANCE if sealed and not alone else GROUP_TOLERANCE
    if not fits(sum(c.area_m2 for c in cited), tolerance):
        return []
    return sorted(cited, key=lambda c: -c.area_m2)


def _without(dossier: Dossier, feature: str) -> Dossier:
    """La misma ficha sin una de sus pruebas."""
    candidates = [
        replace(c, levels={f: lv for f, lv in c.levels.items() if f != feature})
        for c in dossier.candidates
    ]
    if feature not in dossier.features:  # solo se mira en las candidatas
        return replace(dossier, candidates=candidates)
    i = dossier.features.index(feature)
    return replace(
        dossier,
        candidates=candidates,
        zone_counts={f: n for f, n in dossier.zone_counts.items() if f != feature},
        features=[f for f in dossier.features if f != feature],
        rest=[([*levels[:i], *levels[i + 1 :]], n) for levels, n in dossier.rest],
    )


def decide(dossier: Dossier, weights: dict | None = None, accept_p: float = ACCEPT_P) -> dict:
    """Reparte la probabilidad entre las candidatas y «ninguna», y decide.

    ``status``: ``aceptada``, ``ambigua`` o ``sin_pistas`` / ``sin_municipio``.
    ``ranking``: ``[{ref, p, ratios, …}]`` de mayor a menor probabilidad.
    ``group``: si se acepta un conjunto de parcelas, sus referencias; la mayor va
    primera en ``ranking`` y es la que sitúa la finca. ``group_from`` dice quién las
    señala: ``texto`` (las cita), ``planos`` (:func:`listing_signals.plan_group`) o
    ``linderos`` (:func:`enclosed_by`) o ``superficies`` (:func:`.exact_area.same_areas`);
    en estas dos puede ser una sola, y en ``cultivos`` (:func:`same_split`) siempre lo es.

    ``zona`` ordena, pero no basta para aceptar: el punto aproximado de un portal
    suele salir del mismo paraje que nombra el texto y sería contarlo dos veces. Sí
    basta si además la superficie coincide al metro (:func:`_same_nearby`), que sola
    tampoco basta: en un municipio grande hay otra igual por azar.
    Tampoco se acepta una parcela a la que nieguen a la vez la superficie y el
    punto del anuncio, ni una que el texto no cita si cita otras, existan o no: el punto del
    portal puede caer a más de un kilómetro. Ni una que solo señala una foto si no la
    apoyan la superficie o el punto: puede ser el certificado de la finca de al lado.
    Y ninguna si el anuncio sitúa la finca en otro municipio (:func:`placed_elsewhere`), ni
    la que solo cita por su número si nada más la sitúa ahí (:func:`.listing_signals.unplaced`).
    """
    if dossier.status != "ok" or not dossier.candidates:
        return {"status": dossier.status, "ranking": [], "p_none": 1.0}
    w = weights or default_weights()
    counts = dict(dossier.zone_counts)
    for f in LEVELS:
        if f not in counts:
            counts[f] = Counter(c.levels[f] for c in dossier.candidates if f in c.levels)

    # Reparto previo: lo que el texto cita, el resto del municipio y «ninguna».
    cited = [c for c in dossier.candidates if c.direct]
    explicit = any(c.direct == "explicita" for c in cited)
    p_cited = 0.0
    if cited and all(c.direct == "debil" for c in cited):
        p_cited = WEAK_PRIOR
    elif cited:
        p_cited = w["prior"]["explicita" if explicit else "implicita"]
    p_zone = (1 - p_cited) * w["prior"]["municipio"]
    p_none = 1 - p_cited - p_zone

    rows, total = [], p_none
    for c in dossier.candidates:
        prior = (p_cited / len(cited) if c.direct else 0.0) + p_zone / dossier.zone
        ratios = {f: _ratio(f, lv, counts, w) for f, lv in c.levels.items() if f != "identica"}
        if "identica" in c.levels:
            ratios["identica"] = _same_ratio(dossier.text_area)
        mass = prior * math.prod(ratios.values())
        total += mass
        rows.append((mass, c, ratios))
    for levels, n in dossier.rest:
        r = math.prod(
            _ratio(f, lv, counts, w) for f, lv in zip(dossier.features, levels, strict=True)
        )
        total += n * p_zone / dossier.zone * r
    rows.sort(key=lambda t: -t[0])
    ranking = [
        {
            "ref": c.ref,
            "p": round(mass / total, 4),
            "area_m2": c.area_m2,
            "dist_m": None if c.dist_m is None else round(c.dist_m),
            "direct": c.direct,
            "names": c.names,
            "levels": c.levels,
            "ratios": {k: round(v, 2) for k, v in ratios.items()},
            "unplaced": c.ref in dossier.by_number and signals.unplaced(c.levels),
        }
        for mass, c, ratios in rows
    ]
    out = {"status": "ambigua", "ranking": ranking, "p_none": round(p_none / total, 4)}
    if dossier.elsewhere:
        return {**out, "elsewhere": dossier.elsewhere}
    group = cited_group(dossier)
    sure = ranking[0]["p"] >= accept_p and not ranking[0]["unplaced"]
    top = ranking[0]["levels"]
    if sure and not _same_nearby(top) and ("zona" in top or "identica" in top):
        alone = decide(_without(_without(dossier, "zona"), "identica"), w, accept_p)
        sure = alone["ranking"][0]["ref"] == ranking[0]["ref"] and (
            alone["ranking"][0]["p"] >= accept_p
        )
    if sure and ranking[0]["direct"] != "explicita":
        sure = not explicit and not signals.contradicted(ranking[0]["levels"])
    if sure and not ranking[0]["direct"]:
        sure = _measured(ranking[0]["levels"]) and not dossier.unfound
    if sure and ranking[0]["direct"] in PRINTED and not signals.backed(ranking[0]["levels"]):
        unread = [replace(c, direct="") if c.direct in PRINTED else c for c in dossier.candidates]
        alone = decide(replace(dossier, candidates=unread), w, accept_p)  # ¿y sin la foto?
        sure = alone["status"] == "aceptada" and alone["ranking"][0]["ref"] == ranking[0]["ref"]
    refs, source = [c.ref for c in group], "texto"
    if sure and group:  # citadas todas: la finca es el conjunto si mide más parecido
        said, total = dossier.text_area, sum(c.area_m2 for c in group)
        sure = abs(ranking[0]["area_m2"] - said) <= abs(total - said)
    if not refs and _plans_agree(dossier, ranking[0]["ref"] if sure else ""):
        refs, source, sure = dossier.plan_group, "planos", False
    if not refs and dossier.enclosed and not explicit:
        if sure and ranking[0]["ref"] not in dossier.enclosed:
            return out  # los linderos dicen una parcela y lo demás otra
        refs, source, sure = dossier.enclosed, "linderos", False
    if not refs and dossier.same_area and not explicit and not dossier.unfound:
        if sure and ranking[0]["ref"] not in dossier.same_area:
            return out  # la superficie dice una parcela y lo demás otra
        if not sure or len(dossier.same_area) > 1:
            refs, source, sure = dossier.same_area, "superficies", False
    if dossier.same_split and not explicit and not dossier.unfound:
        if not sure and not refs:
            refs, source = dossier.same_split, "cultivos"
        if dossier.same_split[0] not in (refs or [ranking[0]["ref"]]):
            return out  # los cultivos dicen una parcela y lo demás otra
    if sure:
        out["status"] = "aceptada"
    elif refs:
        order = {ref: i for i, ref in enumerate(refs)}
        ranking.sort(key=lambda r: order.get(r["ref"], len(order)))  # estable: el resto, igual
        out.update(status="aceptada", group=refs, group_from=source)
    return out


def _measured(levels: dict[str, str]) -> bool:
    """¿Mide la parcela lo que dice el anuncio (±10 %)? Sin superficie, ¿tiene su punto dentro?

    El paraje, los caminos y el cultivo son los mismos en la finca de al lado: sin una de
    las dos cosas, una parcela que el anuncio no cita no se acepta sola. El punto no suple
    a una superficie distinta (en los portales, el que dicen exacto cae a menudo en otra),
    salvo que un plano enseñe esa parcela: puede ser una de un lote. Ni señala una casa.
    """
    if levels.get("superficie") in ("igual", "<=2%", "<=10%"):
        return True
    if levels.get("punto") != "dentro" or levels.get("clase") == "urbana":
        return False
    return "superficie" not in levels or levels.get("forma") in (">=0.90", ">=0.85")


def _same_nearby(levels: dict[str, str]) -> bool:
    """¿Mide lo mismo al metro y está a menos de 1 km del punto aproximado del portal?

    Son dos pruebas independientes: aquí el punto no repite lo que ya dice el paraje.
    """
    return levels.get("identica") == "si" and levels.get("zona") == "<=1000"


def _plans_agree(dossier: Dossier, single: str) -> bool:
    """¿Vale el grupo que señalan los planos? No, si deja fuera lo que ya se sabía.

    Es decir, una parcela que cita el texto o ``single``, la que se aceptaría sola.
    """
    known = {c.ref for c in dossier.candidates if c.direct == "explicita"} | {single} - {""}
    return bool(dossier.plan_group) and known <= set(dossier.plan_group)


_DIRECT = {
    "explicita": "el texto da su polígono y parcela o su referencia",
    "implicita": "el texto da su polígono y parcela o su referencia",
    "impresa": "una foto del anuncio lleva impresa su referencia",
    "debil": "una foto del anuncio lleva impresos su polígono y parcela",
}
_LABELS = {
    "superficie": "superficie {area} ({level} de diferencia con la del texto)",
    "identica": "la superficie del anuncio es la suya al metro",
    "distancia": "a {dist} m de un topónimo del texto",
    "paraje": "{near} del paraje que nombra el texto",
    "nombre": "nombre del Catastro en el texto ({names})",
    "vecino": "toca el camino, carretera o arroyo que nombra el texto",
    "linde": "linda con un camino, carretera o arroyo, como dice el texto",
    "cultivo": "mismo cultivo que el texto",
    "construida_si": "tiene construcciones, como dice el texto",
    "construida_no": "sin construcciones, como el texto",
    "clase": "referencia de formato {level}",
    "punto": "{point} del punto que el anuncio da por exacto",
    "zona": "en la zona que marca el mapa del anuncio",
    "forma": "su forma es la del plano del anuncio (parecido {level})",
    "vecinas": "sus vecinas son las del plano del anuncio (coincidencia {level})",
    "poligono": "es del polígono que da el texto",
    "entorno": "lo que la rodea es lo que se ve en el plano o la captura del anuncio",
}


def explain(row: dict) -> list[str]:
    """Pruebas a favor de una candidata, de más a menos peso."""
    out = [_DIRECT[row["direct"]]] if row["direct"] else []
    for f, r in sorted(row["ratios"].items(), key=lambda t: -t[1]):
        if r >= 1.5:
            txt = _LABELS[f].format(
                level=row["levels"][f].replace("<=", "a menos del ").replace("igual", "casi nada"),
                dist=row["dist_m"],
                near="dentro" if row["levels"][f] == "dentro" else "al lado",
                point="encima" if row["levels"][f] == "dentro" else "cerca",
                names=", ".join(row["names"]),
                area=f"{row['area_m2']:,.0f} m²".replace(",", "."),
            )
            out.append(f"{txt} (×{r:.1f})")
    return out


def locate(text: str, municipality: str, province: str, cfg: dict, *,
           area_m2: float | None = None, weights: dict | None = None,
           use_osm: bool = True, hints: Hints | None = None,
           point: tuple[float, float] | None = None, point_kind: str = "",
           plans: list[str] | None = None,
           photos: list[str] | None = None) -> dict:  # fmt: skip
    """De un anuncio a su parcela, o a las mejores candidatas.

    ``point`` y ``point_kind``: el punto de su mapa y si el portal lo da por exacto
    u oculto. ``plans``: sus planos (URL o ruta). ``photos``: el resto de su galería,
    donde se buscan capturas con la finca marcada. En unos y otras se busca además la
    referencia impresa de un certificado, si el texto no cita ya su parcela.
    """
    vcfg = cfg.get("verifier", {})
    code, town = resolve_municipality(cfg, province, municipality)
    muni = municipality_parcels(cfg, code) if code else None
    if muni is None:
        return decide(Dossier("sin_municipio"))
    clues = read_clues(text, f"{municipality} {town}", area_m2)  # «town»: si era un núcleo
    clues.words -= set(plain(province).split())
    clues.hints = hints or clues.hints
    if "explicita" not in _direct_refs(muni, clues).values():
        seen = printed_refs([*(plans or []), *(photos or [])], cfg)
        refs, weak = [*clues.hints.refs, *seen.refs], [*clues.hints.weak, *seen.weak]
        clues.hints = replace(clues.hints, refs=refs, weak=weak)
    drawings, scenes = read_plans(plans or [], cfg), None
    if vcfg.get("plan_context", True):
        scenes = Scenes(muni, drawings, captures(photos or [], cfg), cfg)
    shapes = scenes.shapes if scenes else [p.shapes for p in drawings]
    said = clues.signals.polygons
    clues.signals = signals.Signals(point, point_kind, shapes, clues.hints.plans, polygons=said)
    if scenes:
        clues.signals.around = scenes.levels()
    clues.elsewhere = placed_elsewhere(muni, clues)
    names = public_names(clues.toponyms, text)
    anchors = find_anchors(cfg, names, town, province, muni, use_osm, clues.hints.near)
    size = int(vcfg.get("shortlist", SHORTLIST))
    dossier = shortlist(clues, muni, anchors, size=size, cat=cat_municipality(cfg, code))
    details = fetch_details([c.ref for c in dossier.candidates if not has_details(c)], cfg)
    for c in dossier.candidates:
        add_details(c, details.get(c.ref), clues, dossier.from_cat)
    accept_p = float(vcfg.get("accept_p", ACCEPT_P))
    out = decide(dossier, weights, accept_p)
    if scenes and scenes.plans and out["ranking"]:
        scenes.look([row["ref"] for row in out["ranking"][:FINALISTS]])
        around = scenes.levels()
        for c in dossier.candidates:
            if c.ref in around:
                c.levels["entorno"] = around[c.ref]
        if around:
            out = decide(dossier, weights, accept_p)
    return out
