"""Lectura de texto registral y de anuncios en español (funciones puras).

Superficies (en cifra, en letra y en el formato registral «ha, a, ca»), clase
rústica/urbana y referencias catastrales con separadores. Las usan tanto el
flujo de producción (``sources/boe.py``) como los extractores comparados en el
benchmark (``agents/extract.py``). Nacieron de los fallos que el benchmark
encontró en los parsers de la versión 2.1.0.
"""

from __future__ import annotations

import re
import unicodedata

from .geo.geolocate import check_refs, find_refs, sealed_refs

# ── Números escritos en letra («treinta y seis», «dos mil quinientos») ─────

_UNITS = {
    "cero": 0, "un": 1, "uno": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5,
    "seis": 6, "siete": 7, "ocho": 8, "nueve": 9, "diez": 10, "once": 11, "doce": 12,
    "trece": 13, "catorce": 14, "quince": 15, "dieciseis": 16, "diecisiete": 17,
    "dieciocho": 18, "diecinueve": 19, "veinte": 20, "veintiun": 21, "veintiuno": 21,
    "veintiuna": 21, "veintidos": 22, "veintitres": 23, "veinticuatro": 24,
    "veinticinco": 25, "veintiseis": 26, "veintisiete": 27, "veintiocho": 28,
    "veintinueve": 29, "treinta": 30, "cuarenta": 40, "cincuenta": 50, "sesenta": 60,
    "setenta": 70, "ochenta": 80, "noventa": 90, "cien": 100, "ciento": 100,
    "doscientos": 200, "doscientas": 200, "trescientos": 300, "trescientas": 300,
    "cuatrocientos": 400, "cuatrocientas": 400, "quinientos": 500, "quinientas": 500,
    "seiscientos": 600, "seiscientas": 600, "setecientos": 700, "setecientas": 700,
    "ochocientos": 800, "ochocientas": 800, "novecientos": 900, "novecientas": 900,
}  # fmt: skip
_NUMWORD = r"(?:" + "|".join(sorted(_UNITS, key=len, reverse=True)) + r"|mil|millon(?:es)?)"
_WORDS_RE = rf"{_NUMWORD}(?:\s+(?:y\s+)?{_NUMWORD})*"
_DIGITS_RE = r"\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:[.,]\d+)?"


def _unaccent(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.replace("´", "'"))  # NFKD haría de «1´36» un «1 36»
    return "".join(c for c in s if not unicodedata.combining(c))


def _deaccent(s: str) -> str:
    return _unaccent(s).lower()


def words_to_number(words: str) -> int | None:
    """``"treinta y seis"`` → 36; ``"dos mil quinientos"`` → 2500."""
    total, current, seen = 0, 0, False
    for w in _deaccent(words).split():
        if w == "y":
            continue
        if w == "mil":
            current = (current or 1) * 1000
            total += current
            current, seen = 0, True
        elif w in ("millon", "millones") and total + current:
            total, current = (total + current) * 1_000_000, 0
        elif w in _UNITS:
            current += _UNITS[w]
            seen = True
        else:
            return None
    return total + current if seen else None


def _num(token: str) -> float | None:
    token = token.strip()
    if re.fullmatch(_DIGITS_RE, token):
        if re.fullmatch(r"[1-9]\d{0,2}(?:\.\d{3})+(?:,\d+)?", token):  # 12.500,00
            return float(token.replace(".", "").replace(",", "."))
        return float(token.replace(",", "."))
    n = words_to_number(token)
    return float(n) if n is not None else None


# Cantidad + unidad de superficie, sobre texto en minúsculas y sin tildes.
# «ha» no cuenta si es el verbo (ver ``_is_verb_ha``); «metros» a secas suele ser
# una distancia, así que solo valen «metros cuadrados», «m2» y variantes.
_UNIT_RE = (
    r"(?P<u>her?ct?areas?|has?\b(?!\s+de\s+ser\b)|ha\."
    # Tras «m2» no hace falta espacio: los portales pegan las frases («7.342 m²Parcela 61»).
    r"|centiareas?|cas?\b|ca\.|areas?\b|as?\b|m2(?!\d)|m\.\s?2|mts?\.?\s?2|metros2"
    r"|(?:metros|mts?\.?)\s+cuadrados"
    # «19.787 metros con setenta decímetros cuadrados»
    rf"|metros(?=\s*,?\s*(?:(?:y|con)\s+)?(?:{_DIGITS_RE}|{_WORDS_RE})\s+dec\s?imetros\s+cuadrados))"
)
# El número no puede empezar a mitad de otro ni de una palabra: «cuarenta ycinco metros» no son 5.
_QTY_RE = re.compile(
    rf"(?<!\d)(?<!\d[.,'’´-])(?P<n>{_DIGITS_RE}|(?<![a-z]){_WORDS_RE})\s*{_UNIT_RE}"
)
# «ha» es el verbo haber si detrás va un participio («ha cambiado»). Los que describen un
# terreno («4 ha vallado») solo lo son tras un año o el número de algo («la parcela 5 ha
# vallado su linde»).
_PARTICIPLE = re.compile(
    r"\s+([a-z]*(?:ado|ido)|hecho|dicho|visto|puesto|abierto|escrito|muerto|vuelto|roto)\b"
)
_OF_LAND = set(
    "vallado cercado arbolado plantado poblado sembrado cultivado regado dedicado situado "
    "ubicado urbanizado edificado segregado labrado alambrado adehesado abancalado aterrazado "
    "soleado despejado nivelado rodeado delimitado dividido clasificado calificado escriturado "
    "destinado catastrado localizado enclavado orientado comprendido separado repartido "
    "distribuido bordeado arrendado abandonado prado lado partido".split()  # y tres sustantivos
)
_YEAR = re.compile(r"(?:19|20)\d\d")
_NUMBER_OF = re.compile(
    r"(?:\b(?:parcela|finca|lote|sector|poligono|registral)\s+|\b[a-z]{1,3}-"
    r"|\b(?:numero|num\.?|n[o°]\.?)\s*)$"
)


def _is_verb_ha(t: str, m: re.Match) -> bool:
    """Si el «ha» de ``m``, cantidad leída por ``_QTY_RE`` en ``t``, es el verbo haber."""
    participle = _PARTICIPLE.match(t, m.end())
    if m["u"] not in ("ha", "has") or not participle:
        return False
    return (
        participle[1] not in _OF_LAND
        or bool(_YEAR.fullmatch(m["n"]))
        or bool(_NUMBER_OF.search(t[: m.start()]))
    )


