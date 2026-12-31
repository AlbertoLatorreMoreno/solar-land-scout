"""Agente de pistas: el modelo propone, el código decide.

La ficha de pruebas (:mod:`solar_agent.evidence`) casa por reglas los nombres
del anuncio con los del Catastro, y las reglas solo ven nombres casi iguales.
«El canal del Pantano» es ACEQUIA PANTANO, y «la vereda de la venta de la
Escalera», VEREDA LA ESCALERA: reconocerlo pide entender el texto, y eso es lo
que hace aquí Claude Code (o leer el plano de una foto).

El agente **no elige parcela ni ve cuál ganaría**, así que no puede arrimar las
pruebas a una candidata. Devuelve pistas, y :func:`check_hints` descarta las que
no se sostienen: la cita tiene que estar literal en el anuncio y el nombre tiene
que existir en el Catastro de ese municipio. Con las que quedan se rehace la
ficha, que acepta, deja ambigua o no responde con las mismas reglas de siempre.

Si el anuncio trae **planos**, además copia los números de parcela que se leen en
ellos. Tampoco ahí decide nada: qué parcela tiene esas vecinas lo busca el código
en la cartografía (:func:`solar_agent.listing_signals.neighbour_scores`).

Lo que lee en una **foto o un plano** pesa como lo que lee el OCR (:mod:`solar_agent.geo.ocr`):
puede ser la finca de al lado, así que por sí solo no basta para aceptar una parcela.
"""

from __future__ import annotations

import difflib
import logging
import re
from dataclasses import replace
from functools import lru_cache

from ..evidence import _COMMON, _WAY_COMMON, Hints
from ..geo.catastro_atom import find_municipality
from ..geo.catastro_cat import official_names
from ..geo.nomenclator import plain
from ..geo.ocr import control_letters
from ..geo.plan_shape import with_color
from ..listing_signals import PlanNumbers
from ..textparse import _without_borders, polygon_parcel_from_text
from . import Listing

log = logging.getLogger(__name__)

MAX_HINTS = 8
MAX_TURNS = 6
WAY_KINDS = ("camino", "agua")
KINDS = ("linda_con", "esta_en", "cerca_de", "poligono_parcela", "referencia")

SYSTEM_PROMPT = """\
Ayudas a localizar una finca rústica en venta en Andalucía. NO tienes que encontrar la \
parcela ni proponer ninguna: tu trabajo es leer el anuncio y decir a qué nombres OFICIALES \
del Catastro corresponden los lugares que cita. Un programa comprobará cada pista y decidirá.

Tipos de pista:
- linda_con: la finca limita con ese camino, carretera, vía, arroyo, río o canal. "nombre" es \
un nombre oficial de tipo camino o agua.
- esta_en: la finca está en ese paraje. "nombre" es un nombre oficial de tipo paraje.
- cerca_de: un lugar que el anuncio usa para situar la finca (cortijo, pago, ermita, \
barriada) y que no está entre los nombres oficiales. "nombre", como saldría en un mapa.
- poligono_parcela: el polígono y la parcela de ESTA finca, como "12/345". No valen los de \
una finca vecina ni un número de finca registral.
- referencia: la referencia catastral de esta finca, leída en una foto.

Reglas:
1. "cita" son de 2 a 12 palabras copiadas LITERALMENTE del anuncio, donde se vea la pista. Si \
sale de una foto, describe lo que se lee y pon origen = "foto".
2. "nombre" se copia tal cual de la lista de nombres oficiales (o de nombres_oficiales).
3. Tiene que ser el MISMO sitio. Valen erratas, nombres cortados y abreviaturas (CN, CNO, \
CMNO, CM = camino; AR, AYO = arroyo; BCO = barranco; CR, CTRA = carretera; CJO, CTJO = \
cortijo; VDA = vereda). Compartir una palabra corriente no basta.
4. No son pistas los registros, notarías, juzgados, domicilios, personas ni el municipio.
5. Mejor ninguna pista que una dudosa: una falsa puede señalar la finca de otra persona.
6. Empieza por la lista del mensaje. Usa nombres_oficiales solo para un nombre concreto del \
anuncio que no veas en ella, pocas veces.

Respuesta final: SOLO un objeto JSON con "pistas", una lista (puede estar vacía) de objetos \
con tipo, nombre, cita y origen ("texto" o "foto")."""

