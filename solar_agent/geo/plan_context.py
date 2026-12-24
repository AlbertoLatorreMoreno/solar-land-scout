"""El entorno de la finca en el plano, comparado con el de cada parcela finalista.

La forma (:mod:`.plan_shape`) deja a menudo varias parcelas parecidas. Lo que las separa
es lo que tienen alrededor: se coloca cada una donde el plano dibuja la finca, a su
escala, y se mira si lo de fuera coincide. La finca no cuenta: ya ha contado su forma.

* Si el plano es una **captura aérea**, se compara con la ortofoto del PNOA (IGN).
* Si es un **mapa**, con las lindes del Catastro, que ya están en local.

No usa ningún modelo. De las imágenes solo se comparan los bordes (caminos, lindes,
hileras), porque el color cambia con el año, la estación y el visor.

Se comparan pocas parcelas por plano (:data:`TOP`): cada una es una petición al IGN. Si
el plano no encaja con ninguna no se resta nada, porque puede ser de un tipo que aquí no
se reconoce (un topográfico, un croquis) o enseñar varias parcelas juntas.
"""

from __future__ import annotations

import io
import logging
import math
from concurrent.futures import ThreadPoolExecutor
from operator import mul

from . import get_session
from .catastro_atom import CadParcel, Municipality
from .plan_shape import Drawn, Plan, _parcel_shapes, light_share, overlap, same_plan

log = logging.getLogger(__name__)

SURE = 0.50  # coincidencia que en los controles no alcanzó ninguna parcela equivocada
MAYBE = 0.35  # …y la que alcanzaron muy pocas
TOP = 6  # parcelas que se colocan en cada plano: las de forma más parecida, y las finalistas
MIN_SHAPE = 0.60  # con menos parecido no tiene sentido colocarla ahí
MIN_AROUND = 0.25  # parte de la imagen que tiene que ser entorno
PAPER = 0.4  # con esta parte clara y sin color es un mapa, no una captura aérea
MARGIN = 1.16  # se pide algo más de terreno, para poder desplazar y escalar
SCALES = (0.92, 0.96, 1.0, 1.04, 1.08)
SHIFTS = (-6, -4, -2, 0, 2, 4, 6)

_VALUES, _SQUARES = range(256), [v * v for v in range(256)]


def _edges(im):
    """Intensidad de los bordes, algo difuminada para tolerar un píxel de error."""
    from PIL import ImageChops, ImageFilter, ImageOps

    im = im.convert("L").filter(ImageFilter.GaussianBlur(0.7))
    dx = ImageChops.difference(im, ImageChops.offset(im, 1, 0))
    dy = ImageChops.difference(im, ImageChops.offset(im, 0, 1))
    return ImageOps.autocontrast(ImageChops.lighter(dx, dy).filter(ImageFilter.GaussianBlur(1.0)))


def _moments(im, mask) -> tuple[float, float]:
    """Media y varianza de los píxeles de ``mask``."""
    h = im.histogram(mask)
    n = sum(h) or 1
    mean = sum(map(mul, _VALUES, h)) / n
    return mean, sum(map(mul, _SQUARES, h)) / n - mean * mean