_FACTOR = {"ha": 10_000.0, "a": 100.0, "ca": 1.0, "m2": 1.0}


def _unit_kind(u: str) -> str:
    u = u.replace(".", "").strip()
    if u.startswith("he") or u in ("ha", "has"):  # también «herctáreas»
        return "ha"
    if u.startswith("centi") or u in ("ca", "cas"):
        return "ca"
    if u in ("a", "as", "area", "areas"):
        return "a"
    return "m2"


# Portales: «43.914, 6 m²» (decimales tras un espacio) y «20,477 m²» (coma de millares).
_SPACED_DECIMAL = re.compile(r"(\d{1,3}(?:\.\d{3})+), (\d{1,2})(?=\s*(?:m2(?!\d)|metros\b))", re.I)
_COMMA_THOUSANDS = re.compile(
    r"(?<![\d.,])([1-9]\d{0,2}(?:,\d{3})+)(?=\s*(?:m2(?!\d)|metros\b))", re.I
)
# «12 500 m2», salvo que el primer número sea el de otra cosa («parcela 12 500 m2»).
_SPACE_THOUSANDS = re.compile(
    r"(?<![\d.,'-])(?<!\d )([1-9]\d{0,2}(?: \d{3})+)(?=\s*(?:m2(?!\d)|metros\s+cuadrados))"
)
_COUNTS = re.compile(r"\b(?:dormitorio|habitacion|bano|planta|calle)\w*\W*$")
# Hectáreas, y no el verbo: «el 12-05-21 ha sido…».
_HA = r"h(?:ectareas?|as?)\b(?!\s+[a-z]*[ai]do\b)"
# «25 mil m2», «1,2 millones de m2».
_MIXED = re.compile(r"(?<![\d.,])(\d+(?:,\d+)?) (mil|millon(?:es)?)\b")
_MILLION_OF = re.compile(r"(\bmillon(?:es)?|\d00000) de (?=m2|metros)")
# «1-36-71 ha», «1,36,71 ha».
_DASHED = re.compile(rf"(?<![\d.,'’-])(\d{{1,4}})([-.,'’])(\d\d)\2(\d\d)\s*(?={_HA})")
_APOSTROPHE = re.compile(rf"(?<=\d)['’](?=\d{{1,4}}\s*(?:{_HA}|m2))")
# «dos hectáreas y media», «dos y media hectáreas», «hectárea y media» y «media hectárea».
_AND_HALF = re.compile(
    rf"(?<![\d.,])({_DIGITS_RE}|\b{_NUMWORD}(?:\s+(?:y\s+)?{_NUMWORD}){{0,6}})"
    rf"\s*(?:{_HA}\s+y\s+media\b|y\s+media\s+{_HA})"
    r"|\bhectarea\s+y\s+media\b|\bmedia\s+hectarea\b"
)

ROUNDING = 0.05  # lo que puede alejarse una superficie al redondearla a hectáreas

# Finca a caballo entre dos términos: cuenta la parte que está en este.
_SHARE_RE = re.compile(r"\bde\s+l[ao]s\s+cuales\s+corresponden?\s+al\s+termino\b", re.I)


def surface_m2_from_text(text: str) -> float | None:
    """Superficie del terreno en m² a partir de texto libre en español.

    Entiende cifras («2,5 ha», «12.500 m²»), letras («una hectárea, treinta y
    seis áreas, setenta y una centiáreas») y el formato registral «1 ha 36 a
    71 ca». Si aparecen hectáreas y metros, manda la cabida en hectáreas (los
    m² sueltos suelen ser lo construido), salvo que los m² sean esa misma cabida sin
    redondear; con solo m², la cifra mayor. No cuentan la de un lindero ni la de la matriz.
    """
    t = _area_text(_without_borders(text or ""))
    groups = [g for g in _areas_in(t) if not _of_parent(t, g[2])]
    if share := _SHARE_RE.search(t):
        groups = [g for g in groups if g[2] >= share.end()] or groups
    if not groups:
        return None
    metres = [v for k, v, _, _ in groups if k == "m2"]
    agrarian = [v for k, v, _, _ in groups if k != "m2"]
    value = agrarian[0] if agrarian else max(metres)
    if agrarian and round(value) % 100 == 0:  # «45.678 m2 (4,56 ha)»
        exact = [v for v in metres if round(v) % 100 and abs(v - value) <= ROUNDING * value]
        value = exact[0] if exact else value
    return value if 1 <= value <= 50_000_000 else None


_CLAUSE = r"(?:[^.;,()\n\f]|[.,](?=\d)|(?<=\bparc)\.|(?<=\bpol)\.)*"
# «Procede de una finca de 50 ha». En «procedente de la finca Tal, con 2 ha», las 2 son suyas.
_PARENT = re.compile(
    rf"(?:\b(?:proceden?|se\s+segreg(?:an?|o))\s+del?\b|(?<!de la )\bfinca\s+matriz\b){_CLAUSE}$"
    r"|\b(?:procedentes?|segregad[oa]s?|resto)\s+de\s+(?:la|una|otra)\b"
    r"(?:(?!\b(?:con|cabida|superficie|extension|mide|tiene|ocupa)\b)[^.;,()])*$"
)


def _of_parent(t: str, start: int) -> bool:
    """Si la superficie que empieza en ``start`` es la de la finca de la que procede esta."""
    return bool(_PARENT.search(t, max(0, start - 200), start))


def _area_text(text: str) -> str:
    """El texto como lo leen ``_QTY_RE`` y :func:`_areas_in`: minúsculas, sin tildes."""

    def spaced(m: re.Match) -> str:
        before = t[: m.start()]
        other = _NUMBER_OF.search(before) or _COUNTS.search(before)
        return m[0] if other else m[0].replace(" ", "")

    def mixed(m: re.Match) -> str:
        return f"{float(m[1].replace(',', '.')) * (1000 if m[2] == 'mil' else 1_000_000):.0f}"

    t = re.sub(r"[^\S\r\n\f]+", " ", _deaccent(text))  # «m²» queda como «m2»
    t = " ".join(_SPACE_THOUSANDS.sub(spaced, t).split())
    t = _MILLION_OF.sub(r"\1 ", _MIXED.sub(mixed, t))
    t = _APOSTROPHE.sub(",", _DASHED.sub(r"\1,\3\4 ", t))
    t = _AND_HALF.sub(_half, t)
    t = _SPACED_DECIMAL.sub(r"\1,\2", t)
    return _COMMA_THOUSANDS.sub(lambda m: m[1].replace(",", ""), t)