PLANS_PROMPT = """

Este anuncio trae PLANOS. Míralos con fotos_anuncio. Suelen ser capturas del Catastro o de una \
ortofoto con la finca en venta rellena de color o con el borde marcado, y un número impreso \
dentro de cada parcela. Añade al JSON "planos", una lista con un objeto por plano que tenga \
números de parcela legibles:
- poligono: el número de polígono, si se lee (en el visor del Catastro va en morado, como 022); \
si no, "".
- dentro: los números impresos DENTRO de lo resaltado.
- vecinas: los números de las parcelas que TOCAN lo resaltado o quedan justo al otro lado de un \
camino. Da la vuelta completa y no pongas las que quedan más lejos.
Copia solo los números que leas con claridad; mejor uno menos que uno inventado. Las cotas, \
coordenadas, superficies y escalas no son parcelas. Una distribución de vivienda o un croquis sin \
números no se pone. Si un plano muestra la referencia catastral, o su polígono y parcela en \
letra, dilo también como pista con origen "foto"."""

_NUMBERS = {"type": "array", "items": {"type": "string"}}
SCHEMA = {
    "type": "object",
    "properties": {
        "pistas": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "tipo": {"type": "string", "enum": list(KINDS)},
                    "nombre": {"type": "string"},
                    "cita": {"type": "string"},
                    "origen": {"type": "string", "enum": ["texto", "foto"]},
                },
                "required": ["tipo", "nombre", "cita", "origen"],
            },
        }
    },
    "required": ["pistas"],
}
PLANS_SCHEMA = {
    **SCHEMA,
    "properties": {
        **SCHEMA["properties"],
        "planos": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "poligono": {"type": "string"},
                    "dentro": _NUMBERS,
                    "vecinas": _NUMBERS,
                },
                "required": ["poligono", "dentro", "vecinas"],
            },
        },
    },
    "required": ["pistas", "planos"],
}
MAX_NUMBERS = 60  # por plano: más es que ha copiado el mapa entero


# ── Nombres oficiales ────────────────────────────────────────────────


def municipality_names(cfg: dict, municipality: str, province: str) -> tuple[dict, ...]:
    """Nombres del Catastro en el municipio, o ``()`` si no hay CAT de la provincia."""
    if not cfg.get("apis", {}).get("catastro_cat_dir"):
        return ()
    code = find_municipality(cfg, province, municipality) or find_municipality(
        cfg, "", municipality
    )
    return official_names(cfg, code) if code else ()


def _strong(name: str) -> list[str]:
    """Palabras que distinguen un nombre: ni «CAMINO» ni «ARROYO»."""
    return [
        w
        for w in plain(name).split()
        if (len(w) >= 4 and w not in _COMMON and w not in _WAY_COMMON)
        or (w.isdigit() and len(w) >= 3)  # el número de una carretera
    ]


@lru_cache(maxsize=100_000)
def _alike(a: str, b: str) -> bool:
    if a == b:
        return True
    if a.isdigit() or b.isdigit() or a[0] != b[0] or min(len(a), len(b)) < 4:
        return False
    if a.startswith(b) or b.startswith(a):  # nombres cortados a 25 letras
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.8


def similar_names(names, text: str, limit: int = 40, skip: str = "") -> list[dict]:
    """Los nombres oficiales que comparten alguna palabra propia con ``text``."""
    omit = set(plain(skip).split())
    words = {w for w in plain(text).split() if len(w) >= 4 or w.isdigit()} - omit
    rows = []
    for n in names:
        toks = [t for t in _strong(n["nombre"]) if t not in omit]
        hits = sum(any(_alike(t, w) for w in words) for t in toks)
        if hits:
            rows.append((-hits / len(toks), -hits, n["parcelas"], n["nombre"], n))
    rows.sort(key=lambda r: r[:4])
    return [r[4] for r in rows[:limit]]


# ── Comprobación de las pistas ───────────────────────────────────────


def _numbers(name: str) -> tuple[str, str] | None:
    m = re.fullmatch(r"\D*(\d{1,3})\D+(\d{1,5})\D*", name.strip())
    return (str(int(m[1])), str(int(m[2]))) if m else None


