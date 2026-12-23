"""Anonimización de datos personales en textos registrales y de subastas.

Las fichas del Portal de Subastas del BOE copian la descripción registral de la
finca, y esa descripción trae **datos personales**: nombre, apellidos y NIF del
titular («TITULARIDADES Nombre: … N.I.F.: …») y los nombres de los colindantes
(«Linda: norte, Fulano; sur, Mengano…»). Son públicos en el BOE, pero el
principio de minimización (RGPD art. 5.1.c) pide no guardarlos ni enviarlos a
terceros (p. ej. al agente verificador) cuando no hacen falta para la tarea.

:func:`redact` los sustituye por marcadores y conserva lo útil para localizar
la parcela: superficie, paraje, polígono/parcela, referencia catastral y los
linderos geográficos («oeste, ARROYO», «sur, camino de…»).

Es una heurística: reduce mucho la exposición, pero no garantiza un 100 %.
"""

from __future__ import annotations

import re

# DNI/NIF (8 dígitos + letra, con o sin puntos), NIE (X/Y/Z + 7 dígitos + letra)
# y CIF de sociedades (letra + 7 dígitos + control).
_NIF_RE = re.compile(
    r"\b(?:\d{1,2}\.?\d{3}\.?\d{3}\s?-?\s?[A-HJ-NP-TV-Z]"
    r"|[XYZ]\s?-?\s?\d{7}\s?-?\s?[A-Z]"
    r"|[ABCDEFGHJNPQRSUVW]-?\d{7}-?[0-9A-J])\b"
)
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
# Teléfonos españoles de 9 cifras (6xx, 7xx, 8xx, 9xx), con separadores opcionales.
_PHONE_RE = re.compile(r"(?<!\d)(?:\+34\s?)?[6789]\d{2}[\s.-]?\d{3}[\s.-]?\d{3}(?!\d)")

# «Nombre: JUAN Apellidos: GARCIA LOPEZ» y variantes («Titular: …»).
_NAME_FIELD_RE = re.compile(
    r"(?P<k>\b(?:Nombre|Apellidos|Titular(?:es)?|Raz[oó]n social|Propietari[oa]s?)\s*:\s*)"
    r"(?P<v>[^:\n]*?)"
    r"(?=\s*(?:Apellidos|N\.?\s?I\.?\s?F|D\.?\s?N\.?\s?I|Titular de|Nombre|CIF|$|\n|[.;]))",
    re.I,
)

_DIRECTIONS = (
    r"norte|sur|este|oeste|levante|poniente|saliente|mediod[ií]a|naciente|"
    r"noreste|noroeste|sureste|suroeste|frente|fondo|derecha|izquierda|espalda"
)
# Arranque de un lindero: «al norte», «por el sur», «y al oeste»…
_LEAD = rf"(?:y\s+)?(?:al\s+|por\s+el\s+)?(?:{_DIRECTIONS})"
# Cláusula de linderos: desde «Linda/Lindando/Linderos» (o desde una frase que
# empieza por «NORTE, …» sin esa palabra) hasta el punto final. Un punto seguido
# de otra dirección («… NORTE, X. SUR, Y.») no cierra la cláusula.
_LINDA_RE = re.compile(
    rf"(\bLind(?:a|an|ando|eros?)\s*:?|(?<=[.;:])\s*(?=(?:al\s+)?(?:{_DIRECTIONS})\s*[,:]))"
    rf"(.*?)(?=\.\s(?!\s*{_LEAD}\s*[,:])|\.$|$)",
    re.I | re.S,
)
_SEGMENT_RE = re.compile(rf"^(\s*{_LEAD}\s*[,:]?\s*)(.*)$", re.I | re.S)
# Dónde empieza el lindero siguiente. Además de «; sur…», «, sur…» y «. Sur…»,
# los textos registrales en mayúsculas suelen omitir la puntuación: «…GODOY SUR,
# FINCA DE…». Sin puntuación delante, la dirección debe ir seguida de «,», «:» o «con».
_SPLIT_RE = re.compile(
    rf"(;|[,.]\s*(?={_LEAD}\b)|(?<!\bal)(?<!\by)(?<!\bel)\s+(?={_LEAD}\s*(?:[,:]|\s+con\b)))",
    re.I,
)
# Un lindero que contiene alguna de estas palabras describe el terreno (un
# arroyo, un camino, otra parcela…), no a una persona: se conserva.
_GEO_WORDS = re.compile(
    r"\b(arroyo|r[ií]o|rambla|barranco|cauce|acequia|canal|camino|carretera|ctra|"
    r"senda|vereda|ca[ñn]ada|cordel|colada|v[ií]a|calle|avenida|plaza|autov[ií]a|"
    r"ferrocarril|parcela|finca|polígono|poligono|resto|matriz|monte|sierra|"
    r"ayuntamiento|estado|junta|dominio p[uú]blico|terrenos?|tierras?|olivar|"
    r"vi[ñn]a|cortijo|era|zona|urbanizaci[oó]n|solar|edificio|casa|nave)\b",
    re.I,
)

PERSON = "[PERSONA]"
ID = "[NIF]"

# Los usa también ``textparse.linderos_from_text``: anonimizar y localizar
# necesitan partir los linderos de la misma manera.
LINDA_RE, SPLIT_RE, SEGMENT_RE = _LINDA_RE, _SPLIT_RE, _SEGMENT_RE