def _half(m: re.Match) -> str:
    whole = _num(m[1]) if m[1] else m[0].startswith("hectarea")
    return f"{(whole or 0) + 0.5} ha"


def _areas_in(t: str) -> list[tuple[str, float, int, int]]:
    """``(unidad, m², inicio, fin)`` de cada superficie; «1 ha, 36 a y 71 ca» es una."""
    found = []  # (start, end, kind, value, abreviatura «a»)
    for m in _QTY_RE.finditer(t):
        val = _num(m.group("n"))
        if val is None or val <= 0 or _is_verb_ha(t, m):
            continue
        u = m.group("u").replace(".", "").strip()
        found.append((m.start(), m.end(), _unit_kind(u), val, u in ("a", "as")))
    # Grupos «X ha, Y a y Z ca» (unidades decrecientes y contiguas).
    groups, i = [], 0
    order = {"ha": 0, "a": 1, "ca": 2}
    while i < len(found):
        start, e, k, v, abbrev = found[i]
        total, last, size = v * _FACTOR[k], order.get(k), 1
        j = i + 1
        while (
            last is not None
            and j < len(found)
            and found[j][2] in order
            and order[found[j][2]] > last
            and re.fullmatch(r"[\s.,;y]*", t[e : found[j][0]])
        ):
            total += found[j][3] * _FACTOR[found[j][2]]
            last, e, size = order[found[j][2]], found[j][1], size + 1
            j += 1
        # «2 has y 3.500 m2», pero no «2 ha y 300 m2 construidos» ni «2 ha y 300 m2 de nave».
        if (
            (k, size) == ("ha", 1)
            and j < len(found)
            and (found[j][2], t[e : found[j][0]].strip(" .")) == ("m2", "y")
            and v == int(v)
            and found[j][3] < 10_000
            and not re.match(r"\s*(?:de|constr|edif|util)", t[found[j][1] :])
        ):
            total, e, j = total + found[j][3], found[j][1], j + 1
        # Una «a» suelta casi siempre es la preposición («lotes 1 a 3»).
        if not (abbrev and size == 1):
            groups.append((k, total, start, e))
        i = j
    return groups


# «1,20 ha se destinan a labor de secano», «dos hectáreas de viña», «y el resto olivar».
_LINK = r"(?:\s+(?:es|son|estan|se|destinan?|dedican?|(?:destinad|dedicad|plantad|poblad)[ao]s?))*"
_KIND = r"\s+(?P<k>[a-z]+(?:(?:\s+(?!y\b|el\b|resto\b)[a-z]+){0,3}))"
_PART_OF = re.compile(rf"{_LINK}\s+(?:de|a|con){_KIND}")
_REST_OF = re.compile(rf"\bresto{_LINK}(?:\s+(?:de|a|con))?{_KIND}")


def parts_from_text(text: str) -> list[tuple[float | None, str]]:
    """Lo que ocupa cada parte de la finca: ``[(m², «labor de regadio»), (None, «olivar»)]``.

    ``None`` es «el resto». Solo lee la superficie seguida de lo que hay en ella.
    """
    t = _area_text(_without_borders(text or ""))
    parts = [(v, m["k"]) for _, v, _, end in _areas_in(t) if (m := _PART_OF.match(t, end))]
    return parts + [(None, m["k"]) for m in _REST_OF.finditer(t)]


# ── Clase (rústica / urbana) ─────────────────────────────────────────

# Declaración explícita de la clase: «RUSTICA:», «finca rústica», «suelo urbano»…
# («casco urbano» o «núcleo urbano» NO declaran nada sobre la finca).
_EXPLICIT_RE = re.compile(
    r"(?:\b(?:finca|parcela|suelo|terreno|naturaleza|clase|predio)s?\s+"
    r"(?P<a>r[úu]stic|urban)[ao]s?\b|\b(?P<b>r[úu]stic|urban)[ao]s?\s*[:.])",
    re.I,
)
# Vocabulario agrario y la fraseología registral de las fincas rústicas
# («trozo/suerte de tierra», «al sitio de…», «polígono 7» catastral).
_LAND_WORDS = re.compile(
    r"\b(olivar|olivos|secano|regad[íi]o|labor|erial|almendr\w*|cortijo|monte|pastos?|"
    r"vi[ñn]edo|frutales|c[íi]tricos|naranjos|cereal|dehesa|huerta|pinar|encinar|"
    r"invernadero|agr[íi]col\w*|cultivo|tierra\s+calma|(?:trozo|suerte|haza|pedazo)\s+de\s+"
    r"tierra|al\s+sitio\s+(?:de|llamado|denominado)|paraje|pago\s+del?|hect[áa]reas?|"
    r"\d\s*ha\b|r[úu]stic[ao]s?)\b",
    re.I,
)
# Inmuebles urbanos y su fraseología (planta, calle, local, solar…). «Solar»
# solo cuenta aquí tras quitar «huerto/planta solar» (ver _SOLAR_ENERGY).
_BUILT_WORDS = re.compile(
    r"\b(vivienda|casa|chalet|adosad[ao]|piso|apartamento|[áa]tico|d[úu]plex|local|oficina|"
    r"garaje|aparcamiento|trastero|nave\s+industrial|pol[íi]gono\s+industrial|almac[ée]n|"
    r"solar|edificio|edificaci[óo]n|urbana|urbanizable|urbanizaci[óo]n|"
    r"planta\s+(?:baja|primera|segunda|tercera|cuarta|alta|s[óo]tano)|calle|avenida|portal)\b",
    re.I,
)
# «huerto/planta/parque solar», «placas solares»: energía, no un solar urbano.
_SOLAR_ENERGY = re.compile(
    r"\b(huerto|planta|parque|instalaci[oó]n|energ[ií]a|placas?|paneles?|campo)\s+solar(es)?\b",
    re.I,
)


