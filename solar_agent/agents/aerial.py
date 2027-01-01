"""La foto aérea de las finalistas, mirada a ciegas por dos agentes: solo señala.

La ficha de pruebas deja a menudo varias parcelas de tamaño y paraje parecidos, y el texto
cuenta cosas que no están en el Catastro: una balsa grande, frutales entre olivares, la vía
del tren en un lado. Eso se ve en la ortofoto del IGN, y reconocerlo pide entender el texto.

* El agente ve hasta diez fotos con letras, en orden cambiado: ni referencias, ni superficies,
  ni cuál va primera en la ficha. Así no puede inclinarse por la favorita.
* Se pregunta **dos veces por separado**, con otro orden. El código solo hace caso si las dos
  señalan la misma parcela con :data:`SURE` o más.
* **No acepta ninguna parcela.** La que señala pasa a ser la primera de las que se dejan para
  revisar a mano; la ubicación sigue ambigua. Los aciertos medidos son pocos para más
  (``docs/AGENTS.md``).
"""

from __future__ import annotations

import logging
import random
import re
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..geo.catastro_atom import _RUSTIC, Municipality, is_public_domain, municipality_parcels
from ..geo.plan_context import orthophoto
from ..geo.plan_shape import sheets_folder
from . import AgentError, Listing, Usage

log = logging.getLogger(__name__)

SURE = 0.80  # lo que tienen que dar las dos miradas a la misma parcela
TOP = 10  # finalistas que se enseñan
PER_SHEET = 5
LOOKS = 2
MAX_TURNS = 4
LETTERS = "ABCDEFGHIJ"
SIDE = 430  # píxeles de cada foto
NONE = "ninguna"

SYSTEM_PROMPT = """\
Te damos el texto de una finca rústica en venta en Andalucía y unas láminas con fotos aéreas \
de varias parcelas. Cada foto lleva una letra y la parcela, perfilada en rojo. Di cuál puede \
ser la finca del texto, si es alguna: lo más frecuente es que NO esté entre ellas.

1. Mira todas las láminas con fotos_anuncio y compáralas con el texto: cultivo, arbolado y \
marco, casa, nave, balsa, piscina, pozo, invernadero, caminos, carretera, arroyo o vía de tren \
en los lindes, pendiente, forma, pueblo cerca, vallado.
2. Las fotos no están a la misma escala: el tamaño no dice nada. El texto puede ser antiguo y \
el cultivo haber cambiado.
3. Da una probabilidad honesta a cada letra y a "ninguna"; suman 1. Si las fotos no \
distinguen, da 0,6 a "ninguna" y reparte el resto: acertar por suerte no sirve.
4. Pasa de 0,8 con una letra solo si varios detalles concretos del texto la señalan y \
descartan las demás. Antes, busca un detalle que NO cumpla: si lo hay, baja de 0,5.

Respuesta final: SOLO un objeto JSON con "probabilidades", una lista de objetos con letra (o \
"ninguna") y p, y "detalles", una frase corta con lo que se ve en la foto y coincide."""

SCHEMA = {
    "type": "object",
    "properties": {
        "probabilidades": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"letra": {"type": "string"}, "p": {"type": "number"}},
                "required": ["letra", "p"],
            },
        },
        "detalles": {"type": "string"},
    },
    "required": ["probabilidades", "detalles"],
}

# El agente no mide: con la superficie delante calcularía la escala por los coches.
# Las distancias en metros («a 300 metros de la vía») sí se dejan: son pistas.
_DIGITS = r"\d(?:[\d.,']|\s(?=\d{3}\b))*"
_WORD = (
    r"(?:un[ao]?|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|die[cz]\w*|on?ce|doce|trece|catorce"
    r"|quince|veint\w+|\w+enta|cien\w*|\w*cient[ao]s|quinient[ao]s|mil|medi[ao])"
)
_WORDS = rf"\b{_WORD}(?:\s+(?:y\s+)?{_WORD})*\s"
_UNIT = (
    r"(?:m2\b|m²|mts2?\b|metros\s+cuadrados|has?\b|hect\w+|(?:centi)?[áa]reas\b|centi[áa]rea\b"
    r"|fanegas?\b|aranzadas?\b|celem[ií]n(?:es)?\b)"
)
_AREA = re.compile(
    rf"{_DIGITS}\s*has?\b\.?,?\s*\d+\s*as?\b\.?(?:,?\s*[\d.,]+\s*cas?\b)?"  # 3 ha 45 a 12 ca
    rf"|(?:{_DIGITS}|{_WORDS})\s*{_UNIT}(?:\s+y\s+medi[ao]\b)?"
    r"|\b(?:superficie|hect[áa]reas|m2|m²)\s*(?:total\s*)?(?::|de\b)\s*\d[\d.,]*",
    re.IGNORECASE,
)


def _photo(muni: Municipality, ref: str, cfg: dict):
    """La ortofoto de una parcela con algo de entorno, y su borde en rojo."""
    from PIL import ImageDraw

    rings = muni.parcels[ref].rings
    xs, ys = [x for r in rings for x, _ in r], [y for r in rings for _, y in r]
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    half = max(max(xs) - min(xs), max(ys) - min(ys)) * 0.75 + 25
    box = (cx - half, cy - half, cx + half, cy + half)
    im = orthophoto(cfg, muni.zone, box, (SIDE, SIDE))
    draw, k = ImageDraw.Draw(im), SIDE / (2 * half)
    for ring in rings:
        pts = [((x - box[0]) * k, (box[3] - y) * k) for x, y in ring]
        draw.line([*pts, pts[0]], fill=(255, 0, 0), width=2)
    return im