# Una palabra que empieza por mayúscula (en un texto en mayúsculas, todas).
_CAPTOKEN = re.compile(r"\s+([A-ZÁÉÍÓÚÑ][\w'ÁÉÍÓÚÑáéíóúñ]*)")
# Palabras que cortan un nombre propio: direcciones, enlaces y accidentes del
# terreno. Así «DON LUIS PRIETO AL ESTE» deja «AL ESTE» fuera del nombre.
_NAME_STOP = re.compile(
    rf"^(?:{_DIRECTIONS}|al|y|e|con|por|en|que|su|sus|otra|otras|linda|lindan|"
    r"superficie|cabida|inscrita|inscripci[oó]n|referencia|t[ée]rmino)$",
    re.I,
)
_PARTICLES = {"DE", "DEL", "LA", "LAS", "LOS"}
_MAX_NAME_WORDS = 6


_ANYTOKEN = re.compile(r"\s+([^\W\d_][\w'ÁÉÍÓÚÑáéíóúñ]*)")


def _name_end(text: str, pos: int, first_any_case: bool = False) -> int:
    """Fin del nombre propio que empieza en ``pos`` (``pos`` si no hay nombre).

    Toma palabras con mayúscula inicial y deja pasar «de/del/la/los» solo si
    detrás sigue el nombre («JUAN DE DIOS»). Se detiene en una dirección, un
    enlace («al», «y», «con») o un accidente geográfico («CAMINO», «ARROYO»).
    Tras «Don/Doña» la primera palabra cuenta aunque vaya en minúscula.
    """
    end, words = pos, 0
    while words < _MAX_NAME_WORDS:
        m = (_ANYTOKEN if first_any_case and words == 0 else _CAPTOKEN).match(text, end)
        if not m:
            break
        word = m.group(1)
        if word.upper() in _PARTICLES:
            nxt = _CAPTOKEN.match(text, m.end())
            if not nxt or nxt.group(1).upper() in _PARTICLES or _stops(nxt.group(1)):
                break
        elif _stops(word):
            break
        end, words = m.end(), words + 1
    return end


def _stops(word: str) -> bool:
    return bool(_NAME_STOP.match(word) or _GEO_WORDS.fullmatch(word))


# «Don/Doña/D./Dña. Nombre Apellido…» en cualquier parte, también en mayúsculas.
_HONORIFIC_RE = re.compile(r"\b(?i:D\.ª|Dña\.?|Doña|Don|D\.)(?=\s)")
# Dentro de un lindero geográfico: «finca de JUAN PÉREZ», «otra de…», «suerte de…».
_OWNER_RE = re.compile(
    r"\b((?i:finca|parcela|tierras?|propiedad|resto|otras?|suerte|haza|herederos|hermanos)"
    r"\s+(?i:de\s+los|de\s+la|del|de)(?:\s+(?i:D\.ª|Dña\.?|Doña|Don|D\.))?)(?=\s)"
)


def _replace_names(pattern: re.Pattern, text: str, keep_head: bool) -> str:
    out, last = [], 0
    for m in pattern.finditer(text):
        if m.start() < last:
            continue
        end = _name_end(text, m.end(), first_any_case=not keep_head)
        if end == m.end():
            continue  # no le sigue un nombre propio: «finca de regadío»
        out.append(text[last : m.start()])
        out.append((m.group(1) + " " if keep_head else "") + PERSON)
        last = end
    out.append(text[last:])
    return "".join(out)


def _redact_owner(segment: str) -> str:
    return _replace_names(_OWNER_RE, segment, keep_head=True)


def _redact_linderos(match: re.Match) -> str:
    head, body = match.group(1), match.group(2)
    parts = _SPLIT_RE.split(body)
    out = []
    for part in parts:
        if part is None or part == ";" or re.fullmatch(r"[,.]?\s*", part or ""):
            out.append(part or "")
            continue
        m = _SEGMENT_RE.match(part)
        if not m:
            # Sin dirección explícita: si no es un accidente geográfico, fuera.
            if _GEO_WORDS.search(part) or not part.strip():
                out.append(_redact_owner(part))
            else:
                out.append(" " + PERSON)
            continue
        direction, who = m.group(1), m.group(2)
        if _GEO_WORDS.search(who) or not who.strip():
            out.append(direction + _redact_owner(who))
        else:
            out.append(direction + PERSON)
    return head + "".join(out)


def redact(text: str) -> str:
    """Devuelve ``text`` sin NIF, nombres de titulares/colindantes, emails ni teléfonos."""
    if not text:
        return text or ""
    t = _NIF_RE.sub(ID, text)
    t = _EMAIL_RE.sub("[EMAIL]", t)
    t = _PHONE_RE.sub("[TELEFONO]", t)
    t = _NAME_FIELD_RE.sub(lambda m: m.group("k") + PERSON, t)
    t = _replace_names(_HONORIFIC_RE, t, keep_head=False)
    t = _LINDA_RE.sub(_redact_linderos, t)
    return t


def contains_pii(text: str) -> bool:
    """True si el texto aún parece contener un NIF/NIE, email o teléfono."""
    return bool(_NIF_RE.search(text or "") or _EMAIL_RE.search(text or ""))