def class_from_text(text: str) -> bool | None:
    """True = rústica, False = urbana, None = el texto no lo deja claro."""
    t = _SOLAR_ENERGY.sub(" ", text or "")
    m = _EXPLICIT_RE.search(t)
    if m:
        kind = (m.group("a") or m.group("b") or "").lower()
        return kind.startswith(("rústic", "rustic"))
    if _LAND_WORDS.search(t):
        return True  # un cortijo con vivienda sigue siendo rústico
    if _BUILT_WORDS.search(t):
        return False
    return None


# ── Referencia catastral con separadores ─────────────────────────────

_RC_RUSTIC = re.compile(r"\b(\d{5})[\s.\-]?([A-Z])[\s.\-]?(\d{3})[\s.\-]?(\d{5})")
_RC_URBAN = re.compile(r"\b(\d{7})[\s.\-]?([A-Z]{2}\d{4}[A-Z])")


def refs_from_text(text: str) -> list[str]:
    """Referencias catastrales de 14 caracteres, admitiendo espacios, puntos o guiones.

    Las de 20 cuyas letras de control no cuadran están mal copiadas y no se devuelven. Las
    de un lindero, tampoco.
    """
    return check_refs(*_written_refs(_without_borders(text or "")))[0]


# Dos completas seguidas, cuando el portal se ha comido el salto de renglón que las separaba.
_RC_FULL = r"\d{5}[A-Z]\d{12}[A-Z]{2}"
_GLUED_REFS = re.compile(rf"({_RC_FULL})(?={_RC_FULL}(?:\b|\d{{5}}[A-Z]))")


def _written_refs(text: str) -> tuple[str, list[tuple[str, int]]]:
    """El texto en mayúsculas y las referencias halladas: ``(14 caracteres, dónde acaban)``."""
    up = _GLUED_REFS.sub(r"\1 ", (text or "").upper())
    found = find_refs(up)
    for rx in (_RC_RUSTIC, _RC_URBAN):
        found += [("".join(m.groups()), m.end()) for m in rx.finditer(up)]
    return up, found


def sealed_refs_from_text(text: str) -> set[str]:
    """Las referencias completas, con sus letras de control buenas, que no son de un lindero."""
    return sealed_refs(*_written_refs(_without_borders(text or "")))


# ── Polígono y parcela ───────────────────────────────────────────────
#
# ``geo.geolocate.parse_poligono_parcela`` (la de la versión 2.1.0) solo lee
# cifras. Los registros también escriben «la parcela número dos del polígono
# diecisiete», y algún texto trae erratas en la tilde («PÓLÍGONO»). En los 75
# lotes de desarrollo, 11 textos dan polígono y parcela y los 11 aciertan.

_NO_RE = r"(?:(?:numeros?|num?\.?|n[ºo°]\.?|n\.|n(?=\s*\d))\s*)?"
# El número acaba ahí, o el portal se ha comido el espacio («parcela 54hoya honda»).
# «54ha» y «500metros» son medidas, no parcelas.
_END_RE = r"(?:\b|(?=[a-zñ]{4})(?!hect|herc|metro|area|fane|centi|kilom|euro))"
_NUM_RE = rf"{_NO_RE}(\d{{1,5}}{_END_RE}|{_WORDS_RE}\b)"
# «polígono catastral: 5», «pol 5» sin punto…
_MID_RE = r"(?:\s+catastral(?:es)?)?(?:\s*:)?"
_POL_RE = rf"(?<![a-zñ])pol(?:igono|ig\.?|\.|(?=\s*\d)){_MID_RE}"
_PAR_RE = rf"(?<![a-zñ])(?:parc(?:ela|\.|(?=\s*\d))|par\.(?=\s*\d)){_MID_RE}"
# «parcela 7, 8 y 9.», en singular, solo si la lista cierra ahí: «parcela 7 y 36 olivos», no.
_PARS_RE = (
    r"(?<![a-zñ])parcela(?:s|(?=\s*(?:\d{1,5}\s*,\s*)*\d{1,5}\s*,?\s*[ye]\s+\d{1,5}"
    rf"\s*(?:[.,](?!\d)|[;)\n\f]|$))){_MID_RE}"
)
# «parcelas 94, 150 y 151». Solo en cifra. Para donde empieza una medida: en
# «parcelas 5 y 6, 2 km» y en «parcelas 5, 6 y 1.510 m2» son la 5 y la 6. De «94 a
# 97» o «94/95» no se lee nada: no se sabe si es un tramo.
_ITEM_RE = (
    rf"{_NO_RE}\d{{1,5}}{_END_RE}(?![.,]\d)(?!\s*(?:m2?|mts?|metros?|has?|hect\w*|herc\w*|"
    r"areas?|centi\w*|fanegas?|kms?|kilometros?|euros?)\b)(?!\s*[%€])"
)
_LIST_RE = (
    rf"((?:{_NO_RE}\d{{1,5}}\s*,\s*)*{_NO_RE}\d{{1,5}}\s*,?\s*[ye]\s+{_ITEM_RE}"
    rf"|{_ITEM_RE}(?:,\s+{_ITEM_RE})*)(?!\s*(?:al?\s|[-–/])\s*\d[\d.,]*\b(?!\s*(?:km|kilom|m\b|metro|min)))"
)
_POLPARS = rf"{_POL_RE}\s*{_NUM_RE}[^\d.;]{{0,25}}?{_PARS_RE}\s*{_LIST_RE}"
_PARSPOL = rf"(?<![a-zñ])parcelas?{_MID_RE}\s*{_LIST_RE}[^\d.;]{{0,25}}?{_POL_RE}\s*{_NUM_RE}"
_POLPAR = rf"{_POL_RE}\s*{_NUM_RE}[^\d.;]{{0,25}}?{_PAR_RE}\s*{_NUM_RE}"
_PARPOL = rf"{_PAR_RE}\s*{_NUM_RE}[^\d.;]{{0,25}}?{_POL_RE}\s*{_NUM_RE}"
# Todas a la vez y de izquierda a derecha: en «parcela 5 del polígono 8 y parcela 3
# del polígono 9», el 8 ya está usado y no se junta con la 3.
_CITED_TXT = re.compile("|".join((_POLPARS, _PARSPOL, _POLPAR, _PARPOL)))
# «DEHESA 20 PARCELA 531»: paraje, polígono y parcela sin la palabra «polígono».
_BARE_TXT = re.compile(
    rf"\b(?!parcela|numero|calle)[a-zñ]{{4,}}\s+(\d{{1,3}})\s+{_PAR_RE}\s+(\d{{1,5}})\b"
)
# «Polígono 2, 47.»: así empiezan los anuncios cuya dirección es el polígono y la parcela.
_ADDRESS_TXT = re.compile(
    r"\s*(?:diseminado(?:\s+\d+)?\s*\.?\s+)?poligono\s+(\d{1,3})(?:\s+[a-zñ]+){0,2}\s*\.?\s*,\s*(\d{1,5})(?=\s*(?:\.(?!\d)|$))"
)


