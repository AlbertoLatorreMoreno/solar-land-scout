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

Antes de mirar nada, el texto se normaliza (NFC, guiones y espacio duro corrientes), y así
sale.

Es una heurística: reduce mucho la exposición, pero no garantiza un 100 %.
"""

from __future__ import annotations

import re
import unicodedata
from itertools import pairwise

from .geo.municipios import municipio_oficial, palabras_municipio

# DNI/NIF (7 u 8 cifras + letra), NIE (X/Y/Z + 7 cifras + letra) y CIF de sociedades (letra +
# 7 dígitos + control), en mayúscula o minúscula y con puntos, espacios o guiones. Cuál de los
# hallados lo es de verdad lo dice :func:`_nif`.
_NIF_END = r"(?P<sep>\.\s?|\s?-?\s?)(?P<letter>[A-HJ-NP-TV-Z])\b"
_NIF_RE = re.compile(
    r"(?:\b|(?<=DNI)|(?<=NIF)|(?<=NIE))(?:"
    r"(?P<nie>[XYZ])(?P<gap>\s?-?\s?)(?P<n>\d([ .-]?)\d{3}\4\d{3})" + _NIF_END + r"|"
    r"(?P<dni>\d{1,2}\.?\d{3}\.?\d{3}|(?<!\d[ .-])\d{1,2}([ -])\d{3}\8\d{3})"
    + _NIF_END.replace("sep", "sep2").replace("letter", "letter2")
    + r"|(?P<cif>[ABCDEFGHJNPQRSUVW]-?\d{7}-?[0-9A-J])\b)",
    re.I,
)
# La cifra o las dos con que empieza un teléfono, con el 34 pegado o sin él.
_PHONE_HEAD_RE = re.compile(r"(?:(?<!\d)|(?<=34))[6-9](?:[\s./()-]*\d)?(?=[\s./()-]+$)")
# «Entre 1.000.000 y 1.500.000 €», «2.800.000 a convenir»: la «y», la «a» o la «e» sueltas son una
# palabra, aunque coincidan con la letra de control, si la cifra es redonda y la frase sigue, o si
# es de siete y sigue otro número. Tras «DNI» son siempre la letra.
_AFTER_LETTER_RE = re.compile(r"[^\S\r\n]+(?:(?P<number>\d)|(?i:convenir|negociar)\b|(?P<word>\w))")
_NIF_LABEL_RE = re.compile(
    r"\b(?:d\.?\s?n\.?\s?i|n\.?\s?i\.?\s?[fe])\b[\s.:]*(?:n[ºo°.]*|n[uú]m(?:ero)?)?[\s.:]*$", re.I
)
_CONTROL = "TRWAGMYFPDXBNJZSQVHLCKE"
_IBAN_RE = re.compile(r"\bES\d{2}(?:[ -]?\d{4}){5}\b", re.I)
# Sin tope en lo de delante de la «@», una tira larga de cifras y puntos tarda segundos.
_EMAIL_RE = re.compile(r"\b[\w.+-]{1,64}@[\w-]+\.[\w.-]+\b")


def _is_control(digits: str, letter: str) -> bool:
    return _CONTROL[int(digits) % 23] == letter.upper()


def _is_conjunction(m: re.Match, digits: str, sep: str, letter: str) -> bool:
    goes_on = _AFTER_LETTER_RE.match(m.string, m.end())
    if not (goes_on and sep.isspace() and letter in "aeyAEY"):
        return False
    if m.group("nie") and not (m.group("nie") in "yY" and m.group("gap").isspace()):
        return False
    if _NIF_LABEL_RE.search(m.string, max(0, m.start() - 20), m.start()):
        return False
    if digits.endswith("000"):
        return letter.islower() or not goes_on["word"]
    return len(digits) == 7 and letter.islower() and bool(goes_on["number"])


def _nif(m: re.Match) -> str:
    """La marca, o lo hallado tal cual si es un importe, una medida o una conjunción."""
    if m.group("cif"):
        return ID
    nie, number = m.group("nie"), m.group("n") or m.group("dni")
    sep = m.group("sep") if nie else m.group("sep2")
    letter = m.group("letter") or m.group("letter2")
    digits = re.sub(r"\D", "", number)
    # Pegada, una unidad («1.345.600e»); separada, una conjunción («25.000.000 a convenir»).
    unit = not sep and letter in "ehm"
    word = sep.isspace() and letter in "aey"
    if _is_conjunction(m, digits, sep, letter):
        return m.group()
    # «12345678. Z» es un DNI; «25.000.000. A 3 km», no: ahí acaba la frase.
    if len(sep) == 2 and sep[0] == ".":
        whole = len(digits) == 8 or _NIF_LABEL_RE.search(
            m.string, max(0, m.start() - 20), m.start()
        )
        if not (whole and _is_control(digits, letter)):
            return m.group()
    if nie:
        # «Entre 900.000 y 1.345.600e»: la «y» suelta también es una conjunción.
        if not (nie == "y" and m.group("gap").isspace() and (unit or word)):
            return ID
        if _is_control("1" + digits, letter):
            return ID
        return nie + m.group("gap") + ID if _is_control(digits, letter) else m.group()
    # «95 2123456 y tardes»: el final de un teléfono, que se tapa luego entero.
    if sep.isspace() and letter in "aeyAEY":
        head = _PHONE_HEAD_RE.search(m.string[max(0, m.start() - 20) : m.start()])
        if head and len(re.sub(r"\D", "", head.group()) + digits) == 9:
            return m.group()
    if _is_control(digits, letter):
        return ID
    if len(digits) == 7:
        return m.group()
    if unit and re.search(r"[ .]", number):
        return m.group()
    if word and digits.endswith("000"):
        return m.group()
    # «Parcelas 12 345 678 y 900».
    if " " in number and sep.isspace() and letter in "aeyAEY":
        return m.group()
    return ID


# Teléfonos: nueve cifras que empiezan por 6, 7, 8 o 9 (o nueve cualesquiera tras +34 o 0034),
# con la agrupación y los separadores que sean. La coma, los dos puntos y el «+» no separan. No
# lo son los números seguidos, que son una lista de parcelas («612-613-614», «612-13-14-15»),
# también detrás de su polígono («8/1612-1613»), los importes y superficies, ni las cifras de
# una referencia catastral.
_PART = r"(?:\(\d{1,4}\)|\[\d{1,4}\]|\d+)"
_SEP = r"(?:(?:[^\S\r\n]|[-./)\]·•_|*#'’…]|[(\[](?!\d{1,4}[)\]]))+|\s{1,3}(?:\.\s{0,3})?|(?<=[\])])|(?=[(\[]))"
_PART_RE = re.compile(_PART)
_RUN_RE = re.compile(rf"{_PART}(?:{_SEP}{_PART})*")
# También el número de un enlace de WhatsApp, que lleva el 34 sin «+».
_PREFIX_RE = re.compile(
    r"(?:(?<!\d)\(?(?:\+|00)\s?\(?34|(?:wa\.me/|phone=)34)[\s\-./()·]{0,9}(?=[\d(\[])"
)
# Referencia catastral urbana, de diseminado o rústica, también partida en bloques y en
# minúscula. La letra de sector no puede ser una conjunción: «CP 29001 y 952 123456». Con «a» no
# hay duda: las ocho cifras que la siguen no son las nueve de un teléfono. En una fila de
# referencias, las primeras pueden quedarse en siete cifras («9872023,9872024VH…»).
_CADASTRE_RE = re.compile(
    r"(?<![^\W_])(?:\d{7}[ -]?[A-Z]{2}\d{4}"
    # «9872023 VH 5797 S», pero no «952123456 de 1200 a 1300».
    r"|\d{7}[ ./-]{1,3}(?!de|en|ha|el|la|al|se|su|no|si)[A-Z]{2}[ ./-]{0,3}\d{4}[ ./-]{0,3}[A-Z]\b"
    r"|\d{9}[A-Z]{2}\d{2}[A-Z]"
    r"|\d{5}[A-Z]\d{8}"
    r"|\d{2}[ -]?\d{3}[ ./-]{0,3}[A-DF-NP-XZ][ ./-]{0,3}\d{3}[ ./-]{0,3}\d{5}(?!\d)"
    r"|(\d{4})\d{3}[,;]\s?(?=(?:\d{7}[,;]\s?)*\1\d{3,5}[A-Z]{2}\d{2}))",
    re.I,
)
# Una fecha o un par de coordenadas no son un teléfono aunque sumen nueve cifras.
_NOT_PHONE_RE = re.compile(
    r"(?<!\d)(?:0?[1-9]|[12]\d|3[01])([-/.])(?:0?[1-9]|1[0-2])\1(?:19|20)\d\d(?!\d)"
    r"|(?<![\d.,])-?\d{1,2}[.,]\d{4,}(?:\s*[,;]\s*|\s+)-?\d{1,2}[.,]\d{4,}(?!\d)"
)
# Un intervalo de importes sin unidad. El grupo es el primer importe.
_BARE_RANGE_RE = re.compile(
    r"(?<!\d)(?<!\d[ .])([1-9]\d\d \d{3}) - [1-9]\d\d \d{3}(?![ .-]?\d)"
    r"|(?<!\d)(?<!\d[ .])([1-9]\d{0,2} \d00)\s?[-/]\s?[1-9]\d{0,2} \d00"
    r"(?![ .]?\d)(?![/-]\d{3}(?! \d00))"
    r"|(?<!\d)(\d{1,3}['’]000)\s*[-/]\s*\d{1,3}['’]000(?!\d)"
)
# Un importe o una medida con punto de millares, que no se parte: «1.655.123.456»,
# «650.000-700.000». Con más de diez cifras no es ni lo uno ni lo otro.
_DOTTED_RE = re.compile(r"(?<![\d.])\d{1,3}(?:\.\d{3})+(?!\.?\d)")
_DOTTED_DIGITS = 10
_ZEROS_RE = re.compile(r"[ .]000(?!\d)")
_THOUSANDS_RE = re.compile(r"\.\d{3}(?!\d)")
# La unidad detrás de una cifra. Con dos puntos es el rótulo del dato siguiente («Hectáreas: 2»).
# «Metros» no basta: «Tel. 655123456 metros 300».
_UNIT = (
    r"(?P<dec>,\d{1,2})?[^\S\r\n]*"
    r"(?:€|(?:euros?|eur|m\.?2|mts?2|(?P<ha>has?|hect[aá]reas?))\b|m²)(?!\s*:)"
)
_UNIT_RE = re.compile(_UNIT, re.I)
_METRES_RE = re.compile(r"[^\S\r\n]*(?:metros|mts?)\b", re.I)
# «750 000/850 000 €»: un intervalo de importes o de superficies.
_AMOUNT = r"\d{1,3}(?:[ .]\d{3})+"
_AMOUNT_RE = re.compile(_AMOUNT)
_RANGE_RE = re.compile(
    rf"(?<!\d)(?<!\d[ .]){_AMOUNT}(?P<rest>(?:\s?[-/]\s?{_AMOUNT}){{1,3}}){_UNIT}", re.I
)
# Como se escribe casi siempre un teléfono; con «/», también «Parcela 612/125 430».
_USUAL_RE = re.compile(r"\d{3}[ ./-]?\d{3}[ ./-]?\d{3}")
_PARCEL_RE = re.compile(
    r"\b(?:parc(?:elas?)?|pol(?:[ií]g(?:onos?)?)?|fincas?|lotes?|ref(?:erencia)?)\b[\s.:]*"
    r"(?:n[ºo°.]*\s*)?$",
    re.I,
)
# Entre el prefijo de un teléfono y lo demás: «655-123 456», «952 / 123 456», «(952) 123 456».
_PREFIX_GAP_RE = re.compile(r"(?:(?<=\d)(?:-|\s?/\s?|\s-\s)|\)\s?)$")
# Un importe o una medida y otro número, que es otro dato: «650.000. 300 olivos», «65.000 (1200
# olivos)». Con un solo signo en medio podrían ser también un teléfono.
_THOUSANDS = r"\d{{1,3}}(?:(?P<{0}>[ .'])\d{{3}})(?:(?P={0})\d{{3}})*"
_AMOUNT_FIRST_RE = re.compile(
    rf"(?P<a>{_THOUSANDS.format('s')}|\d{{4,8}})(?P<gap>[^\d]+)"
    rf"(?P<b>{_THOUSANDS.format('t')}|\d+)[)\]]?"
)
_AMOUNT_LAST_RE = re.compile(rf"\d+(?P<gap>[^\d]+)(?P<a>{_THOUSANDS.format('s')}|\d{{4,8}})[)\]]?")
# Lo que anuncia un teléfono: ahí las cifras no son un importe.
_PHONE_LABEL_RE = re.compile(
    r"(?:\b(?:tel(?:[eé]f(?:onos?)?|f)?|tlfn?o?s?|tfn?o?s?|m[oó]vil(?:es)?|whats?app|wasap|informes|contacto"
    r"|llam(?:ar|e|a|en|ad))\b(?:\s+de\s+contacto)?[\s.:]*(?:(?:al|n[ºo°.]*|n[uú]mero)\b[\s.:º°]*)?)[(\[+]*$",
    re.I,
)
# «Polígono catastral 9», «Polígono/Parcela 9», «Polg. 9», «Polígonos 8 y 9».
_POLYGON_RE = re.compile(
    r"\b(?:pol[ií]?g\w*|pol|pgn?o?|plg|p(?=\.))\b\D{0,30}(?:\d{1,3}\s?(?:,|y|-)\s?){0,4}$", re.I
)
# Agrupaciones corrientes: las únicas que se juntan de un renglón a otro.
_SHAPES = {(3, 3, 3), (3, 2, 2, 2), (2, 3, 2, 2), (3, 6), (6, 3), (2, 7)}


def _nine(numbers: list[str], digits: int = 9) -> int:
    """Cuántos de los primeros grupos suman justo ``digits`` cifras (0 si ninguno)."""
    total = 0
    for count, number in enumerate(numbers, 1):
        total += len(number)
        if total >= digits:
            return count if total == digits else 0
    return 0


def _follows(number: str, value: int) -> bool:
    """¿``number`` es el que sigue a ``value``, entero o abreviado a sus últimas cifras?"""
    return str(value + 1).zfill(len(number)).endswith(number)


def _listed(numbers: list[str]) -> set[int]:
    """Posiciones de los números seguidos que juntan nueve cifras o más.

    Cada uno puede ir abreviado a sus últimas cifras: «612-13-14» es 612, 613 y 614. Un número
    de parcela no pasa de cinco cifras: «952123456 952123457» son dos teléfonos.
    """
    listed: set[int] = set()
    joined: set[int] = set()  # escritos enteros dentro de una serie: la suya es la misma
    reach = 0  # fin de la última lista: dentro de ella, empezar otra vez solo sirve cerca del final
    for i, first in enumerate(numbers):
        if len(first) > 5 or i in joined or i + 10 < reach:
            continue
        value, end = int(first), i + 1
        while end < len(numbers) and _follows(numbers[end], value):
            if numbers[end] == str(value + 1):
                joined.add(end)
            value, end = value + 1, end + 1
        if end > i + 1 and sum(map(len, numbers[i:end])) >= 9:
            listed.update(range(i, end))
            reach = max(reach, end)
    return listed


def _cuts_number(text: str, window: list[re.Match], dotted: bytearray) -> bool:
    """¿Los grupos de ``window`` son un trozo de un importe o de una medida con puntos?

    No lo son si van agrupados como un teléfono («243.655-12-34-56», «243.655-123-456») o si
    un espacio los separa del punto («243.655 123 456», «655 123 456.100»).
    """
    start, end = window[0].start(), window[-1].end()
    head, tail = dotted[start], dotted[end]
    gaps = [text[a.end() : b.start()] for a, b in pairwise(window)]
    # «900 000/870 000»: el corte deja fuera unos ceros sueltos. «655 123 456 000» sí es teléfono.
    if gaps and _ZEROS_RE.match(text, end) and gaps[-1] != text[end]:
        if len(gaps) == 1 or len(set(gaps)) > 1:
            return True
    if not (head or tail):
        return False
    # «7238745 - 51.900», «8 128 100-24.900»: el último grupo empieza otra cifra.
    if tail and gaps and len(window[-1].group()) < 3 and (len(gaps) == 1 or gaps[-1] != gaps[-2]):
        return True
    if gaps and ((head and gaps[0].isspace()) or (tail and gaps[-1].isspace())):
        return False
    if sum(gap != "." for gap in gaps) > 1:
        return False
    # Los millares van de tres en tres; solo el primer grupo de un número tiene menos.
    return all(
        len(p.group()) == 3 or (len(p.group()) < 3 and _THOUSANDS_RE.match(text, p.end()))
        for p in window
    )


def _beside_amount(text: str, window: list[re.Match]) -> bool:
    """¿Los grupos de ``window`` son un importe o una medida y otro número («650.000. 300»)?

    Lo son si el importe lleva punto de millares y los separa más que un signo, o si es redondo.
    Con un solo signo, o sin puntos, cuesta más: «655.123 456», «655 123 - 456» y «952 - 123.456»
    son teléfonos. Tras «Tel.» lo son todos.
    """
    start, end = window[0].start(), window[-1].end()
    if _labelled(text, start):
        return False
    m = _AMOUNT_FIRST_RE.fullmatch(text, start, end)
    # Un «059» suelto no es otro dato.
    if m and not re.match(r"0\d", m.group("b")):
        amount, other, gap, sep = m.group("a", "b", "gap", "s")
        dot, wide = sep in (".", "'"), len(gap) > 1 or gap in "/\r\n"
        if amount.endswith("000") and len(other) != 3:
            return True
        if gap != sep and dot:
            # «8.500-12.500», «9.500.500 12», «95.500 1200».
            if wide or m.group("t") == sep or amount.count(sep) > 1 or amount.endswith("000"):
                return True
            if amount.endswith("00") and len(other) != 3:
                return True
        # «65 432-9.280»: dos cifras con millares.
        if gap != sep and m.group("t") and (wide or gap == "-" or m.group("t") == "."):
            return True
        if gap != sep and wide:
            # «65432. 1200 olivos», «65432 (1200 olivos)»: ahí acaba la frase o se abre otra.
            opens = "(" in gap and ")" not in text[end - 1 : end + 1]
            if amount.endswith("00") or opens or re.fullmatch(r"\.\s+", gap):
                return True
        # «8500-12500»: un intervalo sin puntos.
        if amount.isdigit() and amount.endswith("00") and gap == "-":
            return bool(re.fullmatch(r"\d{2,}00", other))
    if m := _AMOUNT_LAST_RE.fullmatch(text, start, end):
        amount, gap, sep = m.group("a", "gap", "s")
        wide = gap != sep and (len(gap) > 1 or gap in "/\r\n")
        if wide and amount.endswith("000"):
            return True
        if sep == "." and wide:
            # «Parcela 612. 125.430», «parcela 612 - 125.430 metros».
            new = "(" in gap or re.fullmatch(r"\.\s+", gap) or _METRES_RE.match(text, end)
            return amount.endswith("00") or bool(new)
        if sep == "." and gap != sep and amount.endswith("000"):
            return bool(_METRES_RE.match(text, end))
    return False


def _labelled(text: str, start: int) -> bool:
    return bool(_PHONE_LABEL_RE.search(text, max(0, start - 40), start))


def _usual(text: str, window: list[re.Match]) -> bool:
    """¿Va agrupado como un teléfono corriente («655-123 456»), y no tras «parcela»?"""
    start, end = window[0].start(), window[-1].end()
    if not _USUAL_RE.fullmatch(text, start, end):
        return False
    return "/" not in text[start:end] or not _PARCEL_RE.search(text, max(0, start - 30), start)


def _in_amount(
    numbers: list[str], gaps: list[str], i: int, end: int, labelled: bool, usual: bool
) -> bool:
    """¿``numbers[i:end]`` pisa la cifra con que acaba ``numbers``, que lleva detrás una unidad?

    Si el teléfono se acaba justo antes, no: «655 123 456 500 m2» son un teléfono y 500 m2.
    """
    if end == len(numbers):
        return True
    start = len(numbers) - 1
    first = max(0, start - 5)  # ninguna cifra con unidad tiene más de seis grupos
    while start > first and len(numbers[start]) == 3 and gaps[start - 1] in (" ", ".", "'"):
        if len(numbers[start - 1]) > 3:
            break
        start -= 1
    if end <= start:
        return False
    # «655-123 456 300 €», «623-412 958 180.000 €»: nadie pide más de cien millones. Ni tras
    # «Tel.» empieza un importe a mitad del teléfono.
    if i < start and numbers[end][0] != "0":
        if labelled or (usual and sum(map(len, numbers[start:])) >= 9):
            return False
    # «750 525 (120 500 m2)»: el paréntesis abre otra cifra.
    if i < start and len(gaps[start - 1]) > 1 and len(set(gaps[i : end - 1])) > 1:
        return True
    # Lo que quedaría fuera no es una cifra («000 €»), o el corte parte los millares.
    return numbers[end][0] == "0" or (i < start and end - start > 1)


def _ranges(text: str) -> list[tuple[int, int, int]]:
    """Intervalos de importes: suben, o bajan entre cifras redondas («850 000/750 000 €»).

    De cada uno, dónde empieza, dónde acaba su primer importe y dónde acaba entero.
    """
    spans = [(m.start(), m.end(m.lastindex), m.end()) for m in _BARE_RANGE_RE.finditer(text)]
    for m in _RANGE_RE.finditer(text):
        amounts = list(_AMOUNT_RE.finditer(text, m.start(), m.end("rest")))
        digits = [re.sub(r"\D", "", a.group()) for a in amounts]
        falls = [int(x) >= int(y) and x[-2:] != "00" for x, y in pairwise(digits)]
        # «180.000 - 655 123-456 300 €»: con un guion solo y bajando, ahí hay un teléfono.
        phone = [
            fall and text[a.end() : b.start()] == "-"
            for fall, (a, b) in zip(falls, pairwise(amounts), strict=True)
        ]
        for k, first in enumerate(amounts[:-1]):
            # «655 123-456 180 000 €» no es un intervalo de 456 millones.
            if not falls[k] and not any(phone[k:]) and max(map(len, digits[k:])) < 9:
                spans.append((first.start(), first.end(), m.end()))
                break
    return spans


def _not_range(text: str, window: list[re.Match], first: int | None) -> bool:
    """¿Es un teléfono aunque pise un intervalo de importes?

    Lo es si lo que parecía el primer importe, que empieza en ``first``, es el final del
    teléfono: tras «Tel.», o con el prefijo pegado a él por un signo («655-123 456 - 180.000 €»).
    ``first`` es None si el teléfono no acaba donde ese importe; entonces solo lo es tras «Tel.»,
    y no en «Contacto 750 000/850 500 €».
    """
    start, end = window[0].start(), window[-1].end()
    labelled = _labelled(text, start)
    if first is None or first <= start:
        round_first = re.match(r"\d+[ .]\d00(?!\d)", text[start:end])
        usual = _USUAL_RE.fullmatch(text, start, end) and "/" not in text[start:end]
        return labelled and (not round_first or bool(usual))
    if labelled:
        return True
    gap = _PREFIX_GAP_RE.search(text, start, first)
    if not gap or gap.group() == "-":
        return bool(gap)
    # «Finca (670) 147 001 - 180.000 €»: el prefijo entre paréntesis no es el número de la finca.
    if gap.group().startswith(")"):
        return not text.endswith("00", start, end)
    # «Parcela 612/125 430 - 180 000 m2» sí es un intervalo, y «519.946 - 217 539 - 865 570 m2».
    if re.search(r"\d[ .']$", text[max(0, start - 2) : start]):
        return False
    parcel = _PARCEL_RE.search(text, max(0, start - 30), start)
    return not parcel and not text.endswith("00", start, end)


def _consecutive(numbers: list[str]) -> bool:
    return all(_follows(n, int(numbers[0]) + k) for k, n in enumerate(numbers[1:]))


def _after_polygon(
    text: str, parts: list[re.Match], numbers: list[str], listed: set[int], i: int, count: int
) -> bool:
    """¿El grupo ``i`` es un polígono y los ``count - 1`` que le siguen, parcelas seguidas?

    Con «polígono» delante, basta con que vayan seguidas («Pol. 9 45 46 47 48»). Sin él, el
    polígono no pasa de dos cifras. Si forman lista, hace falta además que lleven otro separador
    que el del polígono o más cifras que él («80 612-13-14-15»). Sin juntar cifras para ser
    lista, solo tras un polígono de una cifra, que con cuatro por parcela u otro separador no es
    como se agrupa un teléfono («8/1612-1613», «9/45-46-47-48»).
    """
    if len(numbers[i]) > 3 or i + 2 >= len(numbers):
        return False
    before = max(0, parts[i].start() - 45), parts[i].start()
    if _POLYGON_RE.search(text, *before) and not _PHONE_LABEL_RE.search(text, *before):
        return count > 2 and _consecutive(numbers[i + 1 : i + count])
    if len(numbers[i]) == 3:
        return False
    first, second = (text[a.end() : b.start()].strip() for a, b in pairwise(parts[i : i + 3]))
    if {i + 1, i + 2} <= listed:
        return first != second or len(numbers[i]) < len(numbers[i + 1])
    rest = numbers[i + 1 : i + count]
    if len(numbers[i]) > 1 or len(rest) < 2 or not _consecutive(rest):
        return False
    return len(rest[0]) == 4 or (len(rest[0]) < 4 and first != second)


def _phone_spans(text: str) -> list[tuple[int, int]]:
    spans = []
    for m in _PREFIX_RE.finditer(text):
        if run := _RUN_RE.match(text, m.end()):
            parts = list(_PART_RE.finditer(text, *run.span()))
            if count := _nine([p.group().strip("()[]") for p in parts]):
                spans.append((m.start(), parts[count - 1].end()))
    prefixes = bytearray(len(text) + 1)
    for a, b in spans:
        prefixes[a:b] = b"\1" * (b - a)
    # Por posición, para que una tira larga no se mire entera a cada paso.
    barred, dotted = bytearray(len(text) + 1), bytearray(len(text) + 1)
    barriers = [m.span() for r in (_NOT_PHONE_RE, _CADASTRE_RE) for m in r.finditer(text)]
    ranged, firsts = bytearray(len(text) + 1), {}
    for a, b in barriers:
        barred[a:b] = b"\1" * (b - a)
    for a, first_end, b in _ranges(text):
        ranged[a:b] = b"\1" * (b - a)
        firsts[first_end] = a
    for m in _DOTTED_RE.finditer(text):
        if len(m.group().replace(".", "")) <= _DOTTED_DIGITS:
            dotted[m.start() + 1 : m.end()] = b"\1" * (len(m.group()) - 1)
    for run in _RUN_RE.finditer(text):
        parts = list(_PART_RE.finditer(text, *run.span()))
        numbers = [p.group().strip("()[]") for p in parts]
        gaps = [text[a.end() : b.start()] for a, b in pairwise(parts)]
        measured = _UNIT_RE.match(text, parts[-1].end())
        # «655123456,3 ha»: con coma, solo una cifra de tres en tres y que no sean hectáreas.
        apart = bool(measured and measured["dec"]) and (
            len(numbers[-1]) != 3 or (bool(measured["ha"]) and numbers[-1] != "000")
        )
        listed = _listed(numbers)
        covered: set[int] = set()
        found, partial = [], []
        # Todo lo que pueda ser teléfono; abajo se elige entre los que se pisan.
        for i, number in enumerate(numbers):
            # El 34 pegado, sin «+»: «34655 12 34 56».
            prefixed = len(number) > 2 and number[:2] == "34" and number[2] in "6789"
            if not prefixed and number[0] not in "6789":
                continue
            count = _nine(numbers[i : i + 11], 11 if prefixed else 9)
            if not count:
                continue
            end = i + count
            window = parts[i:end]
            if any(any(barred[p.start() : p.end()]) for p in window):
                continue
            if any(any(ranged[p.start() : p.end()]) for p in window):
                if not _not_range(text, window, firsts.get(window[-1].end())):
                    continue
            if measured and not (apart and end == len(numbers)):
                labelled = _labelled(text, window[0].start())
                if _in_amount(numbers, gaps, i, end, labelled, _usual(text, window)):
                    continue
            inner = gaps[i : end - 1]
            if any("\n" in gap or "\r" in gap for gap in inner):
                if tuple(map(len, numbers[i:end])) not in _SHAPES:
                    continue
            if (
                _cuts_number(text, window, dotted)
                or _beside_amount(text, window)
                or _after_polygon(text, parts, numbers, listed, i, count)
            ):
                continue
            inside = [k in listed for k in range(i, end)]
            if not any(inside):
                found.append(range(i, end))
                covered.update(range(i, end))
            elif not all(inside[:2]):  # si la lista sigue, se conserva
                partial.append(range(i, end))
        # Lo que pisa una lista solo se tapa si lleva cifras de fuera aún sin tapar.
        found += [groups for groups in partial if set(groups) - listed - covered]
        ends = {g.start: g.stop for g in found}
        even = {i for i, stop in ends.items() if len(set(gaps[i : stop - 1])) < 2}
        # De izquierda a derecha y sin compartir cifras: tras un teléfono se mira de nuevo.
        done = 0
        for g in sorted(found, key=lambda g: g.start):
            start, end = parts[g.start].start(), parts[g.stop - 1].end()
            if g.start < done or any(prefixes[start:end]):
                continue
            # «Parcela 612 655 123 456»: el número de la parcela y el teléfono, si detrás de él no
            # hay más cifras o empieza otra frase o renglón («parcela 612 655 123 456. 3 olivos»).
            k = g.start + 1
            stop = ends.get(k, 0)
            alone = stop == len(parts) or (
                k in even and gaps[stop - 1] != gaps[k] and re.search(r"..|\n", gaps[stop - 1])
            )
            if alone and k < g.stop and len(numbers[g.start]) <= 3:
                if _PARCEL_RE.search(text, max(0, start - 30), start):
                    continue
            # «Parcela 612 - 655 123 456»: de dos que se pisan, el de separador parejo.
            if g.start not in even and not _labelled(text, start):
                if any(k in even and gaps[k - 1][-1:].isspace() for k in g[1:]):
                    continue
            spans.append((start, end))
            done = g.stop
    return spans


def _redact_phones(text: str) -> str:
    out, last = [], 0
    for start, end in sorted(_phone_spans(text)):
        if start >= last:
            out.append(text[last:start] + "[TELEFONO]")
        last = max(last, end)
    out.append(text[last:])
    return "".join(out)


# Mayúsculas, con cualquier acento («Àngels», «Òdena»).
_UP = "A-ZÀ-ÖØ-Þ"
# El nombre sigue detrás de un punto si va una mayúscula, con o sin «de la», y no abre otro dato.
_MORE_NAME = (
    r"(?=\s*(?:(?i:de|del|la|las|los)\s+)*"
    r"(?!(?i:pol[ií]gonos?|parcelas?|parc|paraje|pje|pago|partido|sitio|superficie|cabida|finca"
    r"|linda|ref)\b|(?i:pol)\.)"
    rf"(?-i:[{_UP}]))"
)
# Abreviaturas de nombres y apellidos con su punto o su «ª»: «Fco.», «M.ª», «Rguez.». El punto
# final solo es suyo si el nombre sigue o le sigue otro («Fco. y Ana»); si no, cierra la frase.
_ABBR_DOT = rf"\.(?:{_MORE_NAME}|(?=\s+(?i:y|e|o)\s))"
_ABBR = (
    rf"(?=[{_UP}])(?i:M\.?ª(?!(?-i:[a-zà-ÿ]))(?-i:{_ABBR_DOT})?"
    r"|(?:Ma|Fco|Fca|Fdo|Franc|Vte|Manl|Joaq|Anto|Ant|Jn|Jse|Fdez|Fdz|Glez|Gzlez|Rguez|Rodz|Hdez|Dguez|Mnez|Mtnez|Mtz"
    rf"|F\.?º|Ant\.?º|Gª){_ABBR_DOT})"
)
# «PÉREZ GARCÍA, JUAN»: el nombre de pila tras la coma. Con la lista de los más
# corrientes, porque ahí también puede venir un pueblo («…, Antequera»).
_GIVEN_NAMES = frozenset(
    """antonio manuel josé jose francisco juan david javier daniel jesús jesus carlos
    alejandro miguel rafael pedro ángel angel pablo fernando sergio jorge alberto luis álvaro
    alvaro diego adrián adrian raúl raul enrique ramón ramon vicente andrés andres joaquín
    joaquin santiago eduardo víctor victor roberto ignacio salvador cristóbal cristobal
    sebastián sebastian emilio julián julian agustín agustin tomás tomas gabriel mariano
    alfonso domingo felipe ricardo maría maria carmen josefa isabel ana dolores pilar teresa
    rosa francisca antonia lucía lucia cristina laura marta elena mercedes concepción
    concepcion encarnación encarnacion rosario juana manuela inmaculada remedios victoria
    ángeles angeles amparo margarita catalina""".split()
)
# Otros menos corrientes. Solo cuentan con un apellido detrás y donde se espera a una persona.
_FIRST_NAMES = _GIVEN_NAMES | frozenset(
    """adela adolfo agustina alfredo alicia amalia amelia ángela angela araceli arturo ascensión
    ascension asunción asuncion aurelio aurora bartolomé bartolome beatriz benito bernardo blas
    césar cesar cecilia clara clemente consuelo dionisio elisa elvira emilia encarna ernesto
    esperanza esteban eugenia eugenio eulalia eusebio eva fátima fatima federico felisa fermín
    fermin gerardo germán german gloria gonzalo gregorio guillermo héctor hector hilario inés ines
    irene isidoro isidro iván ivan jaime jerónimo jeronimo josefina juliana julia julio leonardo
    leonor lorenzo lourdes luciano luisa magdalena marcelino marcos marta martín martin mateo
    matías matias matilde maximino micaela modesto mónica monica natividad nicolás nicolas nuria
    óscar oscar pascual patricio paula paulino petra plácido placido purificación purificacion
    rafaela raimundo ramona raquel rogelio román roman rosalía rosalia rubén ruben samuel saturnino
    severiano silvia simón simon sofía sofia soledad susana teodoro tiburcio trinidad valentín
    valentin valeriano ventura verónica veronica vicenta virginia virtudes yolanda""".split()
)
# «Nombre: JUAN Apellidos: GARCIA LOPEZ» y variantes («Titular: …»). El punto de las
# iniciales que abren el campo («J. Gil»), las que siguen a un nombre de pila («Juan M. Gil»)
# y el de las abreviaturas no lo cierran.
_NAME_FIELD_RE = re.compile(
    r"(?P<k>\b(?:Nombre|Apellidos|Titular(?:es)?|Raz[oó]n social|Propietari[oa]s?)\s*:\s*)"
    rf"(?P<v>(?:\b(?-i:[{_UP}])\.\s*(?=(?-i:[{_UP}])))*"
    rf"(?:\b(?:{'|'.join(sorted(_GIVEN_NAMES))})\s+(?-i:[{_UP}])\.{_MORE_NAME}"
    # Una abreviatura sin punto ya la recorre «[^:\n]»: por dos caminos, el tiempo se dispara.
    rf"|\b(?=[\wªº]{{1,8}}\.)(?-i:{_ABBR})|[^:\n])*?)"
    r"(?=\s*(?:Apellidos|N\.?\s?I\.?\s?F|D\.?\s?N\.?\s?I|Titular de|Nombre|CIF|$|\n|[.;]))",
    re.I,
)

_DIRECTIONS = (
    r"norte|sur|este|oeste|levante|poniente|saliente|mediod[ií]a|naciente|"
    r"noreste|noroeste|sureste|suroeste|frente|fondo|derecha|izquierda|espalda"
)
_INITIAL_SIDE = r"(?-i:[NS][EO]?|[EO])(?=\s*:\s*(?:[^\W\d]|\[))"  # «N: camino; S: …»
# Arranque de un lindero: «al norte», «por el sur», «y al oeste»…
_LEAD = rf"(?:y\s+)?(?:al\s+|por\s+el\s+)?(?:{_DIRECTIONS}|{_INITIAL_SIDE})"
# Cláusula de linderos: desde «Linda/Lindando/Linderos» (o desde una frase que
# empieza por «NORTE, …» o «N: …; S: …» sin esa palabra) hasta el punto final. «Colinda»,
# «limita» y «confronta», solo si les sigue un rumbo. Un punto seguido
# de otra dirección («… NORTE, X. SUR, Y.») no cierra la cláusula.
_LINDA_RE = re.compile(
    rf"(\bLind(?:a|an|ando|eros?)\s*:?|\b(?:colind|limit|confront)(?:an?|ando)\b(?=[\s:,]*{_LEAD}\b)"
    rf"|(?<=[.;:])\s*(?=(?:al\s+)?(?:{_DIRECTIONS})\s*[,:])"
    rf"|(?:^|(?<=[.;:]))\s*(?={_INITIAL_SIDE}[^.\n]{{0,300}}?[;,]\s*{_INITIAL_SIDE}))"
    rf"(.*?)(?=(?<!\bpol)(?<!\bparc)(?<!\bctra)\.\s(?!\s*{_LEAD}\s*[,:])|\.$|$)",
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
    r"vi[ñn]a|cortijo|era|zona|urbanizaci[oó]n|solar|edificio|casa|nave|embalse|pantano|regajo|"
    r"parcelas|fincas)\b|\b(?:pol|parc)\b\.?\s*(?:n[ºo°.]*\s*)?\d",
    re.I,
)

PERSON = "[PERSONA]"
ID = "[NIF]"

# Los usa también ``textparse.linderos_from_text``: anonimizar y localizar
# necesitan partir los linderos de la misma manera.
LINDA_RE, SPLIT_RE, SEGMENT_RE = _LINDA_RE, _SPLIT_RE, _SEGMENT_RE

# Una palabra que empieza por mayúscula (en un texto en mayúsculas, todas), también compuesta
# («Pérez-Lozano»), inicial («J.») o abreviatura. Pegada solo detrás de «:», comillas, punto, «/»
# o «ª».
_CAPTOKEN = re.compile(
    rf"(?:\s+|(?<=[:\"«“./ªº]))({_ABBR}|[{_UP}](?:\.(?=\s*[{_UP}])|\w*(?:['’-]\w+)*))"
)
# Palabras que cortan un nombre propio: direcciones, enlaces y accidentes del
# terreno. Así «DON LUIS PRIETO AL ESTE» deja «AL ESTE» fuera del nombre.
_NAME_STOP = re.compile(
    rf"^(?:{_DIRECTIONS}|al|y|e|con|por|en|que|su|sus|otra|otras|linda|lindan|"
    r"superficie|cabida|inscrita|inscripci[oó]n|referencia|t[ée]rmino|"
    # Lo que sitúa la finca: «… PÉREZ PARAJE LOS LLANOS», «… PÉREZ PARC. 243».
    r"paraje|pje|pago|partido|sitio|sito|sita|situad[oa]|embalse|pantano|localidad|"
    r"municipio|comarca|provincia|parcelas|parc|pol[ií]gonos|pol[ií]g|pg|fincas|ref|rc|"
    r"catastral|sup)$",
    re.I,
)
# «POL» es un nombre, salvo si le sigue un número: «POL. 8».
_NUMBERED_RE = re.compile(r"\.?\s*(?:n[ºo°.]*\s*)?\d")
_PARTICLES = {"DE", "DEL", "LA", "LAS", "LOS"}
# Partículas antes de la primera palabra (solo en mayúscula) y entre dos («de la Torre»).
_HEAD_PARTICLES_RE = re.compile(r"(?:\s+(?:DE|DEL|LA|LAS|LOS)\b)*")
_MID_PARTICLES_RE = re.compile(r"(?:\s+(?:de|del|la|las|los)\b)*", re.I)
_MAX_NAME_WORDS = 6


# «JUAN PÉREZ CASADO CON MARÍA RUIZ»: ahí no es un apellido, y detrás va otra persona.
_MARRIED = r"(?i:casad[oa]s?(?:\s+en\s+[^,.;:\n]{1,40}?)?\s+con)"
_MARRIED_RE = re.compile(rf"{_MARRIED}\s+(?:\[PERSONA\]|[{_UP}])")

# La primera palabra tras un tratamiento: en minúscula también, y pegada («Dña.María»).
_ANYTOKEN = re.compile(rf"\s*({_ABBR}|[^\W\d_](?:\.(?=\s*[{_UP}])|\w*(?:['’-]\w+)*))")
# Palabras de terreno que también son apellidos: «Antonio Sierra Ruiz», «Ana del Río».
_SURNAMES_RE = re.compile(r"sierra|calle|r[ií]o|monte|plaza|arroyo", re.I)
_PLACE_SURNAMES_RE = re.compile(r"pago|partido", re.I)
_JUDICIAL_RE = re.compile(r"\s+judicial\b", re.I)


# Lo que sigue al primer apellido en «SIERRA RUIZ, ANTONIO».
_INVERTED_RE = re.compile(rf"(?:\s+[{_UP}]\w+)?\s*,\s*([{_UP}]\w+)")


def _is_surname(text: str, word: str, pos: int, first: bool, given: bool) -> bool:
    """¿``word``, que acaba en ``pos``, es un apellido y no el terreno?

    Tras otra palabra del nombre, si ahí se acaba la frase o sigue otro apellido (no en «Sierra
    de Yeguas»). Al principio, solo delante de «, nombre de pila». «Pago» y «Partido» suelen
    abrir un paraje: con otra palabra detrás, solo si ``given``, que es que delante no hay más
    que el tratamiento o nombres de pila («D. Juan Pago Toro»).
    """
    if _PLACE_SURNAMES_RE.fullmatch(word):
        if _JUDICIAL_RE.match(text, pos):
            return False
        if not given:
            return not first and bool(_GIVEN_STOPS_RE.match(text, pos))
    elif not _SURNAMES_RE.fullmatch(word):
        return False
    elif first:
        m = _INVERTED_RE.match(text, pos)
        return bool(m) and m.group(1).lower() in _GIVEN_NAMES
    if _GIVEN_STOPS_RE.match(text, pos):
        return True
    m = _CAPTOKEN.match(text, pos)
    return bool(m) and m.group(1).upper() not in _PARTICLES and not _stops(m.group(1))


def _name_end(
    text: str, pos: int, first_any_case: bool = False, not_names: frozenset = frozenset()
) -> int:
    """Fin del nombre propio que empieza en ``pos`` (``pos`` si no hay nombre).

    Toma palabras con mayúscula inicial y deja pasar «de/del/la/los» solo si
    detrás sigue el nombre («JUAN DE DIOS», «Carmen de la Torre»). Se detiene en una
    dirección, un enlace («al», «y», «con»), un accidente geográfico («CAMINO»,
    «ARROYO») o una palabra de ``not_names``. Tras «Don/Doña» la primera palabra
    cuenta aunque vaya en minúscula; si es un nombre de pila, también sus apellidos.
    """
    end, words, lower = pos, 0, False
    given = first_any_case  # hasta aquí, solo el tratamiento y nombres de pila
    while words < _MAX_NAME_WORDS:
        head = _MID_PARTICLES_RE if words or first_any_case else _HEAD_PARTICLES_RE
        chain = head.match(text, end)
        token = _ANYTOKEN if first_any_case and (words == 0 or lower) else _CAPTOKEN
        m = token.match(text, chain.end())
        if not m:
            break
        word = m.group(1)
        if word.upper() in _PARTICLES or word.lower() in not_names:
            break
        if lower and word.islower() and word in _NOT_NAMES:
            break
        if _stops(word) and not _is_surname(text, word, m.end(), not words, given):
            break
        if word.lower() == "pol" and _NUMBERED_RE.match(text, m.end()):
            break
        if words and _MARRIED_RE.match(text, m.start(1)):
            break
        # «don juan pérez»: hasta tres palabras; más allá ya sería la frase.
        lower = (first_any_case and not words and word.islower() and word in _GIVEN_NAMES) or (
            lower and words < 2
        )
        given = (given or not words) and (_is_given(word) or (first_any_case and not words))
        end, words = m.end(), words + 1
    return end


def _stops(word: str) -> bool:
    return bool(_NAME_STOP.match(word) or _GEO_WORDS.fullmatch(word))


# Tratamiento en cualquier parte, también en mayúsculas: se tapa junto con el nombre. Con punto
# o «ª» puede ir pegado a él; sin ellos, solo si el cambio de mayúscula lo separa («DonLuis»).
# «D.O.», «D.N.I.» y «D.I.A.» no lo son. Tras «Sr.» se pide mayúscula: «Sr. comprador».
_GLUED_GIVEN = rf"(?i:{'|'.join(sorted(_GIVEN_NAMES))})\b"
_GLUED_GIVEN_RE = re.compile(_GLUED_GIVEN)
# «DONDE», «DONACIÓN», «DONCELLAS», «DONOSTIA», «SRTAS», «DNIES» y dos pueblos.
_NOT_GLUED = (
    r"(?:DON(?:DE(?:\b|QU)|A(?:CI|D[AOIÍ]|IR|N[AT]|R\b|S\b|TIV|TARI)|CEL|OS|JIMENO|BENITO)"
    r"|DNIES\b|SR(?:TAS|ITAS?)\b)"
)
# «CORTIJO DONIÑAS ALTAS» es un paraje.
_TOPONYM_RE = re.compile(
    r"\b(?:cortijo|paraje|pago|sitio|partido|cerro|loma|llanos?|torre|arroyo|camino)"
    r"(?:\s+del?)?\s+$",
    re.I,
)
_OFFICE = (
    r"G\.\s?(?:del?\s+(?:la\s+)?)?"
    r"(?i:Catastro|Carreteras|Tr[aá]fico|Industria|Energ[ií]a|Medio|Agricultura|Urbanismo|Agua)\b"
)
_TITLE = (
    # El punto suelto: «D .Antonio», «D .ª Ana».
    rf"(?:D\s\.\s?ª\.?(?=[\s/{_UP}])|(?i:D\.?ª|Dña|Doña|Don|Dn|D|Sra|Sr)\s\.(?=\s?[{_UP}])"
    rf"|(?i:D\.?ª\.?|D\.?ñ[aª]\.?|(?:Doña|Don|Dn)\.)(?=[\s/{_UP}])"
    # Pegados a la D, «P.H.», «P.M.T.» y «G. Catastro» son organismos.
    rf"|(?i:D\.)(?!(?i:O\.|N\.\s?I\b|I\.\s?A\b))(?!P\.H\.|P\.M\.T|{_OFFICE})"
    rf"(?=[\s/{_UP}]|(?-i:[a-zà-ÿ]{{2}}))"
    rf"|(?:(?-i:Da\.|D\.a\.?)|(?-i:D\.º\.?|Dº\.))(?=\s*(?-i:[{_UP}]))"
    r"|(?i:Doña|Don|Dn)(?=[\s/])"
    rf"|(?:Doña|Don|Dn|Sra|Sr)(?=[{_UP}][a-zà-ÿ])"
    rf"|(?i:Sr\.?ª\.?|(?:Srta|Sra|Sr)\.)(?=[\s/]*[{_UP}])"
    rf"|(?i:Srta|Sra|Sr)(?=[\s/]+[{_UP}])"
    # El nombre pegado en mayúsculas: «DONJUAN», «DOÑAANA». Si no es de los corrientes
    # («DONEUSEBIO LANZA»), :func:`_replace_names` pide que le siga un apellido.
    rf"|(?:DOÑA|DON|DÑA|DN|SRA|SR|Doña|Don)(?=(?!(?i:ANA)\b){_GLUED_GIVEN})"
    rf"|(?:DOÑA|DÑA)(?=[{_UP}]{{3}})|Doña(?=ana\b)"
    rf"|(?!{_NOT_GLUED})(?:DON|DN|SRA|SR)(?=[{_UP}]{{3}}))"
)
# Varios seguidos cuentan como uno («Sr. D.», «D./Dª.»). Ni «C.D.» ni «Ntra. Sra.», que son
# de un club o de un paraje.
_HONORIFIC_RE = re.compile(
    r"\b(?<!(?<![^\W\d_])[^\W\d_]\.)(?<!(?i:Ntra)\.)(?<!(?i:Ntra)\. )(?<!(?i:Ntra) )"
    rf"(?<!(?i:Nuestra) ){_TITLE}(?:[\s/]*{_TITLE})*"
)
# Dentro de un lindero geográfico: «finca de JUAN PÉREZ», «otra de…», «suerte de…».
_OWNER_RE = re.compile(
    r"\b((?i:finca|parcela|tierras?|propiedad|resto|otras?|suerte|haza|herederos|hermanos)"
    r"\s+(?i:de\s+los|de\s+la|del|de)(?:\s+(?i:D\.ª|Dña\.?|Doña|Don|D\.))?)(?=\s)"
)
# Lo mismo, donde también puede ir un paraje: «terrenos de…», «parcelas 7 de JUAN PÉREZ, 9
# de…», «JUAN PÉREZ y un camino». Se tapa solo si parece una persona (:func:`_is_person`).
_MAYBE_OWNER_RE = re.compile(
    r"((?:^|\b(?i:con|y|e)|,|\b(?i:terrenos?|parcelas?|fincas?|olivar|vi[ñn]a|casa|\d{1,5})\s+(?i:de)))"
    r"(?=\s)"
)
# Dos personas separadas solo por un punto: «[PERSONA].LUIS GIL».
_GLUED_PERSON_RE = re.compile(rf"(\[PERSONA\]\.)(?=[{_UP}])")


def _is_person(name: str, after_of: bool = False) -> bool:
    """Un nombre de pila y su apellido; ``after_of`` («9 de…»), también tres palabras seguidas."""
    words = name.split()
    if len(words) < 2 or _is_municipality(name):
        return False
    if words[0].lower() in _FIRST_NAMES or words[0].endswith((".", "ª", "º")):
        return True
    plain = not (_PARTICLES | {"SAN", "SANTA", "SANTO"}) & {w.upper() for w in words}
    return after_of and len(words) > 2 and plain


def _replace_names(
    pattern: re.Pattern, text: str, keep_head: bool, only_people: bool = False
) -> str:
    out, last = [], 0
    for m in pattern.finditer(text):
        if m.start() < last:
            continue
        # «Lote D.Rústica»: la «D» es la letra del lote.
        first = _ANYTOKEN.match(text, m.end())
        if m.group() == "D." and first and first.group(1).lower() in _NOT_NAMES:
            continue
        end = _name_end(text, m.end(), first_any_case=not keep_head)
        if m.group() in ("DON", "DN", "SRA", "SR") and text[m.end()].isalpha():
            if not _GLUED_GIVEN_RE.match(text, m.end()) and (
                _words(text[m.end() : end]) < 2
                or _TOPONYM_RE.search(text, max(0, m.start() - 30), m.start())
            ):
                continue
        if end == m.end():
            continue  # no le sigue un nombre propio: «finca de regadío»
        if only_people and not _is_person(text[m.end() : end], m.group(1).lower().endswith(" de")):
            continue
        out.append(text[last : m.start()])
        glue = "" if m.group().endswith("].") else " "
        out.append((m.group(1) + glue if keep_head else "") + PERSON)
        last = end
    out.append(text[last:])
    return "".join(out)


# Nombres sin «Don» ni «Titular:»: detrás de una frase de propiedad o de contacto.
# Fuera de ellas no se tocan: «Cortijo de Juan Pérez» es un paraje.
_HON = r"Sr\.|Sra\.|Srta\.|Sr|Sra|señora?|D\.ª|Dña\.?|Doña|Don|D\.|esposos|c[oó]nyuges|hermanos"
_HONS = rf"(?:\s+(?i:(?:el|la|los|las)\s+)?(?i:{_HON})(?=\s))*"
_PHRASE_RE = re.compile(
    r"\b(?i:(?:a|en)\s+favor\s+de|a\s+nombre\s+de|"
    r"(?:propiedad|titularidad)(?:\s+privada)?\s+(?:es\s+)?de(?:l(?=\s+s[re]))?|"
    r"(?P<belongs>pertenec(?:e|en|iente|ientes)\s+a)|"
    r"(?P<two>(?:propietari[oa]s?|due[ñn][oa]s?|titular(?:es)?)"
    r"(?:\s+(?:registral(?:es)?|catastral(?:es)?|actual(?:es)?))?(?:\s+(?:es|llamad[oa]))?)|"
    r"adjudic(?:ad[oa]s?|ar[aá]n?|[oó])\s+a|"
    r"que\s+pasar[aá]n?\s+a(?!\s+(?i:ser|formar|integrar|constituir|denominarse|llamarse)\b)|"
    r"los\s+hermanos|"
    r"(?:herederos|hij[oa]s|viud[oa]|vda\.?)\s+de|"
    r"(?:deudor(?:a|es)?|(?:ejecutad|demandad)[oa]s?)(?=\s*:)|"
    # Aquí puede seguir cualquier cosa: solo cuenta un nombre de pila con su apellido.
    r"(?P<known>comprador(?:a|es)?|pleno\s+dominio\s+de|parcela\s+\d{1,5}\s+de|"
    r"(?:terrenos?|olivar|vi[ñn]a|casa)\s+de|(?:colind|limit|confront|lind)(?:an?|ando)\s+con)|"
    r"(?:preguntar?|pregunten?|preguntad)\s+por|"
    r"(?:contactar|contacte|contacta|hablar)\s+(?:con|a)|(?:llamar|llame|llama)\s+a|"
    r"persona\s+de\s+contacto|contacto(?:[^\S\r\n]+con)?|vendedora?|anunciante|atiende|me\s+llamo|"
    rf"{_MARRIED})\b"
    rf"(?:\s*:)?(?P<hon>{_HONS})"
    rf"(?:\s*[\"«“](?=[{_UP}]))?"
)
# En otro renglón solo sigue el nombre si la frase lo pide («a favor de», «Contacto:»).
# Un rótulo suelto («Contacto») puede tener debajo el paraje.
_GOES_ON_RE = re.compile(r"(?::|\b(?i:de|del|a|por|con|es|llamo)|(?i:persona\s+de\s+contacto))$")
# «Finca en contacto con…» es una colindancia; «póngase en contacto con…», no.
_ADJOINS_RE = re.compile(r"\ben\s+$", re.I)
_REACH_RE = re.compile(r"\b(?:p[oó]n\w*|entrar)(?:\s+\w+)?\s+en\s+$", re.I)
# Lo que sigue a esas frases sin ser una persona, sobre todo en textos en mayúsculas.
_NOT_NAMES = frozenset(
    """el un una uno unos unas lo este esta estos estas ese esa su sus mi nuestro nuestra
    nosotros dos tres cuatro cinco varios varias partir precio tel tlf tfno teléfono telefono
    móvil movil whatsapp wasap email correo mail privado mensaje chat particular agencia
    inmobiliaria banco caja unicaja entidad sociedad mercantil comunidad diputación diputacion
    confederación confederacion consejería consejeria hacienda registro catastral registral
    pleno dominio uso secano regadío regadio olivos almendros rústica rustica urbana naturaleza
    gran alto alta buen buena excelente fácil facil primera nueva nuevo
    vende vendo venta compra busca alquila ofrece directo directamente abstenerse
    horario horas tardes mañanas interesados más mas información informacion se si no para sin
    muy todo toda aquí disponible negociable urgente ideal cualquier hectáreas hectareas
    fanegas metros nuda propiedad viable""".split()
)
# Palabras que solas no son nadie, pero que también son apellidos: «PROPIEDAD DE CAMPO».
_LONE_WORDS = frozenset(
    "riego campo caza recreo lujo labor condiciones propietario propietaria motivado motivada".split()
)
# Otra persona detrás de la primera: «… y María López», «… y de Ana», «…, Ana Gil»,
# «… y su esposa Ana», «…, casado con Ana», «… o por Luis», «…/Luis». Entre las dos puede ir su
# parte o su NIF entre paréntesis, no otro dato.
_KIN = r"(?:espos[oa]|marido|mujer|c[oó]nyuge|pareja|hij[oa]s?|herman[oa]s?)"
_SHARE = (
    r"(?:\s*\((?![^()\n]*(?i:parc|pol[ií]g|finca|m2))"
    r"(?=[^()\n]*(?:%|\[NIF\]|(?i:mitad|indivis|usufruct|ganancial)))[^()\n]{0,40}\))?"
)
_NEXT_PERSON_RE = re.compile(
    rf"{_SHARE}(?:\s*,?\s+{_MARRIED}(?=\s)"
    rf"|\s*,?\s+(?i:y|e)(?:\s+(?i:de))?(?:\s+(?i:sus?\s+{_KIN})\b,?)?(?=\s)"
    r"|\s+(?i:o|u)(?:\s+(?i:por|a|con))?(?=\s)"
    r"|(?P<slash>\s*/)"
    r"|(?P<comma>\s*,))"
)
_COMMA_RE = re.compile(r"\s*,")
_GIVEN_STOPS_RE = re.compile(r"\s*(?:$|[,.;)\r\n]|(?i:y|e|con|DNI|NIF)\b)")
_LOWER_NAME_RE = re.compile(rf"[ \t]+([a-zà-ÿ]+)[ \t]+[{_UP}]")
_EOL_RE = re.compile(r"[\r\n]")
_GAP_RE = re.compile(r"\s*")
_MARKED_RE = re.compile(rf"\s*{re.escape(PERSON)}")
_HON_RE = re.compile(_HONS)
_FULL_NAME_RE = re.compile(rf"{_CAPTOKEN.pattern}\s+(?!(?:DE|DEL|LA|LAS|LOS)\b)[{_UP}]")
# «Paraje Olivar de Juan Pérez» es un sitio.
_PLACE_RE = re.compile(
    r"\b(?:paraje|sitios?|pago|partido|cortijo|(?:llamad|denominad|conocid)[oa])"
    r"(?:\s+(?:de|del|el|la|los|las|por|como))*\s*$",
    re.I,
)
# «Registro de la Propiedad de Archidona» es una oficina, no un propietario.
_REGISTRY_RE = re.compile(r"\bReg(?:istro|\.)\s+(?:de\s*la\s+|de\s+)?$", re.I)


def _person_end(text: str, pos: int) -> int:
    """Como :func:`_name_end` detrás de una frase: ni «LA COMARCA» ni «EL PRECIO»,
    y sin pasar al renglón siguiente, donde suele empezar otro dato."""
    first = _CAPTOKEN.match(text, pos)
    if not first:  # «pasará a juan Pérez»
        lower = _LOWER_NAME_RE.match(text, pos)
        known = lower and lower.group(1) in _FIRST_NAMES
        return _name_end(text, pos, first_any_case=True) if known else pos
    if first.group(1).upper() in _PARTICLES:
        return pos
    eol = _EOL_RE.search(text, first.start(1))
    return _name_end(text[: eol.start()] if eol else text, pos, not_names=_NOT_NAMES)


def _is_given(word: str) -> bool:
    """Un nombre de pila de la lista, abreviado («Fco.», «M.ª») o en inicial («J.»)."""
    return word.lower() in _GIVEN_NAMES or word.endswith((".", "ª", "º"))


def _given_end(text: str, pos: int) -> int:
    """Fin del nombre de pila de «APELLIDOS, NOMBRE» (``pos`` si no lo hay)."""
    comma = _COMMA_RE.match(text, pos)
    if not comma:
        return pos
    first = end = comma.end()
    while True:
        chain = end if end == first else _MID_PARTICLES_RE.match(text, end).end()
        m = _CAPTOKEN.match(text, chain)
        if not m or not _is_given(m.group(1)):
            break
        end = m.end()
    # Si detrás sigue algo más, es otra persona («…, María López») o un pueblo.
    if end == first or not _GIVEN_STOPS_RE.match(text, end):
        return pos
    return end


def _words(name: str) -> int:
    return sum(w.upper() not in _PARTICLES for w in name.split())


def _two_given(name: str) -> bool:
    """«María del Carmen»: dos nombres de pila seguidos no son un pueblo."""
    words = [w.lower() for w in name.split() if w.upper() not in _PARTICLES]
    return len(words) > 1 and set(words[:2]) <= _GIVEN_NAMES


# «Propiedad de Campillos», «Contacto Antequera». Con «:» o tras «por» se espera a una persona.
_PLACE_PHRASE_RE = re.compile(
    r"(?:(?:propiedad|titularidad).*\bde|contacto|vendedora?|anunciante)", re.I | re.S
)


# «Contacto Carmona 655 12 34 56», «Propiedad de Lucena y Ana Gil»: ahí sí es un apellido.
_PERSON_AHEAD_RE = re.compile(
    rf"[\s:,.(-]*(?:\[TELEFONO\]|(?i:tel|tlf|tfno|m[oó]vil))|\s+(?i:y|e)\s+[{_UP}]"
)


_ARTICLES = ("EL", "LA", "LOS", "LAS")


def _is_municipality(name: str) -> bool:
    official = municipio_oficial(name)
    if official is None:
        return False
    a, b = ([w for w in palabras_municipio(n) if w not in _ARTICLES] for n in (name, official))
    return a == b


def _redact_phrases(text: str) -> str:
    out, last = [], 0
    for m in _PHRASE_RE.finditer(text):
        if m.start() < last or _REGISTRY_RE.search(text, max(0, m.start() - 30), m.start()):
            continue
        pos = m.end()
        before = text[max(0, m.start() - 30) : m.start()]
        if m.group().lower().startswith("contacto") and _ADJOINS_RE.search(before):
            if not _REACH_RE.search(before):
                continue
        marked = _MARKED_RE.match(text, pos)  # ya tapada por llevar «Don»
        other_line = _EOL_RE.search(_GAP_RE.match(text, pos).group())
        if other_line and not (marked or m.group("hon") or _GOES_ON_RE.search(m.group())):
            continue
        if marked:
            end = marked.end()
        else:
            end = _person_end(text, pos)
            # «Propietario Busca»: ahí una sola palabra no basta. Y tras «pertenece a» se
            # piden dos seguidas: «Ronda» y «Alhaurín de la Torre» son pueblos.
            if (
                end == pos
                or (m.group("two") and _words(text[pos:end]) < 2)
                or (
                    m.group("belongs")
                    and not (_FULL_NAME_RE.match(text, pos) or _two_given(text[pos:end]))
                )
                or (
                    m.group("known")
                    and not (_is_person(text[pos:end]) and not _PLACE_RE.search(before))
                )
                or (text[pos:end].strip().lower() in _LONE_WORDS and _given_end(text, end) == end)
                or (
                    _PLACE_PHRASE_RE.fullmatch(m.group())
                    and not _PERSON_AHEAD_RE.match(text, end)
                    and _is_municipality(text[pos:end])
                    and _given_end(text, end) == end
                )
            ):
                continue
        seen = end = _given_end(text, end)
        while sep := _NEXT_PERSON_RE.match(text, seen):
            start = _HON_RE.match(text, sep.end()).end()
            marked = _MARKED_RE.match(text, start)
            after = marked.end() if marked else _person_end(text, start)
            # Tras una coma puede venir un pueblo: se piden nombre y apellido, y que la
            # enumeración acabe en «y». Tras «/», que empiece por un nombre de pila.
            comma = sep.group("comma") is not None
            if after == start or (comma and not marked and _words(text[start:after]) < 2):
                break
            if sep.group("slash") and not (marked or _is_given(text[start:after].split()[0])):
                break
            seen = after = _given_end(text, after)
            if not comma:
                end = seen
        gap = "" if text[pos - 1] in '"«“' else " "
        out.append(text[last:pos] + gap + PERSON)
        last = end
    out.append(text[last:])
    return "".join(out)


def _redact_owner(segment: str) -> str:
    out = _replace_names(_MAYBE_OWNER_RE, " " + segment, keep_head=True, only_people=True)
    return _replace_names(_OWNER_RE, out[1:], keep_head=True)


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
            if _GEO_WORDS.search(part) or part.strip() in ("", PERSON):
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


# Guiones tipográficos y signo menos, por guion; el espacio duro, por espacio; los de ancho
# cero, fuera.
_PLAIN = str.maketrans(
    dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-")
    | dict.fromkeys("\u00a0\u2007\u2009\u202f", " ")
    | dict.fromkeys("\u200b\u2060\ufeff")
)


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").translate(_PLAIN)


def _redact_once(t: str) -> str:
    t = _IBAN_RE.sub("[IBAN]", t)
    t = _NIF_RE.sub(_nif, t)
    t = _EMAIL_RE.sub("[EMAIL]", t)
    t = _redact_phones(t)
    # Antes que «Titular:»: si no, «Titular: D. Juan» solo perdía la «D».
    t = _replace_names(_HONORIFIC_RE, t, keep_head=False)
    t = _NAME_FIELD_RE.sub(lambda m: m.group("k") + PERSON, t)
    t = _LINDA_RE.sub(_redact_linderos, t)
    t = _replace_names(_GLUED_PERSON_RE, t, keep_head=True, only_people=True)
    return _redact_phrases(t)


def redact(text: str) -> str:
    """Devuelve ``text`` sin NIF, IBAN, nombres de titulares o colindantes, emails ni teléfonos."""
    t = _normalize(text)
    # Una marca puede dejar al descubierto otra coincidencia (campos vacíos o pegados):
    # se repite hasta que nada cambie. El tope solo evita un bucle sin fin.
    for _ in range(10):
        new = _redact_once(t)
        if new == t:
            break
        t = new
    return t


def contains_pii(text: str) -> bool:
    """True si :func:`redact` aún taparía algo del texto."""
    return redact(text) != _normalize(text)