def _tail(polygon: str | int, parcel: str | int) -> str:
    """Polígono y parcela como acaban en la referencia catastral: «4/56» → «00400056»."""
    return f"{int(polygon):03d}{int(parcel):05d}"


def check_hints(answer: dict, listing: Listing, names) -> tuple[Hints, list[dict], list[dict]]:
    """Convierte la respuesta del agente en pistas utilizables.

    Devuelve ``(pistas, aceptadas, rechazadas)``; cada rechazada dice el motivo.
    """
    hints, good, bad = Hints(), [], []
    text = f" {plain(listing.text)} "
    own = f" {plain(_without_borders(listing.text))} "
    kinds: dict[str, set[str]] = {}
    for n in names:
        kinds.setdefault(plain(n["nombre"]), set()).add(n["tipo"])

    def problem(kind: str, name: str, quote: str, origin: str) -> str:
        if kind not in KINDS or not name:
            return "tipo o nombre no válido"
        if origin == "foto":
            if not (listing.images or listing.plans):
                return "dice que sale de una foto y el anuncio no tiene"
        elif len(plain(quote)) < 4 or f" {plain(quote)} " not in text:
            return "la cita no está en el anuncio"
        key = plain(name)
        if kind == "linda_con" and not kinds.get(key, set()) & set(WAY_KINDS):
            return "no es un camino, carretera o arroyo del Catastro en el municipio"
        if kind == "esta_en" and "paraje" not in kinds.get(key, set()):
            return "no es un paraje del Catastro en el municipio"
        if kind in ("linda_con", "esta_en", "cerca_de") and not _strong(name):
            return "el nombre no distingue un sitio de otro"
        if kind in ("linda_con", "esta_en", "cerca_de") and origin != "foto":
            # Un nombre oficial puede llevar palabras de más; uno propio, ninguna.
            quoted = plain(quote).split()
            found = [any(_alike(t, w) for w in quoted) for t in _strong(name)]
            if not (all(found) if kind == "cerca_de" else any(found)):
                return "el nombre no sale de la cita"
        if kind == "poligono_parcela":
            if not _numbers(name):
                return "polígono y parcela ilegibles"
            cited = {str(int(n)) for n in re.findall(r"\d+", quote)}
            if origin != "foto" and not set(_numbers(name)) <= cited:
                return "el polígono y la parcela no salen de la cita"
            pairs = {(a, b) for a, b, _ in polygon_parcel_from_text(quote)}
            if origin != "foto" and pairs and _numbers(name) not in pairs:
                return "la cita dice otro polígono y otra parcela"
        if kind == "referencia":
            ref = name.replace(" ", "")
            if not re.fullmatch(r"[0-9A-Z]{14,20}", ref):
                return "referencia catastral mal formada"
            if len(ref) == 20 and control_letters(ref) != ref[18:]:
                return "no cuadran las letras de control de la referencia: está mal leída"
            if origin != "foto" and ref not in re.sub(r"\W", "", quote).upper():
                return "la referencia no sale de la cita"
        if kind in ("poligono_parcela", "referencia") and origin != "foto":
            said = plain(_without_borders(quote))  # la cita puede llevar un lindero detrás
            if not said or f" {said} " not in own:
                return "es de un lindero o de otra finca"
        return ""

    for raw in (answer.get("pistas") or [])[: 2 * MAX_HINTS]:
        if not isinstance(raw, dict):
            continue
        kind, name, quote, origin = (
            str(raw.get(k) or "").strip() for k in ("tipo", "nombre", "cita", "origen")
        )
        row = {"tipo": kind, "nombre": name, "cita": quote[:200], "origen": origin or "texto"}
        why = problem(kind, name, quote, origin)
        if not why and len(good) >= MAX_HINTS:
            why = "demasiadas pistas"
        if why:
            bad.append({**row, "motivo": why})
            continue
        good.append(row)
        if kind == "linda_con":
            hints.ways.add(plain(name))
        elif kind == "esta_en":
            hints.places.add(plain(name))
        elif kind == "cerca_de":
            hints.near.append(name)
        elif kind == "poligono_parcela":
            pair = _numbers(name)
            if origin == "foto":
                hints.weak.append(_tail(*pair))
            else:
                hints.direct.append((*pair, False))
        else:
            ref = name.replace(" ", "")
            if origin == "foto" and len(ref) < 20:  # sin letras de control no se sabe si leyó bien
                hints.weak.append(ref[6:14])
            else:
                hints.refs.append(ref[:14])
    if listing.plans:
        for read in read_plans(answer):
            hints.plans.append(read)
            pol = read.polygon
            if pol:  # con el polígono, el número de dentro señala una parcela, sin control
                hints.weak += [_tail(pol, n) for n in read.inside]
            shown = f"dentro {read.inside or '—'}, alrededor {read.around or '—'}"
            good.append(
                {
                    "tipo": "plano",
                    "nombre": f"polígono {pol or '?'}",
                    "cita": shown,
                    "origen": "foto",
                }
            )
    return hints, good, bad