# Una parcela que linda con la finca no es la finca. Los linderos se quitan antes de buscar
# citas: van desde un verbo o nombre de linde, o desde el principio de la frase si empieza
# por un rumbo («Al sur, …»), hasta el final de la frase.
_SIDE = (
    r"(?:norte|sur|este|oeste|levante|poniente|saliente|naciente|mediodia|"
    r"noreste|nordeste|noroeste|sureste|sudeste|suroeste|sudoeste)\b"
)
_AT = r"(?:(?:al|(?:por|en|hacia)\s+el)\s+)"
# Este «este» es un rumbo, y no «este terreno».
_EAST = (
    r"este\b(?=\s*[^\w\s]|\s+(?:con|linda|la|las|el|los|queda|parcelas?|parc|fincas?)\b"
    rf"|\s+[ye]\s+{_AT}?{_SIDE})"
)
# Lo que numera un lindero: «1º», «1.º», «a)», «iv)», «Primero:».
_NUMERAL = (
    rf"(?:{_NO_RE}\d{{1,2}}[\s.]*(?:[oa]|er)?\W+|(?:[a-z]|[ivx]+|{_NUMWORD})\s*[).:-]\W*"
    r"|(?:primer|segund|tercer|cuart|quint|sext)[oa]?\W+)"
)
_STARTS_WITH_SIDE = re.compile(
    rf"\W*(?:[ye]\s+)?{_NUMERAL}?"  # «1º Norte», «- Sur», «Y al este»
    rf"(?:{_AT}{_SIDE}|(?!este\b){_SIDE}|{_EAST})"
    rf"(?:\s*(?:,|\b[ye]\b)\s*{_AT}?{_SIDE})*+"
    r"(?!\s+del?\b)"  # «al norte de Antequera»
)
_BORDER = re.compile(
    r"\b(?:(?:co)?lind(?:an|aban?|ando|ante)|colinda|colindes?|lindantes|limitan?|limitando"
    r"|confronta(?:n|ndo)?)\b"
    r"|(?<!\bsin )\blind(?:eros?|es?)\b(?!\s*:?\s*sin\s+defini)"
    # «Linda finca en venta» es un piropo, y «La Linda», un nombre. «Linda finca 12» y «linda
    # finca con…» sí son linderos.
    r"|(?<!\bla )(?<!\bmuy )\blinda\b(?!\s+(?:vistas?|finca|parcela|casa|propiedad)\b"
    rf"(?!\s+(?:con\b|{_NO_RE}(?:\d|{_WORDS_RE}\b))))"
    r"|\bcontigu[ao]s?\s+al?\b|\blimites(?:\s+son)?\s*:"
    # «Dos parcelas colindantes» se venden juntas.
    rf"|\bcolindantes(?:\s+(?:con|al?)\b|\s*:\s*{_AT}?{_SIDE})"
    r"|(?<!\bno )(?<!parcelas )(?<!fincas )(?<!rusticas )(?<!terrenos )(?<!lotes )\bcolindantes\b"
)
# «N: parcela 12 del polígono 4; S: camino». Hacen falta dos rumbos.
_SIDE_COLON = re.compile(rf"\b(?:[nseow]|{_SIDE})\s*(?:\.?\s*:|\.-)(?!\s*-?\d)")
# «Frente, camino; derecha entrando, parcela 12 del polígono 4; fondo, río».
_FRONT = re.compile(
    r"\b(?:derecha|izquierda)\s+entrando\b|\bfrente\b(?=.*\b(?:derecha|izquierda)\b)"
    r"|(?<!\bde )\bfrente\s*[:,](?=.*\bfondo\b)"
)
# Otras parcelas que nombra el texto: «junto a la parcela 12», «con acceso por la parcela 12»,
# «se segrega de la parcela 12»… y «antiguo polígono 4 parcela 12, hoy polígono 6 parcela 5».
_OTHER_PLOT = re.compile(
    r"\b(?:(?:junto|frente|pegad[oa]s?|proxim[oa]s?|cercan[oa]s?|cerca|vecin[oa]s?|limitrofes?"
    r"|se\s+segreg(?:an?|o))\s+(?:al?|del?|con)"
    r"|(?:acceso|entrada|paso)\s+(?:por|desde|a\s+traves\s+de)"
    r"|servidumbre\b[^.;,\d]{0,30}?\s(?:sobre|por|en|a\s+favor\s+de)"
    r"|(?:pozo|sondeo|balsa|alberca)s?(?:\s+(?:situad|ubicad|sit)[oa]s?)?\s+en)"
    r"(?:\s+(?:el|las?|los|una?|otras?))*\s+(?:"
    r"(?:parc\.|(?:parcela|finca|terreno|olivar|poligono)s?)"
    r"(?:\s+(?:catastral|registral|rustica|de|con|referencia))*"
    rf"\s*{_NO_RE}(?!una?\b)(?:\d|{_NUMWORD}\b)|\d{{5}}[\s.-]?[a-z]){_CLAUSE}"
    rf"|\b(?:antigu[oa]s?|antes|anteriormente)\s+(?:(?:el|la)\s+)?(?:{_CITED_TXT.pattern})"
)
# «…, al sur con las parcelas 12 y 13» a mitad de frase. Solo con listas: «orientado al sur
# con parcela de 2 ha» habla de la finca, y «Orientación: Sur, con parcelas…», también.
_SIDE_WITH_LIST = re.compile(rf"(?<!:)(?<!:\s)\b{_SIDE}\s*[,:]?\s*con\s+(?:las\s+)?$")
# Las siglas de sociedad y los códigos de carretera se juntan en una palabra antes de cortar
# el texto en frases. Los códigos quedan en minúsculas: así el punto de «Ctra. N-340» no corta.
_DOT = r" ?\. ?"
_COMPANY = re.compile(
    rf"(?<![a-z0-9.])(?:s{_DOT}(?:r{_DOT}l|[alc](?:{_DOT}[alptu])?|coop(?:{_DOT}(?:and|ltda))?)"
    rf"|c{_DOT}b)(?:(?P<end> ?\.)|(?![a-z0-9]))",
    re.I,
)
# Tras el último punto de una sociedad, esto sigue la misma frase.
_COMPANY_GOES_ON = re.compile(r"[\"'»”’]* ?(?:[,;()–—-]|[YE] )")
_ROAD_KIND = r"(?i:nacional|comarcal|provincial|autonomica) "
_ROAD = re.compile(
    rf"(?<![A-Za-z0-9])(?:{_ROAD_KIND}(?:\d{{1,4}}|[IVX]{{1,4}})\b|(?:{_ROAD_KIND})?(?:"
    r"[A-Z]{1,3} ?- ?(?:[A-Z]{1,2} ?- ?)?\d{1,4}(?:-?[A-Za-z])?\b"  # A-92, N-340a, CA-P-2011
    r"|[A-Z]{1,3}\d{1,4}[A-Za-z]?\b"  # A92
    r"|N ?-? ?[IVX]{1,4}\b"
    r"|(?:N|AP|CA|CO|GR|HU?|JA?|JV|MA|SE)(?: [A-Z])? \d{1,4}[A-Za-z]?\b"
    # «A 92» y «A 92 km 5», pero no «A 300 m del pueblo» ni «A 5 km».
    r"|AL? (?:92M|\d{1,4}[A-LN-Z]?)\b(?![.,]\d| ?[%€]|(?i: (?:mt?s?|metros?|min|minutos?|horas?"
    r"|pasos?|leguas?|euros?|por|(?:kms?|kilometros?)(?!\.? ?\d))\b))))"
)
# Puntos que no acaban la frase: ante minúscula o cifra, tras un tratamiento o un nombre
# abreviado y tras la inicial de una persona.
_GOES_ON = re.compile(r"[.\s)]*+[a-z0-9]")
_TITLE = re.compile(
    r"(?<![a-z0-9])(?:d|da|dna|dn|sr|sra|sres|srta|dr|dra|excm[oa]|ilm[oa]|hn[oa]s?|hros|hdros"
    r"|vda|vdo|ma|fco)$"
)
_PLOT = r"\b(?:parcela|finca|lote|zona|sector|poligono)"
# «La parcela D.» no es «finca D. Juan».
_LETTER_D = re.compile(rf"\b(?:la|el)\s+{_PLOT}\s+d$")
_INITIAL = re.compile(r"(?<![A-Za-z0-9_/-])[A-Z]$")
# Letras sueltas que no son de una persona: «parcela B.», «parcelas A y B.» y «300 M.».
_NOT_INITIAL = re.compile(
    rf"(?:{_PLOT}s?\s+[a-z]|{_PLOT}s\s+(?:[a-z](?:\s*,\s*|\s+[ye]\s+))+[a-z]|\d\s*m)$"
)
# En estas decide lo que sigue: «parcela 11 B. Ruiz» es una persona; «parcela 11 B. Olivar», no.
# También en las siglas de tres letras o más: «J.M.A. Ruiz» y «la C.H.G. Olivar».
_UNSURE = re.compile(
    rf"(?:{_PLOT}s?\s+{_NO_RE}(?:\d+(?:\s*,\s*|\s+[ye]\s+))*\d+\s+[a-z]|\d\s+[a-ln-z]"
    rf"|{_PLOT}\s+(?:[a-z](?:\s*,\s*|\s+[ye]\s+))+[a-z]"
    r"|(?<![a-z0-9])(?:[a-z]\.){2,}[a-z])$"
)
# Así empieza una frase, y no un apellido.
_NEW_SENTENCE = re.compile(
    r"[\s)]*(?:(?:(?:el|la|las|los|una?)\s+)?(?:pol(?:igono|\.)|parc(?:ela|\.)|finca|terreno|olivar\b)"
    r"|(?:es|son|se|est[aeo]s?|estan|su|sus|en|con|tiene|cuenta|dispone|consta|posee|mide|ocupa"
    r"|vendo|venta|superficie|cabida|situad[oa]|ubicad[oa]|sit[oa]|inscrit[oa]|referencia)\b)",
    re.I,
)