class PlanView:
    """Un plano listo para comparar: sus bordes, y qué parte es entorno."""

    def __init__(self, small, drawn: Drawn):
        from PIL import Image, ImageDraw

        self.size = w, h = small.size
        self.drawn = drawn
        self.edges = _edges(small)
        # Fuera la finca (su forma ya cuenta) y el marco de la imagen.
        r = 1.25 * math.sqrt(drawn.area * w * h / math.pi)
        mask = Image.new("L", self.size, 0)
        draw = ImageDraw.Draw(mask)
        draw.rectangle((3, 3, w - 4, h - 4), fill=255)
        cx, cy = drawn.x * w, drawn.y * h
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=0)
        self.mask = mask
        self.around = mask.histogram()[255] / (w * h)  # fracción de la imagen que es entorno
        self.spread = _moments(self.edges, mask)[1]

    def box(self, p: CadParcel) -> tuple[float, float, float, float]:
        """Terreno (UTM) que se vería en el plano si la finca dibujada fuera ``p``."""
        w, h = self.size
        x, y = _center(p)
        k = math.sqrt(p.area_m2 / (self.drawn.area * w * h))  # metros por píxel
        return (
            x - self.drawn.x * w * k,
            y - (1 - self.drawn.y) * h * k,
            x + (1 - self.drawn.x) * w * k,
            y + self.drawn.y * h * k,
        )

    def wider(self, p: CadParcel) -> tuple[tuple, tuple[int, int]]:
        """La caja de :meth:`box` con margen, y su tamaño en píxeles."""
        x0, y0, x1, y1 = self.box(p)
        dx, dy = (x1 - x0) * (MARGIN - 1) / 2, (y1 - y0) * (MARGIN - 1) / 2
        size = tuple(2 * round(v * MARGIN / 2) for v in self.size)
        return (x0 - dx, y0 - dy, x1 + dx, y1 + dy), size

    def alike(self, reference) -> float:
        """Mejor correlación del entorno con ``reference`` (imagen de :meth:`wider`)."""
        from PIL import Image, ImageChops

        edges = _edges(reference)
        (w, h), (rw, rh) = self.size, edges.size
        if self.around <= 0 or self.spread < 1:
            return 0.0
        best = -1.0
        for s in SCALES:
            for dx in SHIFTS:
                for dy in SHIFTS:
                    x0, y0 = rw / 2 + dx - s * w / 2, rh / 2 + dy - s * h / 2
                    part = edges.transform(
                        self.size, Image.Transform.AFFINE, (s, 0, x0, 0, s, y0),
                        Image.Resampling.BILINEAR,
                    )  # fmt: skip
                    spread = _moments(part, self.mask)[1]
                    if spread < 1:
                        continue
                    # var((a + b) / 2) = (var a + var b + 2 cov) / 4
                    both = _moments(ImageChops.add(self.edges, part, 2), self.mask)[1]
                    cov = 2 * both - (self.spread + spread) / 2
                    best = max(best, cov / math.sqrt(self.spread * spread))
        return best


def _center(p: CadParcel) -> tuple[float, float]:
    """Centro de gravedad de la parcela (el del Catastro es solo un punto de dentro)."""
    area = sx = sy = 0.0
    for ring in p.rings:
        ox, oy = ring[0]
        a = cx = cy = 0.0
        for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1], strict=True):
            c = (x1 - ox) * (y2 - oy) - (x2 - ox) * (y1 - oy)
            a, cx, cy = a + c / 2, cx + (x1 + x2 - 2 * ox) * c / 6, cy + (y1 + y2 - 2 * oy) * c / 6
        if a:
            area, sx, sy = area + abs(a), sx + abs(a) * (ox + cx / a), sy + abs(a) * (oy + cy / a)
    return (sx / area, sy / area) if area else (p.x, p.y)


def boundary_map(muni: Municipality, box: tuple, size: tuple[int, int]):
    """Las lindes del Catastro en esa caja, como un mapa en blanco y negro."""
    from PIL import Image, ImageDraw

    x0, y0, x1, y1 = box
    kx, ky = size[0] / (x1 - x0), size[1] / (y1 - y0)
    im = Image.new("L", size, 255)
    draw = ImageDraw.Draw(im)
    for ref in muni._in_box(*box):
        for ring in muni.parcels[ref].rings:
            pts = [((x - x0) * kx, (y1 - y) * ky) for x, y in ring]
            draw.line([*pts, pts[0]], fill=0)
    return im


def orthophoto(cfg: dict, zone: int, box: tuple, size: tuple[int, int], layer: str = ""):
    """La ortofoto del PNOA de esa caja (WMS del IGN)."""
    from PIL import Image

    base = cfg["apis"]["pnoa_wms"]
    r = get_session(cfg).get(
        base,
        params={
            "SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetMap", "STYLES": "",
            "LAYERS": layer or cfg["apis"]["pnoa_layer"], "CRS": f"EPSG:258{zone}",
            "BBOX": ",".join(f"{v:.1f}" for v in box),
            "WIDTH": size[0], "HEIGHT": size[1], "FORMAT": "image/jpeg",
        },
        timeout=cfg["apis"].get("request_timeout_s", 30),
    )  # fmt: skip
    r.raise_for_status()
    return Image.open(io.BytesIO(r.content)).convert("RGB")


