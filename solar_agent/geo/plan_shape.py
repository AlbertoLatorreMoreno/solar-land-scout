"""La finca dibujada en el plano de un anuncio, comparada con las parcelas del municipio.

Muchos anuncios traen como «plano» una captura del Catastro o una ortofoto con la
finca rellena de color o con el borde marcado, o solo su contorno trazado en negro sobre
una cuadrícula. Aquí se recorta esa mancha y se
mide cuánto se parece su **forma** a la de cada parcela: intersección entre unión
de las dos siluetas, centradas y llevadas al mismo tamaño (no hace falta conocer
la escala). Se da por hecho que el norte está arriba, como en esos visores.

Las fotos de la galería también traen a veces capturas con la finca marcada, sin que el
portal las llame plano. :func:`captures` las busca, pero un paisaje con algo de color
vivo puede colarse: quien las use tiene que comprobar que son de este municipio
(:mod:`.plan_context`).

No usa ningún modelo. Los croquis con algo más que el contorno, las distribuciones
de una vivienda y los rectángulos de relleno se ignoran. Una silueta corriente, como un
rectángulo, se parece a muchas parcelas, y por eso no distingue ninguna: de eso se
encarga :mod:`solar_agent.evidence`, que cuenta cuántas del municipio se parecen
igual. Necesita Pillow; sin él no hay prueba de forma.
"""

from __future__ import annotations

import io
import ipaddress
import logging
import math
import os
import socket
import time
from collections import OrderedDict
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

from requests import RequestException, Session
from requests.adapters import HTTPAdapter
from requests.exceptions import ConnectionError as Unreachable
from requests.utils import select_proxy
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.util import parse_url

from ..config import PACKAGE_DIR
from . import get_session
from .catastro_atom import Municipality, is_public_domain

log = logging.getLogger(__name__)

GRID = 64  # lado de la rejilla en la que se comparan las siluetas
SPAN = 3.0  # lado de la rejilla, en raíces de la superficie
EDGE = 360  # la imagen se reduce a este lado: basta para la forma
MIN_SATURATION = 18  # diferencia entre el canal más y el menos intenso (0–255)
TOLERANCE = 26  # diferencia por canal para ser del mismo color
MAX_COLORS = 12  # colores que se prueban por plano
MAX_MASKS = 4  # manchas que se comparan por plano
MAX_BOXINESS = 0.93  # más llena que esto su caja, es un rectángulo: no distingue nada
SAME_PLAN = 0.97  # parecido de la mancha principal para ser el mismo plano
MARK_SATURATION = 90  # lo mismo que MIN_SATURATION, para una marca puesta sobre una foto…
MARK_ALONE = 0.9  # …y qué parte de lo que hay de su color tiene que estar en ella
THUMB = 128  # lado de la miniatura que se guarda para comparar el entorno
MIN_AREA_M2 = 100.0

KEEP = 128  # descargas que se recuerdan: la misma foto se mira para varias cosas
RETRY_S = 300  # lo que tarda en volver a pedirse una que el servidor ha rechazado

_EXT = {".jpg": "jpeg", ".jpeg": "jpeg", ".png": "png", ".gif": "gif", ".webp": "webp"}
_ASKED: OrderedDict[str, tuple[float, object]] = OrderedDict()  # cuándo, y qué llegó o el error


# Las direcciones y las rutas de las fotos las escribe quien publica el anuncio: de
# internet solo se baja de servidores públicos, y del disco solo lo que es del proyecto.

_GLOBAL_V6 = ipaddress.ip_network("2000::/3")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def _is_public(ip: str) -> bool:
    """Si la dirección es de internet: ni este equipo, ni la red de casa, ni de enlace local."""
    addr = ipaddress.ip_address(ip.split("%")[0])
    if addr.version == 6:
        inside = addr.ipv4_mapped or addr.sixtofour  # las que llevan dentro una IPv4
        if addr in _NAT64:
            inside = ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF)
        if inside is None and addr not in _GLOBAL_V6:
            return False
        addr = inside or addr
    return addr.is_global and not addr.is_multicast