def _sheets(photos: dict, order: list[str], folder: Path) -> list[str]:
    """Guarda las láminas, de cinco en cinco fotos, y devuelve sus rutas."""
    from PIL import Image, ImageDraw, ImageFont

    font, out = ImageFont.load_default(26), []
    for start in range(0, len(order), PER_SHEET):
        im = Image.new("RGB", (3 * SIDE + 20, 2 * SIDE + 70), "white")
        draw = ImageDraw.Draw(im)
        for i, ref in enumerate(order[start : start + PER_SHEET]):
            x, y = (i % 3) * (SIDE + 10), (i // 3) * (SIDE + 35)
            draw.text((x + 5, y + 1), LETTERS[start + i], fill="black", font=font)
            im.paste(photos[ref], (x, y + 32))
        path = folder / f"lamina{len(out) + 1}.jpg"
        im.save(path, quality=88)
        out.append(str(path))
    return out


def read_answer(answer: dict, order: list[str]) -> tuple[str, float]:
    """La parcela con más probabilidad y cuánta, o ``("", 0)`` si no se puede usar.

    Tiene que venir entera y sumar 1: una respuesta rota no señala a nadie.
    """
    seen: dict[str, float] = {}
    rows = answer.get("probabilidades")
    for row in rows if isinstance(rows, list) else []:
        letter, p = (row.get("letra"), row.get("p")) if isinstance(row, dict) else (None, None)
        letter = str(letter or "").strip()
        letter = NONE if letter.lower() == NONE else letter.upper()
        known = letter == NONE or letter in tuple(LETTERS[: len(order)])
        number = isinstance(p, (int, float)) and not isinstance(p, bool)
        if not (letter and known and number and 0 <= p <= 1) or letter in seen:
            return "", 0.0
        seen[letter] = float(p)
    if not 0.95 <= sum(seen.values()) <= 1.05:
        return "", 0.0
    best = max(seen, key=seen.__getitem__)
    return ("", 0.0) if best == NONE else (order[LETTERS.index(best)], seen[best])


def point_out(listing: Listing, ranking: list[dict], cfg: dict, *, runner=None) -> dict | None:
    """La finalista que señala la foto aérea: ``{ref, detail, usage}``.

    ``ref`` es "" si las dos miradas no coinciden, o si el agente falla (``error_kind``). None
    si no hay con qué mirar: sin texto, sin dos finalistas con su contorno o sin las fotos del
    IGN. Solo se miran las rústicas: así se ha medido, y las demás no dicen su municipio.
    """
    from .verifier import run_claude

    vcfg = cfg.get("verifier", {})
    text = _AREA.sub(" [superficie] ", listing.text).strip()
    if not vcfg.get("aerial", True) or not text:
        return None
    # El servidor de herramientas no enseña más de ``max_plans`` láminas.
    top = min(TOP, PER_SHEET * int(vcfg.get("max_plans", 3)))
    towns: dict[str, Municipality] = {}
    for row in ranking:
        ref = row["ref"]
        if len(towns) >= top:
            break
        if not _RUSTIC.match(ref) or is_public_domain(ref) or ref in towns:
            continue
        muni = municipality_parcels(cfg, ref[:5])
        if muni and ref in muni.parcels:
            towns[ref] = muni
    if len(towns) < 2:
        return None
    try:
        with ThreadPoolExecutor(4) as ex:
            found = ex.map(lambda ref: _photo(towns[ref], ref, cfg), towns)
            photos = dict(zip(towns, found, strict=True))
    except Exception as e:  # noqa: BLE001  (sin IGN o sin Pillow: se queda como estaba)
        log.warning("Sin ortofotos del IGN, no se miran las finalistas: %s", e)
        return None

    model = vcfg.get("aerial_model") or vcfg.get("model", "haiku")
    acfg = {**cfg, "verifier": {**vcfg, "model": model}}
    prompt = "\n".join(
        [
            f"Municipio: {listing.municipality}",
            f"Fotos: {len(photos)} parcelas, de la A a la {LETTERS[len(photos) - 1]}.",
            "",
            "Texto (anonimizado):",
            text,
            "",
            "Mira las láminas con fotos_anuncio y responde con el JSON.",
        ]
    )
    folder = sheets_folder(cfg)
    folder.mkdir(parents=True, exist_ok=True)
    usage, picks, detail = Usage(), [], ""
    order = sorted(photos)
    random.Random(repr(order)).shuffle(order)
    for look in range(LOOKS):
        if look:  # cada una en otro sitio que la primera vez
            order = [*order[len(order) // 2 :], *order[: len(order) // 2]]
        with tempfile.TemporaryDirectory(prefix="laminas-", dir=folder) as tmp:
            sheets = _sheets(photos, order, Path(tmp))
            try:
                answer, _, spent, tools = run_claude(
                    prompt, SYSTEM_PROMPT, ["fotos_anuncio"], acfg,
                    schema=SCHEMA, max_turns=MAX_TURNS, plans=sheets, runner=runner,
                )  # fmt: skip
            except AgentError as e:
                log.warning("Sin mirar la foto aérea de las finalistas: %s", e)
                return {"ref": "", "detail": "", "usage": usage, "error_kind": e.kind}
        usage.add(spent)
        ref, p = read_answer(answer, order)
        if p < SURE or not any(t.get("tool") == "fotos_anuncio" and t.get("ok") for t in tools):
            picks = []  # sin la primera, la segunda ya no cambia nada
            break
        picks.append(ref)
        detail = detail or " ".join(str(answer.get("detalles") or "").split())[:160]
    agree = len(picks) == LOOKS and len(set(picks)) == 1
    return {"ref": picks[0] if agree else "", "detail": detail if agree else "", "usage": usage}