def _is_paper(small) -> bool:
    """¿Es un mapa sobre fondo claro?"""
    return light_share(small, 200) >= PAPER


class Scenes:
    """Los planos de un anuncio, y cuánto se parece el entorno de cada parcela al suyo.

    Las capturas de la galería (``captures``) solo se quedan si el entorno confirma que
    alguna parcela del municipio es la marcada: así un paisaje no cuenta como plano.
    """

    def __init__(self, muni: Municipality, plans: list[Plan], captures: list[Plan], cfg: dict):
        self.muni, self.cfg = muni, cfg
        self.online = True
        self.plans: list[Plan] = []
        self.scores: list[dict[str, float]] = []  # por plano: parcela → coincidencia
        for plan in [*plans, *captures]:
            found = self._measure(plan, self._most_alike(plan))
            if plan in plans or max(found.values(), default=0.0) >= SURE:
                self.plans.append(plan)
                self.scores.append(found)

    @property
    def shapes(self) -> list[list[int]]:
        """Las siluetas, para la prueba de forma: el mismo plano dos veces cuenta una."""
        out: list[Plan] = []
        for p in self.plans:
            if not any(same_plan(p, q) for q in out):
                out.append(p)
        return [p.shapes for p in out]

    def look(self, refs: list[str]) -> None:
        """Coloca también estas parcelas en los planos (las finalistas de la ficha)."""
        for plan, seen in zip(self.plans, self.scores, strict=True):
            seen.update(self._measure(plan, [r for r in refs if r not in seen]))

    def levels(self) -> dict[str, str]:
        """``{parcela: nivel}`` de las que se han colocado en un plano que encaja con alguna."""
        best: dict[str, float] = {}
        for seen in self.scores:
            if max(seen.values(), default=0.0) >= MAYBE:
                for ref, v in seen.items():
                    best[ref] = max(v, best.get(ref, -1.0))
        return {r: "si" if v >= SURE else "algo" if v >= MAYBE else "no" for r, v in best.items()}

    def _most_alike(self, plan: Plan) -> list[str]:
        best: dict[str, float] = {}
        for ref, shape in _parcel_shapes(self.muni).items():
            best[ref] = max(overlap(shape, d.shape) for d in plan.drawn[:2])
        top = sorted(best, key=lambda r: (-best[r], r))[:TOP]
        return [r for r in top if best[r] >= MIN_SHAPE]

    def _measure(self, plan: Plan, refs: list[str]) -> dict[str, float]:
        shapes = _parcel_shapes(self.muni)
        views = [PlanView(plan.small, d) for d in plan.drawn[:2]]
        todo = []
        for ref in refs:
            for view in views:
                alike = overlap(shapes.get(ref, 0), view.drawn.shape)
                if alike >= MIN_SHAPE and view.around >= MIN_AROUND:
                    todo.append((ref, view, *view.wider(self.muni.parcels[ref])))
        todo = [t for t in todo if 40 <= t[2][2] - t[2][0] <= 20_000]
        aerial = bool(todo) and not _is_paper(plan.small)
        photos = [None] * len(todo)
        if aerial:
            with ThreadPoolExecutor(4) as ex:
                photos = list(ex.map(lambda t: self._photo(t[2], t[3]), todo))
        out: dict[str, float] = {}
        for (ref, view, box, size), photo in zip(todo, photos, strict=True):
            score = view.alike(boundary_map(self.muni, box, size))
            if photo is not None:
                score = max(score, view.alike(photo))
            elif aerial and score < SURE:
                continue  # sin ortofoto no se sabe: ni suma ni resta
            out[ref] = max(score, out.get(ref, -1.0))
        return out

    def _photo(self, box: tuple, size: tuple[int, int]):
        if not self.online:
            return None
        try:
            return orthophoto(self.cfg, self.muni.zone, box, size)
        except Exception as e:  # noqa: BLE001
            self.online = False  # no insistir: cada espera es larga
            log.warning("Sin ortofoto del IGN, no se coteja el entorno: %s", e)
            return None