def _joined(plain: str) -> str:
    """``plain`` con cada sociedad y cada carretera en una palabra, sin cambiar el largo."""

    def company(m: re.Match) -> str:
        if not m["end"]:
            return m[0] if " " in m[0] else m[0].replace(".", "_")
        name = re.sub(r"[ .]", "_", m[0][: -len(m["end"])])
        return name + ("_" * len(m["end"]) if _COMPANY_GOES_ON.match(plain, m.end()) else m["end"])

    return _ROAD.sub(lambda m: re.sub(r"[ -]", "_", m[0]).lower(), _COMPANY.sub(company, plain))


def _ends_sentence(joined: str, dot: int) -> bool:
    """Si el punto que está en ``dot`` acaba la frase. ``joined``, sin tildes y con mayúsculas."""
    before = joined[max(0, dot - 40) : dot]
    low = before.lower()
    if _GOES_ON.match(joined, dot + 1) or (_TITLE.search(low) and not _LETTER_D.search(low)):
        return False
    if not _INITIAL.search(before):
        return True
    if _UNSURE.search(low):
        return bool(_NEW_SENTENCE.match(joined, dot + 1))
    return bool(_NOT_INITIAL.search(low))


def _one_space(m: re.Match) -> str:
    """Un espacio; ``\\n`` si ahí acababa un renglón y ``\\f`` si había una línea en blanco."""
    breaks = len(re.findall(r"\r\n?|[\n\v\f\x85\u2028\u2029]", m[0]))
    return " " if not breaks else "\n" if breaks == 1 else "\f"