def read_plans(answer: dict) -> list[PlanNumbers]:
    """Los números de parcela que el agente ha leído en los planos, limpios."""

    def numbers(value) -> list[int]:
        items = value if isinstance(value, list) else []
        found = (re.fullmatch(r"0*(\d{1,4})", str(v).strip()) for v in items)
        return sorted({int(m[1]) for m in found if m and int(m[1])})

    out = []
    plans = answer.get("planos")
    for raw in (plans if isinstance(plans, list) else [])[:4]:
        if not isinstance(raw, dict):
            continue
        inside = numbers(raw.get("dentro"))
        around = [n for n in numbers(raw.get("vecinas")) if n not in inside]
        pol = re.fullmatch(r"0*([1-9]\d{0,2})", str(raw.get("poligono") or "").strip())
        if not (inside or around) or len(inside) + len(around) > MAX_NUMBERS:
            continue
        out.append(PlanNumbers(pol[1] if pol else "", inside, around))
    return out


# ── El agente ────────────────────────────────────────────────────────


def build_prompt(listing: Listing, names) -> str:
    from .verifier import photos_line

    skip = f"{listing.municipality} {listing.province}"
    lines = [
        f"Municipio: {listing.municipality}",
        f"Provincia: {listing.province}",
        photos_line(listing, "míralas con fotos_anuncio"),
        "",
        "Texto del anuncio (anonimizado):",
        listing.text.strip() or "(sin texto)",
        "",
        "Nombres oficiales del municipio que comparten alguna palabra con el anuncio "
        "(tipo · nombre · parcelas):",
    ]
    similar = similar_names(names, listing.text, skip=skip)
    lines += [f"- {n['tipo']} · {n['nombre']} · {n['parcelas']}" for n in similar] or ["(ninguno)"]
    lines += ["", "Responde con el JSON de pistas."]
    return "\n".join(lines)


def propose_hints(listing: Listing, cfg: dict, names, *, runner=None) -> dict:
    """Lanza el agente y comprueba sus pistas.

    ``{hints, accepted, rejected, status, usage, model, tool_calls, _usage}``.
    """
    from .verifier import run_claude

    listing = replace(listing, plans=with_color(listing.plans, cfg))
    plans = bool(listing.plans)
    tools = ["nombres_oficiales", *(["fotos_anuncio"] if plans or listing.images else [])]
    vcfg = cfg.get("verifier", {})
    if plans and vcfg.get("plan_model"):
        cfg = {**cfg, "verifier": {**vcfg, "model": vcfg["plan_model"]}}
    answer, status, usage, tool_calls = run_claude(
        build_prompt(listing, names),
        SYSTEM_PROMPT + (PLANS_PROMPT if plans else ""),
        tools,
        cfg,
        schema=PLANS_SCHEMA if plans else SCHEMA,
        max_turns=int(vcfg.get("clue_turns", MAX_TURNS)),
        images=listing.images,
        plans=listing.plans,
        runner=runner,
    )
    hints, good, bad = check_hints(answer, listing, names)
    return {
        "hints": hints,
        "accepted": good,
        "rejected": bad,
        "status": status,
        "usage": usage.summary(),
        "model": usage.model,
        "tool_calls": tool_calls,
        "_usage": usage,
    }