class _OnlyPublic:
    """Conexión que se corta, antes de pedir nada, si ha ido a parar a una red que no es pública.

    Se mira la dirección a la que se ha conectado, no el nombre: vale igual para las
    redirecciones y para un nombre que apunte a casa.
    """

    def _new_conn(self):
        sock = super()._new_conn()
        ip = sock.getpeername()[0]
        if not _is_public(ip):
            sock.close()
            raise ValueError(f"dirección de este equipo o de la red local: {self.host} ({ip})")
        return sock


class _Connection(_OnlyPublic, HTTPConnection):
    pass


class _SecureConnection(_OnlyPublic, HTTPSConnection):
    pass


class _Pool(HTTPConnectionPool):
    ConnectionCls = _Connection


class _SecurePool(HTTPSConnectionPool):
    ConnectionCls = _SecureConnection


def _check_destination(url: str) -> None:
    """Con un proxy la conexión es a él: antes de pedir nada se mira adónde apunta el nombre."""
    host = (parse_url(url).host or "").strip("[]")
    try:
        found = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError as e:
        raise Unreachable(f"no se puede comprobar la dirección de {host}: {e}") from e
    for *_, address in found:
        if not _is_public(address[0]):
            raise ValueError(f"dirección de este equipo o de la red local: {host} ({address[0]})")


class _PublicAdapter(HTTPAdapter):
    def send(self, request, **kwargs):  # pasa por aquí cada salto de una redirección
        if select_proxy(request.url, kwargs.get("proxies")):
            _check_destination(request.url)
        return super().send(request, **kwargs)

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": _Pool, "https": _SecurePool}


_PHOTOS: Session | None = None


def _photo_session(cfg: dict) -> Session:
    """Como la sesión compartida, pero solo para servidores públicos."""
    global _PHOTOS
    if _PHOTOS is None:
        shared = get_session(cfg)
        s = Session()
        s.headers.update(shared.headers)
        adapter = _PublicAdapter(max_retries=shared.get_adapter("https://").max_retries)
        s.mount("https://", adapter)
        s.mount("http://", adapter)
        _PHOTOS = s
    return _PHOTOS


def sheets_folder(cfg: dict) -> Path:
    """Donde se dejan las láminas que el agente tiene que abrir (:mod:`..agents.aerial`)."""
    cache = Path(cfg.get("apis", {}).get("cache_dir", ".cache")).expanduser()
    return Path(os.path.abspath(cache)) / "laminas"


def _project_folders(cfg: dict) -> list[Path]:
    """Las carpetas del proyecto: las únicas donde valen las rutas locales.

    La de trabajo; la del código, si es una copia del repositorio; y la que tiene la caché,
    porque el servidor del agente arranca en una carpeta temporal y la conoce por ahí.
    """
    folders = [Path.cwd()]
    if (PACKAGE_DIR.parent / "pyproject.toml").is_file():
        folders.append(PACKAGE_DIR.parent)
    cache = cfg.get("apis", {}).get("cache_dir", ".cache")
    cache = Path(os.path.abspath(Path(cache).expanduser()))
    # Llevar la caché a ~/Documents/cache o ~/.cache/solar no hace del proyecto esas carpetas.
    if cache.name == ".cache" or cache.parent.parent != Path.home():
        folders.append(cache.parent)
    folders.append(sheets_folder(cfg))
    # La carpeta personal, o una que la contenga, no es la de un proyecto.
    return [f for f in folders if f != f.parent and not Path.home().is_relative_to(f)]


def data_file(src: str, cfg: dict) -> Path:
    """La ruta de ``src``, si cae dentro de una carpeta del proyecto (:func:`_project_folders`)."""
    folders = _project_folders(cfg)
    path = Path(os.path.abspath(src))
    # Una ruta de red de fuera ni se resuelve: hacerlo ya es conectarse a ese equipo.
    if not str(path).startswith(("\\\\", "//")) or any(path.is_relative_to(f) for f in folders):
        real = path.resolve()  # da igual por dónde se entre, y un enlace puede salirse
        if any(real.is_relative_to(f.resolve()) for f in folders):
            return real
    raise ValueError(f"fuera de las carpetas de datos del proyecto: {src}")