def _without_borders(text: str) -> str:
    """``text`` en minúsculas y sin tildes, con cada lindero o finca ajena cambiado por un «;»."""
    plain = _unaccent(re.sub(r"\s+", _one_space, text.strip()))
    joined = _joined(plain)
    t, out, start = plain.lower(), "", 0
    in_list = after_label = False
    sides = len({m[0][0] for m in _SIDE_COLON.finditer(t)}) > 1
    for m in re.finditer(r"[.!?\n\f]|$", joined):
        if m[0] == "." and not _ends_sentence(joined, m.start()):
            continue
        s, start = t[start : m.end()], m.end()
        found = [None if after_label else _STARTS_WITH_SIDE.match(s), _BORDER.search(s)]
        found += [_FRONT.search(s), _SIDE_COLON.search(s) if sides else None]
        border = min(filter(None, found), key=re.Match.start, default=None)
        colon = s.rstrip().endswith(":")
        # «Orientación:» y, en el renglón siguiente, «Sur».
        after_label = colon and not border
        out += ";" if in_list else s[: border.start()] + ";" if border else s
        # «Linda con:» y, debajo, un vecino por renglón hasta la línea en blanco.
        in_list = (in_list or bool(border and colon)) and m[0] != "\f"
    return _OTHER_PLOT.sub(";", out)


def polygon_parcel_from_text(text: str) -> list[tuple[str, str, bool]]:
    """Pares ``(polígono, parcela, explícito)`` del texto, en cifra o en letra.

    ``"polígono 2, parcelas 94, 150 y 151"`` da tres pares.

    ``explícito`` es False si falta la palabra «polígono»: es una pista, no una
    declaración. Los números de un plano de parcelación («parcela nº 13 del
    plano») no cuentan, porque no van con un polígono numerado. Las que se dan como
    lindero, tampoco: son del vecino.
    """
    return _cites(_without_borders(text or ""))


def areas_from_text(text: str, least: float = 2000.0) -> list[float]:
    """Todas las superficies en m² o hectáreas de la finca, sin repetir y sin sumarlas."""
    t, found = _area_text(_without_borders(text or "")), []
    for m in _QTY_RE.finditer(t):
        value = (_num(m["n"]) or 0) * _FACTOR[_unit_kind(m["u"])]
        if value >= least and not _of_parent(t, m.start()):
            found.append(round(value, 2))
    return list(dict.fromkeys(found))


# «Junto al polígono 5», «a 5 minutos del polígono 2»: el de otra finca.
_NEAR_POLYGON = re.compile(
    r"\b(?:junto|cerca|cercan[oa]|proxim[oa]|pegad[oa]|frente|lado|minutos|km|metros|desde|hasta)"
    r"(?:\s+(?:al?|del?|el|los|las?))*\s*$"
)
_FACTORIES = re.compile(r"\s*(?:industrial|empresarial|ganadero|comercial)")
# «Polígonos 3, 4 y 5.»: la lista, solo si cierra ahí.
_MORE_POLYGONS = r"((?:\s*(?:,|y)\s*\d{1,3})+(?=\s*(?:[.;:)]\D|[.;:)]?$)))?"


def polygons_from_text(text: str) -> set[int]:
    """Los polígonos que da el texto cuando no dice la parcela («Polígono 37. Finca…»)."""
    if polygon_parcel_from_text(text):
        return set()
    clean, found = _without_borders(text or ""), []
    for m in re.finditer(rf"{_POL_RE}[\s,]*{_NUM_RE}{_MORE_POLYGONS}", clean):
        if not _NEAR_POLYGON.search(clean[: m.start()]) and not _FACTORIES.match(clean, m.end()):
            found += [m[1], *re.findall(r"\d+", m[2] or "")]
    return {int(n) for x in found if (n := _num(x)) and 0 < n < 1000}


def neighbours_from_text(text: str) -> list[tuple[str, str]]:
    """``(polígono, parcela)`` de las parcelas catastrales que el texto da como lindero.

    ``"Linda: norte, parcelas 282 y 281 del polígono 35"`` da dos. Sin su polígono no
    cuentan: suelen ser números del plano de una parcelación.
    """
    own = {c[:2] for c in polygon_parcel_from_text(text)}
    plain = _OTHER_PLOT.sub(";", _unaccent(re.sub(r"\s+", " ", text or "")).lower())
    return [(a, b) for a, b, sure in _cites(plain, borders=True) if sure and (a, b) not in own]


def _cites(t: str, borders: bool = False) -> list[tuple[str, str, bool]]:
    found: list[tuple[str, str, bool]] = []
    for m in _CITED_TXT.finditer(t):
        pol1, many1, many2, pol2, pol3, par3, par4, pol4 = m.groups()
        many = many1 or many2
        numbers = re.findall(r"\d+", many) if many else [par3 or par4]
        if not borders and len(numbers) > 1 and _SIDE_WITH_LIST.search(t[: m.start()]):
            continue
        found += [(pol1 or pol2 or pol3 or pol4, n, True) for n in numbers]
    found += [(*m.groups(), False) for m in _BARE_TXT.finditer(t)]
    if address := _ADDRESS_TXT.match(t):
        found.append((*address.groups(), False))
    out: list[tuple[str, str, bool]] = []
    for a, b, explicit in found:
        pol, par = _num(a), _num(b)
        if not pol or not par or pol >= 1000 or par >= 100_000:
            continue
        pair = (str(int(pol)), str(int(par)))
        if pair not in [x[:2] for x in out]:
            out.append((*pair, explicit))
    return out


# ── Pistas de ubicación: topónimos y linderos ────────────────────────
#
# Primera versión, por reglas, de la «ficha de pistas» del verificador. Los
# textos registrales siguen fórmulas fijas («al sitio de…», «pago llamado…»,
# «Linda: norte, camino…»); los anuncios de portales, no (para esos se usará
# el modelo de lenguaje). El benchmark mide qué parte de la verdad recogen.

