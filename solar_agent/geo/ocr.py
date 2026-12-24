"""La referencia catastral impresa en las fotos de un anuncio.

Algunos anuncios enseñan en la galería el certificado del Catastro, la ficha del SIGPAC o
un croquis de la agencia con la referencia escrita. Aquí se buscan esas fotos y se leen con
Tesseract, en local y sin IA:

* Solo se lee lo que parece un **papel** (:data:`PAPER`): claro y casi sin color. Un paisaje
  tarda lo mismo y no dice nada.
* Una referencia **completa** (20 caracteres, o los 16 del SIGPAC) lleva dos letras de
  control. Si cuadran, está bien leída: una sola cifra cambiada las descuadra siempre. Si
  no cuadran, se descarta.
* La de 14 caracteres y «polígono 7, parcela 53» no llevan control. Son una pista débil: una
  cifra mal leída suele dar una parcela vecina que también existe.

Bien leída no quiere decir que sea la finca: puede ser la de al lado, o la de otro anuncio de
la misma agencia. Aquí no se decide nada; lo sopesa :mod:`solar_agent.evidence`.

El texto de las fotos no se guarda ni se anota en el registro, solo las referencias: un
certificado lleva el nombre, el DNI y el domicilio del titular.

Necesita Pillow y el programa Tesseract. Si falta alguno, avisa una vez y no lee nada.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from requests import RequestException

from ..textparse import polygon_parcel_from_text
from . import cache as _cache
from .geolocate import _deaccent_upper
from .plan_shape import light_share, load_image

log = logging.getLogger(__name__)

PAPER = 0.4  # parte de la foto que tiene que ser clara y casi sin color…
LIGHT = 150  # …desde esta claridad (0–255): un papel fotografiado en casa no sale blanco
MAX_PHOTOS = 100  # fotos que se miran: el certificado puede ir al final de la galería
MAX_READS = 12  # fotos que se leen, empezando por la que más parece un papel
WORKERS = 4  # a la vez
SIDE = 1920  # lado al que se lleva la foto: en una pequeña, la letra no llega a 8 píxeles
TIMEOUT_S = 60
VERSION = 1  # se sube al cambiar cómo se lee, para no usar lo guardado

_TYPICAL = (
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe",
)


@dataclass(frozen=True)
class Printed:
    """Lo que llevan impreso las fotos de un anuncio.

    ``refs``: referencias (14 caracteres) con las letras de control bien. ``weak``: las que
    no llevan control, enteras o solo su final (polígono y parcela, 8 cifras).
    """

    refs: tuple[str, ...] = ()
    weak: tuple[str, ...] = ()


# ── Letras de control ────────────────────────────────────────────────

_WEIGHTS = (13, 15, 12, 5, 4, 17, 9, 21, 3, 7, 1)
_LETTERS = "MQWERTYUIOPASDFGHJKLBZX"


def control_letters(ref: str) -> str:
    """Las dos letras de control de una referencia, a partir de sus 18 primeros caracteres."""

    def value(c: str) -> int:
        # A = 1, B = 2… contando la Ñ, que va detrás de la N.
        return int(c) if c.isdigit() else ord(c) - 64 + (c > "N")

    def letter(half: str) -> str:
        total = sum(w * value(c) for w, c in zip(_WEIGHTS, half + ref[14:18], strict=True))
        return _LETTERS[total % 23]

    return letter(ref[:7]) + letter(ref[7:14])


# ── Del texto leído a las referencias ────────────────────────────────

_SHAPES = ("00000A00000000", "0000000AA0000A")  # rústica y urbana: 0 = cifra, A = letra
# Lo que el OCR confunde. Solo se corrige lo que no puede ser por su sitio, y después
# tienen que cuadrar las letras de control.
_AS_DIGIT = str.maketrans("OQDILZSBG", "000112586")
_AS_LETTER = str.maketrans("0124586", "OIZASBG")
# Sin control no se corrige nada. Si detrás viene el resto de una completa, es que no cuadraba.
_BARE = re.compile(
    r"(?<![0-9A-Z])((?:\d ?){5}[A-Z] ?(?:\d ?){7}\d)(?![0-9A-Z])(?! ?\d{4} ?[0-9A-Z]{2}\b)"
)
_POLYGON = re.compile(r"\bPO[LT](?:[A-Z]G[A-Z]{0,5})?[.:]?(?=\s*\d)")  # «Potigono», «Pol»
_PARCEL = re.compile(r"\bPAR(?:C[A-Z]{0,5})?[.:]?(?=\s*\d)")  # «Parceta», «Parcels», «Par»


def _fit(shape: str, chars: str) -> str:
    """``chars`` corregido según toque cifra o letra; ``""`` si ni así puede ser."""
    fixed = "".join(
        c.translate(_AS_DIGIT if s == "0" else _AS_LETTER)
        for s, c in zip(shape, chars, strict=True)
    )
    ok = all(c.isdigit() == (s == "0") for s, c in zip(shape, fixed, strict=True))
    return fixed if ok else ""


def _checked(line: str) -> list[str]:
    """Referencias de una línea cuyas letras de control cuadran."""
    run = re.sub(r"[^0-9A-Z]", "", line)
    out = []
    for shape in _SHAPES:
        for tail in ("0000AA", "AA"):  # la completa, y la del SIGPAC (sin el cargo, que es 0000)
            n = len(shape + tail)
            for i in range(len(run) - n + 1):
                ref = _fit(shape + tail, run[i : i + n])
                if ref and control_letters((ref[:-2] + "0000")[:18]) == ref[-2:]:
                    out.append(ref[:14])
    return out


def parse(text: str) -> Printed:
    """Las referencias de una foto ya leída.

    Una sola clase por foto, la más fiable: la misma parcela suele ir escrita dos veces, y
    «Parcela 26» puede ser la 25 mal leída si al lado está su referencia.
    """
    lines = [" ".join(line.split()) for line in _deaccent_upper(text).splitlines()]
    refs = [ref for line in lines for ref in _checked(line)]
    if refs:
        return Printed(refs=tuple(dict.fromkeys(refs)))
    bare = [m[1].replace(" ", "") for line in lines for m in _BARE.finditer(line)]
    if not bare:
        words = _PARCEL.sub("parcela", _POLYGON.sub("poligono", " ".join(lines)))
        pairs = polygon_parcel_from_text(words)
        bare = [f"{int(pol):03d}{int(par):05d}" for pol, par, explicit in pairs if explicit]
    return Printed(weak=tuple(dict.fromkeys(bare)))


# ── De la foto al texto ──────────────────────────────────────────────


_warned: set[str] = set()
_warn_lock = threading.Lock()


def _warn_once(message: str) -> None:
    with _warn_lock:  # las fotos se leen en varios hilos
        if message in _warned:
            return
        _warned.add(message)
    log.warning(message)


def find_tesseract(cfg: dict) -> str:
    """Ruta del programa Tesseract; ``""``, y un aviso, si no está."""
    cmd = cfg.get("geolocate", {}).get("tesseract_cmd", "")
    typical = (os.path.expandvars(p) for p in _TYPICAL)
    for path in (cmd, shutil.which("tesseract"), *typical):
        if path and os.path.isfile(path):
            return path
    _warn_once(
        "geolocate.enable_ocr está activado, pero no encuentro el programa Tesseract: no se "
        "leerán las referencias catastrales impresas en las fotos. Instálalo, indica su ruta en "
        "geolocate.tesseract_cmd o pon enable_ocr: false para no ver este aviso."
    )
    return ""


def _tesseract(data: bytes, exe: str, lang: str) -> str:
    """El texto de una foto, tal como lo da Tesseract."""
    from PIL import Image

    im = Image.open(io.BytesIO(data)).convert("L")
    k = SIDE / max(im.size)
    size = (max(1, round(im.width * k)), max(1, round(im.height * k)))
    page = io.BytesIO()
    im.resize(size, Image.Resampling.LANCZOS).save(page, "PPM")
    run = subprocess.run(
        [exe, "stdin", "stdout", "--psm", "11", "-l", lang],  # 11: texto suelto por la página
        input=page.getvalue(),
        capture_output=True,
        timeout=TIMEOUT_S,
        env={**os.environ, "OMP_THREAD_LIMIT": "1"},  # ya van varias a la vez
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if run.returncode:
        raise OSError(run.stderr.decode("utf-8", "replace").strip()[:200])
    return run.stdout.decode("utf-8", "replace")


def _read(data: bytes, exe: str, cfg: dict) -> Printed:
    """Las referencias de una foto. Se guardan por su contenido, para no leerla otra vez."""
    key = f"ocr:{VERSION}:{hashlib.md5(data).hexdigest()}"
    known = _cache.get_json(cfg, key, ttl_days=365)
    if known is None:
        try:
            text = _tesseract(data, exe, cfg["geolocate"].get("tesseract_lang") or "eng")
        except (OSError, subprocess.SubprocessError) as e:
            _warn_once(f"Tesseract no ha podido leer alguna foto: {e}")
            return Printed()
        found = parse(text)
        known = {"refs": found.refs, "weak": found.weak}
        _cache.put_json(cfg, key, known)
    return Printed(tuple(known["refs"]), tuple(known["weak"]))


def paper_share(data: bytes) -> float:
    """Qué parte de la foto es papel: clara y casi sin color."""
    from PIL import Image

    im = Image.open(io.BytesIO(data))
    im.draft("RGB", (320, 320))  # un JPEG se puede abrir ya reducido: es mucho más rápido
    im = im.convert("RGB")
    im.thumbnail((320, 320))
    return light_share(im, LIGHT)


def printed_refs(images: list[str], cfg: dict) -> Printed:
    """Referencias catastrales impresas en las fotos y planos de un anuncio.

    Si el servidor rechaza una descarga no se piden más.
    """
    if not images or not cfg.get("geolocate", {}).get("enable_ocr", False):
        return Printed()
    exe = find_tesseract(cfg)
    if not exe:
        return Printed()
    papers = []
    for src in images[:MAX_PHOTOS]:
        try:
            data = load_image(src, cfg)[0]
            share = paper_share(data)
        except ImportError:
            _warn_once("Sin Pillow no se leen las referencias impresas en las fotos.")
            return Printed()
        except RequestException as e:
            log.warning("Fotos sin leer desde %s: %s", src, e)
            break
        except Exception as e:  # noqa: BLE001
            log.info("Foto %s ilegible: %s", src, e)
            continue
        if share >= PAPER:
            papers.append((share, data))
    papers.sort(key=lambda p: -p[0])
    with ThreadPoolExecutor(WORKERS) as ex:
        found = list(ex.map(lambda p: _read(p[1], exe, cfg), papers[:MAX_READS]))
    return Printed(
        tuple(dict.fromkeys(r for f in found for r in f.refs)),
        tuple(dict.fromkeys(w for f in found for w in f.weak)),
    )