def _download(src: str, cfg: dict) -> tuple[bytes, str]:
    r = _photo_session(cfg).get(src, timeout=cfg["apis"].get("request_timeout_s", 30))
    r.raise_for_status()
    ct = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    fmt = ct.split("/")[-1] if ct.startswith("image/") else ""
    if not fmt:
        fmt = next((v for k, v in _EXT.items() if k in src.lower()), "jpeg")
    return r.content, fmt.replace("jpg", "jpeg")


def load_image(src: str, cfg: dict) -> tuple[bytes, str]:
    """``(bytes, formato)`` de una foto del anuncio, por URL o ruta.

    Lanza ``ValueError`` con las direcciones que no son de internet y con las rutas de fuera
    del proyecto (:func:`data_file`).

    Las últimas descargas se recuerdan, y los rechazos también: ni se baja dos veces la
    misma foto ni se insiste con una que el servidor no quiere dar.
    """
    if src.startswith(("http://", "https://")):
        when, got = _ASKED.get(src, (0.0, None))
        if got is None or (isinstance(got, Exception) and time.time() - when > RETRY_S):
            try:
                got = _download(src, cfg)
            except RequestException as e:
                got = e
            _ASKED[src] = (time.time(), got)
            while len(_ASKED) > KEEP:
                _ASKED.popitem(last=False)
        if isinstance(got, Exception):
            raise got
        return got
    try:
        path = data_file(src, cfg)
    except ValueError as e:
        log.warning("No se abre: %s", e)
        raise
    fmt = _EXT.get(path.suffix.lower())
    if not fmt:
        raise ValueError(f"no es una imagen: {src}")
    return path.read_bytes(), fmt


def light_share(im, light: int) -> float:
    """Qué parte de la imagen es más clara que ``light`` (0–255) y casi sin color."""
    _, saturation, value = im.convert("HSV").split()
    pale = value.histogram(saturation.point(lambda v: 255 * (v < 60)))
    return sum(pale[light + 1 :]) / (im.width * im.height)


# ── De la imagen a la silueta ────────────────────────────────────────


def _flood(seed: int, inside: int, row: int) -> int:
    """Lo que se alcanza desde ``seed`` sin salir de ``inside`` (imágenes de un bit por píxel)."""
    seed &= inside
    runs = []  # huecos de 1, 2, 4… píxeles seguidos: una fila entera se llena de una vez
    step, clear = 1, inside
    while step < row and clear:
        runs.append((step, clear))
        clear &= clear >> step
        step *= 2
    while True:
        grown = ((seed + inside) ^ inside | seed) & inside
        for step, clear in runs:
            grown |= grown >> step & clear
        grown |= (grown << row | grown >> row) & inside
        if grown == seed:
            return seed
        seed = grown