# Marcadores tras los que viene el nombre de un lugar.
_TOPO_INTRO = re.compile(
    r"\b(?:(?:paraje|sitios?|pagos?|partido|lugar|diputaci[oó]n|caser[ií]o|aldea|barriada)"
    r"(?:\s+(?:llamad[oa]s?|denominad[oa]s?|conocid[oa]s?\s+(?:como|por)))?"
    r"|llamad[oa]s?|denominad[oa]s?|conocid[oa]s?\s+(?:como|por)|en\s+realidad"
    r"|sit[ao]s?\s+en|situad[ao]s?\s+en)"
    r"(?:\s+(?:de\s+los|de\s+las|de\s+la|del|de|el|la|los|las))?\s+",
    re.I,
)
# Palabras que forman parte del propio nombre («Cortijo de los Almendrillos»).
_TOPO_HEAD = re.compile(
    r"\b(?:cortij(?:o|ada)|hacienda|dehesa|haza|huerta|vega|cerro|loma|molino|venta|"
    r"cañada|canada|barranco|rambla|fuente)\s+(?:de\s+los|de\s+las|de\s+la|del|de)\s+",
    re.I,
)
# Dónde acaba el nombre.
_TOPO_END = re.compile(
    r"[,.;:()\n\d]|\s(?:de\s+cabida|con|que|en|sit[ao]|situad[ao]|en\s+t[ée]rmino|t[ée]rmino|"
    r"del\s+t[ée]rmino|de\s+este\s+t[ée]rmino|linda|lindando|superficie|procedente|inscrita|"
    r"tiene|mide|ocupa|compuesta|equivalentes?|y\s+sobre|sobre|"
    r"(?:y\s+)?(?:al|por\s+el)\s+(?:norte|sur|este|oeste|levante|poniente|saliente|mediod[ií]a))\b",
    re.I,
)
_TOPO_ALT = re.compile(
    r"\s+(?:o|y)\s+(?:tambi[ée]n\s+)?(?:(?:conocid[oa]|llamad[oa]|denominad[oa])\s+"
    r"(?:como|por)\s+)?(?:(?:el|la|los|las)\s+)?",
    re.I,
)
_TOPO_LEAD = re.compile(r"^(?:(?:el|la|los|las|de|del)\s+)+", re.I)
_TOPO_TRAIL = re.compile(r"(?:\s+(?:de|del|la|las|los|el|y|o|en|a|al))+$", re.I)
_GENERIC = {
    "TIERRA", "TIERRAS", "SECANO", "REGADIO", "LABOR", "OLIVAR", "OLIVOS", "CARRETERA",
    "CAMINO", "TERMINO", "MUNICIPAL", "FINCA", "PARCELA", "SUERTE", "RUSTICA", "CABIDA",
    "DICHO", "DICHA", "MISMO", "MISMA", "PRESENTE", "ESTE", "ESTA", "CAMPO", "TRANCE",
    "PEDAZO", "TROZO", "HAZA", "DEHESA", "CORTIJO", "HACIENDA", "HUERTA", "VEGA", "CERRO",
    "LOMA", "MONTE", "PLANO", "PARCELACION", "POLIGONO",
}  # fmt: skip


def _significant(name: str) -> list[str]:
    words = _deaccent(name).upper().split()
    return [w for w in words if len(w) >= 4 and w not in _GENERIC]


def toponyms_from_text(text: str, limit: int = 8) -> list[str]:
    """Nombres de lugar del texto: parajes, pagos, sitios, cortijos…

    ``"al sitio de LOS POZUELOS"`` → ``["LOS POZUELOS"]``; ``"pago llamado Haza
    del Mojón o también conocido por el Hoyo de Montoya"`` → ``["Haza del Mojón",
    "Hoyo de Montoya"]``. Descarta lo genérico («tierra de secano»).
    """
    if not text:
        return []
    t = " ".join(text.split())
    found: list[tuple[int, str]] = []
    for rx, keep_marker in ((_TOPO_INTRO, False), (_TOPO_HEAD, True)):
        for m in rx.finditer(t):
            start = m.start() if keep_marker else m.end()
            tail = t[m.end() :]
            end = _TOPO_END.search(tail)
            body = tail[: end.start()] if end else tail
            name = (t[start : m.end()] if keep_marker else "") + body
            for alt in _TOPO_ALT.split(name):
                alt = _TOPO_TRAIL.sub("", alt.strip())
                if not keep_marker:
                    alt = _TOPO_LEAD.sub("", alt)
                alt = " ".join(alt.split()[:6]).strip(" -")
                if alt and _significant(alt):
                    found.append((m.start(), alt))
    out: list[str] = []
    seen: set[str] = set()
    for _, name in sorted(found):
        key = " ".join(_significant(name))
        if key not in seen:
            seen.add(key)
            out.append(name)
    return out[:limit]


_RUMBO = {
    "NORTE": "N", "SUR": "S", "MEDIODIA": "S", "ESTE": "E", "LEVANTE": "E", "SALIENTE": "E",
    "NACIENTE": "E", "OESTE": "O", "PONIENTE": "O", "NORESTE": "NE", "NOROESTE": "NO",
    "SURESTE": "SE", "SUROESTE": "SO",
}  # fmt: skip
_LINDE_TIPOS = (
    ("termino", r"t[ée]rminos?\s+(?:municipal|de)|junta\s+de\s+los\s+t[ée]rminos|l[ií]mite"),
    ("carretera", r"carretera|ctra|autov[ií]a|autopista"),
    ("camino", r"camino|vereda|senda|ca[ñn]ada|cordel|colada|v[ií]a\s+pecuaria|carril"),
    ("agua", r"arroyo|r[ií]o|rambla|barranco|acequia|canal|cauce|regajo"),
    ("ferrocarril", r"ferrocarril|v[ií]a\s+f[ée]rrea"),
    ("calle", r"calle|avenida|plaza"),
    ("parcela", r"parcela|finca|resto|tierras?|otra|suerte|haza"),
)


def linderos_from_text(text: str) -> list[dict]:
    """Linderos del texto: ``[{rumbo, tipo, texto}]``.

    ``rumbo``: N, NE, E, SE, S, SO, O, NO o ``"rel"`` (frente, fondo,
    derecha…). ``tipo``: camino, carretera, agua, termino, ferrocarril, calle,
    parcela u otro. Los nombres de personas ya deberían venir anonimizados.
    """
    from .pii import LINDA_RE, SEGMENT_RE, SPLIT_RE

    out: list[dict] = []
    for clause in LINDA_RE.finditer(text or ""):
        for part in SPLIT_RE.split(clause.group(2)):
            m = SEGMENT_RE.match(part or "")
            if not m:
                continue
            words = re.findall(r"[A-Z]+", _deaccent(m.group(1)).upper())
            rumbo = next((_RUMBO[w] for w in reversed(words) if w in _RUMBO), "rel")
            desc = " ".join(m.group(2).split()).strip(" ,;.")
            tipo = next(
                (k for k, rx in _LINDE_TIPOS if re.search(rf"\b(?:{rx})", desc, re.I)),
                "parcela" if "[PERSONA]" in desc else "otro",  # tierras de un colindante
            )
            out.append({"rumbo": rumbo, "tipo": tipo, "texto": desc[:120]})
    return out