def _inner_blob(mask):
    """La mayor mancha que no toca el borde de la imagen, con los huecos rellenos.

    Rellenar los huecos sirve para dos cosas: quita rótulos y marcas de agua, y
    convierte un borde cerrado en la finca que encierra. Los trazos (menos de cinco
    píxeles de grueso) no cuentan. ``mask`` y lo que devuelve son imágenes de 0 y 255.
    """
    from PIL import Image

    w, h = mask.size
    row = (w // 8 + 1) * 8  # al menos una columna vacía: así una fila no pasa a la siguiente

    def bits(im) -> int:
        wide = Image.new("L", (row, h))
        wide.paste(im, (0, 0))
        return int.from_bytes(wide.convert("1", dither=Image.Dither.NONE).tobytes(), "big")

    whole = bits(Image.new("L", (w, h), 255))
    core = Image.new("L", (w, h))
    core.paste(255, (1, 1, w - 1, h - 1))
    edge, on = whole ^ bits(core), bits(mask)
    filled = whole ^ _flood(edge, whole ^ on, row)
    filled ^= _flood(edge, filled, row)  # fuera las que tocan el borde
    solid = filled
    for step in (1, 1, row, row):
        solid &= solid << step & solid >> step
    best, size = 0, 0
    while solid:
        blob = _flood(solid & -solid, filled, row)
        solid &= ~blob
        if blob.bit_count() > size:
            best, size = blob, blob.bit_count()
    if not 0.0015 * w * h <= size <= 0.7 * w * h or size < 60:
        return None
    out = Image.frombytes("1", (row, h), best.to_bytes(row * h // 8, "big"))
    return out.crop((0, 0, w, h)).convert("L")


@dataclass(frozen=True)
class Drawn:
    """Una finca dibujada en un plano: su silueta y dónde cae en la imagen."""

    shape: int  # la silueta centrada y a escala, como un entero de ``GRID``² bits
    x: float  # centro y superficie, en fracciones del ancho, el alto y el total
    y: float
    area: float
    alone: float = 1.0  # qué parte de lo que hay de su color está en ella


def _to_grid(blob, w: int, h: int, alone: float = 1.0) -> Drawn:
    from PIL import Image

    on = [i for i, v in enumerate(blob) if v]
    cx = sum(i % w for i in on) / len(on) + 0.5
    cy = sum(i // w for i in on) / len(on) + 0.5
    k = SPAN * math.sqrt(len(on)) / GRID
    im = Image.frombytes("L", (w, h), bytes(blob)).transform(
        (GRID, GRID), Image.Transform.AFFINE,
        (k, 0, cx - k * GRID / 2, 0, k, cy - k * GRID / 2), Image.Resampling.NEAREST,
    )  # fmt: skip
    shape = int.from_bytes(im.point(lambda v: 255 * (v > 0)).convert("1").tobytes(), "big")
    return Drawn(shape, cx / w, cy / h, len(on) / (w * h), alone)


def overlap(a: int, b: int) -> float:
    """Intersección entre unión de dos siluetas (1 = idénticas)."""
    union = (a | b).bit_count()
    return (a & b).bit_count() / union if union else 0.0


def _colors(im, vivid: int = MIN_SATURATION) -> list[tuple]:
    """Colores vivos del plano, del más al menos frecuente."""
    from PIL import ImageChops

    w, h = im.size
    # Lo apagado, a negro: no puede salir elegido, y una foto tiene decenas de miles de tonos.
    r, g, b = im.split()
    high = ImageChops.lighter(ImageChops.lighter(r, g), b)
    low = ImageChops.darker(ImageChops.darker(r, g), b)
    dull = ImageChops.subtract(high, low).point(lambda v: 255 * (v < vivid - 30))
    im = im.copy()
    im.paste((0, 0, 0), mask=dull)
    groups: dict[tuple, list] = {}  # tonos casi iguales: cuántos píxeles y el más repetido
    for n, rgb in sorted(im.getcolors(w * h) or [], reverse=True):
        g = groups.setdefault(tuple(v >> 4 for v in rgb), [0, rgb])
        g[0] += n
    out: list[tuple] = []
    for n, c in sorted(groups.values(), reverse=True):
        if n < 0.001 * w * h or len(out) >= MAX_COLORS:
            break
        new = all(max(abs(a - b) for a, b in zip(c, k, strict=True)) > TOLERANCE for k in out)
        if new and max(c) - min(c) >= vivid:
            out.append(c)
    return out


def with_color(plans: list[str], cfg: dict) -> list[str]:
    """Los planos que tienen algún color: los únicos que merece la pena enseñar al agente.

    Lo que se anuncia como plano es a menudo un rectángulo de relleno, un croquis a
    mano o la distribución de una vivienda. Los del Catastro y las ortofotos tienen
    color. Lo que no se pueda abrir se deja pasar.
    """
    out = []
    for src in plans:
        try:
            from PIL import Image

            im = Image.open(io.BytesIO(load_image(src, cfg)[0])).convert("RGB")
            im.thumbnail((EDGE, EDGE))
            keep = bool(_colors(im))
        except Exception as e:  # noqa: BLE001
            log.info("Plano %s sin comprobar: %s", src, e)
            keep = True
        if keep:
            out.append(src)
    return out


def _traced_outline(im) -> list[Drawn]:
    """La finca de un contorno negro, si es lo único que hay dibujado.

    Los portales dejan trazar la finca sobre el mapa y guardan solo la línea. Si
    hay más trazos es otra cosa: un croquis, o las paredes de una vivienda.
    """
    from PIL import ImageChops, ImageFilter

    im = im.copy()
    im.thumbnail((2 * EDGE, 2 * EDGE))  # la línea es fina
    w, h = im.size
    dark = im.convert("L").point(lambda v: 255 * (v < 90))
    blob = _inner_blob(dark.filter(ImageFilter.MaxFilter(3)))
    if blob is None:
        return []
    box, size = blob.getbbox(), blob.histogram()[255]
    if size >= MAX_BOXINESS * (box[2] - box[0]) * (box[3] - box[1]):
        return []
    edge = ImageChops.subtract(
        blob.filter(ImageFilter.MaxFilter(3)), blob.filter(ImageFilter.MinFilter(11))
    )
    on_edge = ImageChops.multiply(dark, edge).histogram()[255]
    if on_edge < 0.95 * dark.histogram()[255]:
        return []
    return [_to_grid(blob.tobytes(), w, h)]


def highlighted_shapes(data: bytes) -> list[int]:
    """Siluetas de las fincas dibujadas en un plano (:func:`highlighted`)."""
    return [d.shape for d in highlighted(data)]


def highlighted(data: bytes, vivid: int = MIN_SATURATION) -> list[Drawn]:
    """Las manchas de color de un plano, de la más llamativa a la menos.

    Si no tiene color, la del contorno negro que tenga trazado. ``vivid``: lo vivo que
    tiene que ser el color.
    """
    from PIL import Image, ImageChops, ImageFilter

    im = Image.open(io.BytesIO(data)).convert("RGB")
    full = im
    im = im.copy()
    im.thumbnail((EDGE, EDGE))
    w, h = im.size

    def blobs(near):
        """La mancha rellena (sin motas) y la que encierra un borde (engordado para que cierre)."""
        blob = _inner_blob(near.filter(ImageFilter.MedianFilter(3)))
        if blob:
            yield blob
        blob = _inner_blob(near.filter(ImageFilter.MaxFilter(3)))
        if blob:
            yield blob.filter(ImageFilter.MinFilter(3))

    found: list[tuple[float, Drawn]] = []

    def keep(near, vivid: int) -> None:
        for blob in blobs(near):
            box, size = blob.getbbox(), blob.histogram()[255]
            if size < 40 or size >= MAX_BOXINESS * (box[2] - box[0]) * (box[3] - box[1]):
                continue
            # Un trazo o el filo de otra mancha: casi desaparece al adelgazarlo.
            if blob.filter(ImageFilter.MinFilter(5)).histogram()[255] < 0.2 * size:
                continue
            inside = near.histogram(blob.filter(ImageFilter.MaxFilter(5)))[255]
            drawn = _to_grid(blob.tobytes(), w, h, inside / near.histogram()[255])
            if all(overlap(drawn.shape, d.shape) < 0.95 for _, d in found):
                found.append((vivid * math.sqrt(size), drawn))

    colors = _colors(im, vivid)
    if not colors:
        return _traced_outline(full)
    for c in colors:
        diff = ImageChops.difference(im, Image.new("RGB", (w, h), c)).split()
        far = ImageChops.lighter(ImageChops.lighter(diff[0], diff[1]), diff[2])
        keep(far.point(lambda v: 255 * (v <= TOLERANCE)), max(c) - min(c))
    found.sort(key=lambda t: (-t[0], -t[1].shape))
    return [d for _, d in found[:MAX_MASKS]]


@dataclass(frozen=True, eq=False)
class Plan:
    """Un plano o una captura del anuncio, ya leído."""

    src: str
    drawn: list[Drawn]
    small: object  # miniatura (imagen de Pillow), para comparar el entorno

    @property
    def shapes(self) -> list[int]:
        return [d.shape for d in self.drawn]


_SEEN: dict[tuple[str, int], Plan] = {}  # para no bajar ni recortar dos veces lo mismo


def _read(src: str, cfg: dict, vivid: int = MIN_SATURATION) -> Plan:
    from PIL import Image

    if (src, vivid) not in _SEEN:
        data = load_image(src, cfg)[0]
        im = Image.open(io.BytesIO(data)).convert("RGB")
        k = THUMB / max(im.size)
        size = (max(8, round(im.width * k)), max(8, round(im.height * k)))
        small = im.resize(size, Image.Resampling.LANCZOS)
        _SEEN[src, vivid] = Plan(src, highlighted(data, vivid), small)
    return _SEEN[src, vivid]


def read_plans(plans: list[str], cfg: dict) -> list[Plan]:
    """Los planos de un anuncio con alguna finca dibujada; los que no se puedan leer se omiten.

    El mismo plano dos veces (en dos anuncios de la misma finca) cuenta una.
    """
    vcfg = cfg.get("verifier", {})
    if not vcfg.get("plan_shape", True):
        return []
    out: list[Plan] = []
    for src in plans[: int(vcfg.get("max_plans", 3))]:
        try:
            new = _read(src, cfg)
            if new.drawn and not any(same_plan(new, old) for old in out):
                out.append(new)
        except ImportError:
            log.info("Sin Pillow no se compara la forma de los planos")
            return []
        except Exception as e:  # noqa: BLE001
            log.warning("Plano %s ilegible: %s", src, e)
    return out


def same_plan(a: Plan, b: Plan) -> bool:
    return overlap(a.drawn[0].shape, b.drawn[0].shape) >= SAME_PLAN


def plan_shapes(plans: list[str], cfg: dict) -> list[list[int]]:
    """Siluetas de cada plano de un anuncio (:func:`read_plans`)."""
    return [p.shapes for p in read_plans(plans, cfg)]


def captures(photos: list[str], cfg: dict) -> list[Plan]:
    """Las fotos de la galería que parecen una captura con la finca marcada.

    Una marca es de un color vivo que apenas aparece en el resto de la foto. Si el
    servidor rechaza una descarga no se piden más.
    """
    vcfg = cfg.get("verifier", {})
    if not vcfg.get("plan_shape", True):
        return []
    out = []
    for src in photos[: int(vcfg.get("max_gallery", 40))]:
        try:
            seen = _read(src, cfg, MARK_SATURATION)
        except ImportError:
            return []
        except RequestException as e:
            log.warning("Galería sin mirar desde %s: %s", src, e)
            break
        except Exception as e:  # noqa: BLE001
            log.info("Foto %s ilegible: %s", src, e)
            continue
        marks = [d for d in seen.drawn if d.alone >= MARK_ALONE][:2]
        if marks:
            out.append(replace(seen, drawn=marks))
    return out


# ── De las parcelas a la silueta ─────────────────────────────────────


def outline(rings: list) -> int | None:
    """Silueta de una parcela, o de varias juntas, a partir de sus anillos en metros."""
    from PIL import Image, ImageDraw

    area = sx = sy = 0.0
    for ring in rings:
        a = cx = cy = 0.0
        ox, oy = ring[0]
        for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1], strict=True):
            x1, y1, x2, y2 = x1 - ox, y1 - oy, x2 - ox, y2 - oy
            c = x1 * y2 - x2 * y1
            a, cx, cy = a + c / 2, cx + (x1 + x2) * c / 6, cy + (y1 + y2) * c / 6
        if a:
            area, sx, sy = (
                area + abs(a),
                sx + abs(a) * (ox + cx / a),
                sy + abs(a) * (oy + cy / a),
            )
    if area < MIN_AREA_M2:
        return None
    x0, y0, k = sx / area, sy / area, GRID / (SPAN * math.sqrt(area))
    im = Image.new("1", (GRID, GRID))
    draw = ImageDraw.Draw(im)
    for ring in rings:
        pts = [((x - x0) * k + GRID / 2, GRID / 2 - (y - y0) * k) for x, y in ring]
        if len(pts) > 2:
            draw.polygon(pts, fill=1)
    return int.from_bytes(im.tobytes(), "big")


@lru_cache(maxsize=4)
def _parcel_shapes(muni: Municipality) -> dict[str, int]:
    shapes = {
        ref: outline(p.rings)
        for ref, p in muni.parcels.items()
        if not is_public_domain(ref) and p.area_m2 >= MIN_AREA_M2
    }
    return {ref: shape for ref, shape in shapes.items() if shape is not None}


def shape_scores(muni: Municipality, shapes: list[int]) -> dict[str, float]:
    """Parecido de cada parcela con la silueta que más se le parece del anuncio."""
    if not shapes:
        return {}
    return {r: max(overlap(p, s) for s in shapes) for r, p in _parcel_shapes(muni).items()}
