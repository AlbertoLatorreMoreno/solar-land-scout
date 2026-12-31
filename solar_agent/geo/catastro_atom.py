"""Parcelas catastrales de un municipio entero (servicio ATOM INSPIRE del Catastro).

El WFS del Catastro sirve cajas de 2 km y tarda ~10 s por consulta; el ATOM da
**todas** las parcelas de un municipio en un zip (1–8 MB), gratis y sin
registro, con su geometría (EPSG:258xx, metros), superficie y punto de
referencia. Con eso, generar candidatas y comprobar **linderos** se hace en
local:

* los caminos, carreteras y arroyos son parcelas propias, con número ≥ 9000
  dentro de su polígono (dominio público);
* el límite de término se ve como una vecina de otro municipio.

Los zips se guardan en ``<cache_dir>/atom/``. Fuente: Dirección General del
Catastro; los datos originales no se publican (licencia de descarga).
"""

from __future__ import annotations

import io
import logging
import math
import os
import re
import threading
import time
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import requests

from . import get_session
from .cache import get_json, put_json
from .municipios import (
    PROVINCIA,
    clave_municipio,
    municipio_oficial,
    municipios_oficiales,
)
from .nomenclator import plain, settlement_municipalities

log = logging.getLogger(__name__)

ATOM_PROVINCE = (
    "https://www.catastro.hacienda.gob.es/INSPIRE/CadastralParcels/{p}/ES.SDGC.CP.atom_{p}.xml"
)
PROVINCE_CODES = {
    "ALMERIA": "04", "CADIZ": "11", "CORDOBA": "14", "GRANADA": "18",
    "HUELVA": "21", "JAEN": "23", "MALAGA": "29", "SEVILLA": "41",
}  # fmt: skip
# La gerencia de Jerez lleva ocho municipios de Cádiz (Arcos, Jerez, Villamartín…) en un
# índice aparte y con códigos propios.
SECOND_INDEX = {"11": "53"}
_LINK = re.compile(r'href="([^"]*/(\d{5})-([^/"]+)/A\.ES\.SDGC\.CP\.\d{5}\.zip)"')
_MEMBER = re.compile(
    r'<cp:CadastralParcel gml:id="ES\.SDGC\.CP\.([0-9A-Z]{14})">(.*?)</cp:CadastralParcel>', re.S
)
_RUSTIC = re.compile(r"^\d{5}[A-Z]\d{8}$")


def is_public_domain(ref: str) -> bool:
    """Camino, carretera, arroyo…: parcela rústica con número ≥ 9000."""
    return bool(_RUSTIC.match(ref)) and int(ref[9:]) >= 9000


# ── Proyección UTM (ETRS89 ≈ WGS84 a esta escala) ────────────────────


def to_utm(lat: float, lon: float, zone: int) -> tuple[float, float]:
    a, f, k0 = 6378137.0, 1 / 298.257222101, 0.9996
    e2 = f * (2 - f)
    ep2 = e2 / (1 - e2)
    phi, lam = math.radians(lat), math.radians(lon)
    lam0 = math.radians(zone * 6 - 183)
    n = a / math.sqrt(1 - e2 * math.sin(phi) ** 2)
    t, c = math.tan(phi) ** 2, ep2 * math.cos(phi) ** 2
    aa = math.cos(phi) * (lam - lam0)
    m = a * (
        (1 - e2 / 4 - 3 * e2**2 / 64 - 5 * e2**3 / 256) * phi
        - (3 * e2 / 8 + 3 * e2**2 / 32 + 45 * e2**3 / 1024) * math.sin(2 * phi)
        + (15 * e2**2 / 256 + 45 * e2**3 / 1024) * math.sin(4 * phi)
        - (35 * e2**3 / 3072) * math.sin(6 * phi)
    )
    x = (
        k0
        * n
        * (aa + (1 - t + c) * aa**3 / 6 + (5 - 18 * t + t * t + 72 * c - 58 * ep2) * aa**5 / 120)
    )
    y = k0 * (
        m
        + n
        * math.tan(phi)
        * (
            aa * aa / 2
            + (5 - t + 9 * c + 4 * c * c) * aa**4 / 24
            + (61 - 58 * t + t * t + 600 * c - 330 * ep2) * aa**6 / 720
        )
    )
    return x + 500000.0, y


# ── Geometría ─────────────────────────────────────────────────────────


@dataclass
class CadParcel:
    ref: str
    area_m2: float
    rings: list  # anillos exteriores: [[(x, y), …], …] en metros
    x: float  # punto de referencia (o centroide)
    y: float
    bbox: tuple = field(default=(0, 0, 0, 0))


def from_utm(x: float, y: float, zone: int) -> tuple[float, float]:
    """Inversa de :func:`to_utm` (por aproximaciones; error < 1 cm en España)."""
    lat, lon = y / 111_000.0, zone * 6.0 - 183.0
    for _ in range(12):
        px, py = to_utm(lat, lon, zone)
        lat += (y - py) / 110_950.0
        lon += (x - px) / (111_320.0 * math.cos(math.radians(lat)))
    return lat, lon


def _centroid(ring) -> tuple[float, float]:
    a = cx = cy = 0.0
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1], strict=True):
        cr = x1 * y2 - x2 * y1
        a += cr
        cx += (x1 + x2) * cr
        cy += (y1 + y2) * cr
    if abs(a) < 1e-9:
        return sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring)
    return cx / (3 * a), cy / (3 * a)


def _segments(p: CadParcel):
    for ring in p.rings:
        yield from zip(ring, ring[1:] + ring[:1], strict=True)


def _near_segments(p: CadParcel, box: tuple) -> list:
    """Tramos del contorno de ``p`` cuya caja toca ``box``."""
    bx0, by0, bx1, by1 = box
    out = []
    for a, b in _segments(p):
        if (
            max(a[0], b[0]) >= bx0
            and min(a[0], b[0]) <= bx1
            and max(a[1], b[1]) >= by0
            and min(a[1], b[1]) <= by1
        ):
            out.append((a, b))
    return out


def _touches(pt, segments: list, tol: float) -> bool:
    """¿Está el punto a ``tol`` metros o menos de alguno de los tramos?"""
    x, y = pt
    x0, y0, x1, y1 = x - tol, y - tol, x + tol, y + tol
    for a, b in segments:  # casi todos quedan lejos: primero, su caja
        if (
            (a[0] >= x0 or b[0] >= x0)
            and (a[0] <= x1 or b[0] <= x1)
            and (a[1] >= y0 or b[1] >= y0)
            and (a[1] <= y1 or b[1] <= y1)
            and _dist_point_segment(pt, a, b) <= tol
        ):
            return True
    return False


def _shares(ps: list, qs: list, tol: float, min_len: float) -> bool:
    """¿Suman ``min_len`` metros los tramos ``ps`` con los dos extremos pegados a ``qs``?"""
    total = 0.0
    for a, b in ps:
        if _touches(a, qs, tol) and _touches(b, qs, tol):
            total += math.hypot(b[0] - a[0], b[1] - a[1])
            if total >= min_len:
                return True
    return False


def _dist_point_segment(pt, a, b) -> float:
    (x, y), (x1, y1), (x2, y2) = pt, a, b
    dx, dy = x2 - x1, y2 - y1
    ln = dx * dx + dy * dy
    t = 0.0 if ln == 0 else max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / ln))
    return math.hypot(x - (x1 + t * dx), y - (y1 + t * dy))


_SECTORS = ["N", "NE", "E", "SE", "S", "SO", "O", "NO"]


def parse_gml(text: str) -> tuple[int, dict[str, CadParcel]]:
    """``(huso UTM, {ref: CadParcel})`` de un GML ``cadastralparcel`` del ATOM."""
    m = re.search(r"EPSG/0/258(\d\d)", text[:200000])
    zone = int(m.group(1)) if m else 30
    out: dict[str, CadParcel] = {}
    for ref, body in _MEMBER.findall(text):
        am = re.search(r"<cp:areaValue[^>]*>([\d.]+)<", body)
        rings = []
        for pl in re.findall(
            r"<gml:exterior>.*?<gml:posList[^>]*>([^<]+)</gml:posList>", body, re.S
        ):
            v = [float(x) for x in pl.split()]
            pts = list(zip(v[0::2], v[1::2], strict=False))
            if len(pts) > 1 and pts[0] == pts[-1]:
                pts = pts[:-1]
            if len(pts) >= 3:
                rings.append(pts)
        if not rings:
            continue
        rp = re.search(r"<cp:referencePoint>.*?<gml:pos>\s*([-\d.]+)\s+([-\d.]+)", body, re.S)
        x, y = (float(rp.group(1)), float(rp.group(2))) if rp else _centroid(rings[0])
        xs = [px for r in rings for px, _ in r]
        ys = [py for r in rings for _, py in r]
        out[ref] = CadParcel(
            ref,
            float(am.group(1)) if am else 0.0,
            rings,
            x,
            y,
            (min(xs), min(ys), max(xs), max(ys)),
        )
    return zone, out


class Municipality:
    """Todas las parcelas de un municipio, con índice espacial en rejilla."""

    def __init__(self, code: str, zone: int, parcels: dict[str, CadParcel], cell: float = 250.0):
        self.code, self.zone, self.parcels, self.cell = code, zone, parcels, cell
        self.grid: dict[tuple[int, int], set[str]] = defaultdict(set)
        for p in parcels.values():
            x0, y0, x1, y1 = p.bbox
            for i in range(int(x0 // cell), int(x1 // cell) + 1):
                for j in range(int(y0 // cell), int(y1 // cell) + 1):
                    self.grid[(i, j)].add(p.ref)

    def _in_box(self, x0, y0, x1, y1) -> set[str]:
        out: set[str] = set()
        for i in range(int(x0 // self.cell), int(x1 // self.cell) + 1):
            for j in range(int(y0 // self.cell), int(y1 // self.cell) + 1):
                out |= self.grid.get((i, j), set())
        return out

    def near(self, lat: float, lon: float, radius_m: float) -> list[tuple[CadParcel, float]]:
        """Parcelas cuyo punto de referencia está a ≤ ``radius_m`` de un punto WGS84."""
        x, y = to_utm(lat, lon, self.zone)
        refs = self._in_box(x - radius_m, y - radius_m, x + radius_m, y + radius_m)
        out = []
        for r in refs:
            p = self.parcels[r]
            d = math.hypot(p.x - x, p.y - y)
            if d <= radius_m:
                out.append((p, d))
        return sorted(out, key=lambda t: t[1])

    def touching(self, ref: str, tol: float = 1.0, min_len: float = 5.0) -> set[str]:
        """Parcelas que comparten lindero con ``ref``, visto desde cualquiera de las dos.

        Un camino o un arroyo tienen tramos rectos más largos que una finca: desde
        el camino, los extremos del tramo caen lejos de ella; desde la finca, no.
        """
        p = self.parcels[ref]
        x0, y0, x1, y1 = p.bbox
        out = set()
        for r in self._in_box(x0 - 2, y0 - 2, x1 + 2, y1 + 2):
            q = self.parcels[r]
            qx0, qy0, qx1, qy1 = q.bbox
            if r == ref or qx0 > x1 + 2 or qx1 < x0 - 2 or qy0 > y1 + 2 or qy1 < y0 - 2:
                continue
            ps = _near_segments(p, (qx0 - tol, qy0 - tol, qx1 + tol, qy1 + tol))
            if not ps:
                continue
            qs = _near_segments(q, (x0 - tol, y0 - tol, x1 + tol, y1 + tol))
            if _shares(qs, ps, tol, min_len) or _shares(ps, qs, tol, min_len):
                out.add(r)
        return out

    def neighbours(self, ref: str, others: list[Municipality] | None = None, tol: float = 1.0,
                   min_len: float = 5.0) -> list[dict]:  # fmt: skip
        """Vecinas de una parcela: ``[{ref, rumbo, tipo, m}]``.

        ``tipo``: ``dominio_publico`` (camino, carretera, arroyo), ``otro_termino``
        (otro municipio: límite de término), ``urbana`` o ``parcela``. ``rumbo``
        es el del tramo de lindero compartido visto desde la parcela; ``m``, su
        longitud en metros.
        """
        p = self.parcels[ref]
        cx, cy = _centroid(p.rings[0])
        x0, y0, x1, y1 = p.bbox
        out = []
        for muni in [self, *(others or [])]:
            for r in muni._in_box(x0 - 2, y0 - 2, x1 + 2, y1 + 2):
                if r == ref:
                    continue
                q = muni.parcels[r]
                qx0, qy0, qx1, qy1 = q.bbox
                if qx0 > x1 + 2 or qx1 < x0 - 2 or qy0 > y1 + 2 or qy1 < y0 - 2:
                    continue
                # Solo los tramos de cada una que caen cerca de la otra: así se
                # comparan decenas de tramos y no miles.
                qs = _near_segments(q, (x0 - tol, y0 - tol, x1 + tol, y1 + tol))
                ps = _near_segments(p, (qx0 - tol, qy0 - tol, qx1 + tol, qy1 + tol))
                if not qs or not ps:
                    continue
                shared, mids = 0.0, []
                for a, b in ps:
                    if _touches(a, qs, tol) and _touches(b, qs, tol):
                        shared += math.hypot(b[0] - a[0], b[1] - a[1])
                        mids.append(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2))
                if shared < min_len:
                    continue
                mx = sum(m[0] for m in mids) / len(mids)
                my = sum(m[1] for m in mids) / len(mids)
                ang = (math.degrees(math.atan2(mx - cx, my - cy)) + 360) % 360
                if not _RUSTIC.match(r) and _RUSTIC.match(ref):
                    kind = "urbana"
                elif muni is not self or (
                    _RUSTIC.match(r) and _RUSTIC.match(ref) and r[:5] != ref[:5]
                ):
                    kind = "otro_termino"  # las urbanas no llevan el municipio en la referencia
                elif is_public_domain(r):
                    kind = "dominio_publico"
                else:
                    kind = "parcela"
                out.append(
                    {
                        "ref": r,
                        "rumbo": _SECTORS[int(((ang + 22.5) % 360) // 45)],
                        "tipo": kind,
                        "m": round(shared),
                    }  # fmt: skip
                )
        return out


# ── Descarga y caché ──────────────────────────────────────────────────


# Si el servidor no contesta, se le deja en paz un rato: cada petición agota cuatro
# esperas (unos 3 minutos) y con un solo anuncio se le hacen hasta nueve.
_PAUSE_S = 600
_down_until = [0.0]


def _fetch(url: str, cfg: dict, timeout: float) -> requests.Response:
    if time.time() < _down_until[0]:
        raise OSError("el servidor no contestaba hace un momento")
    try:
        r = get_session(cfg).get(url, timeout=timeout)
    except (requests.ConnectionError, requests.Timeout):
        _down_until[0] = time.time() + _PAUSE_S
        raise
    r.raise_for_status()
    return r


def province_code(province: str) -> str | None:
    return PROVINCE_CODES.get(plain(province).split(" ")[0] if province else "")


def atom_municipalities(cfg: dict, prov: str) -> dict[str, dict]:
    """``{código: {nombre, url}}`` de los municipios de una provincia (ATOM)."""
    key = f"catastro:atom:prov:{prov}"
    cached = get_json(cfg, key, ttl_days=30)
    if cached is not None:
        return cached
    url = cfg["apis"].get("catastro_atom_province", ATOM_PROVINCE).format(p=prov)
    try:
        r = _fetch(url, cfg, cfg["apis"].get("request_timeout_s", 45))
    except Exception as e:  # noqa: BLE001
        log.warning("Índice ATOM de la provincia %s no disponible: %s", prov, e)
        return {}
    out = {code: {"nombre": name, "url": link} for link, code, name in _LINK.findall(r.text)}
    if out:
        put_json(cfg, key, out)
    return out


def find_municipality(cfg: dict, province: str, municipality: str) -> str | None:
    """Código catastral (5 cifras) de un municipio, o del municipio de un núcleo."""
    return resolve_municipality(cfg, province, municipality)[0]


def resolve_municipality(cfg: dict, province: str, municipality: str) -> tuple[str | None, str]:
    """``(código, nombre)`` del municipio de un anuncio.

    El nombre que se devuelve es el oficial (o el del anuncio, si solo cambian tildes o
    signos): con él se busca después en el nomenclátor. Deciden los nombres enteros y la
    lista oficial, nunca el parecido de letras. Sin provincia, solo vale el nombre entero.

    Si lo que da el anuncio es un núcleo («Castell de Ferro»), los de su municipio
    (Gualchos). Si puede ser varios municipios, no se elige: ``(None, "UNO / OTRO")``. Si
    no se encuentra, o el nomenclátor no contesta, ``(None, el mismo nombre)``.
    """
    if not municipality:
        return None, municipality
    prov = province_code(province)
    # «Ronda / Arriate», que es también como se devuelven las dudas, son dos municipios.
    # «Ronda / Málaga» no: ahí «Málaga» es la provincia.
    apart = {_whole(p) for p in municipality.split("/") if plain(p) not in PROVINCE_CODES}
    if len(apart - {None}) > 1:
        return _ambiguous(municipality, list(apart - {None}))
    # El nombre entero, como lo escribe el índice, gana siempre.
    found = _named_in_index(cfg, prov, municipality)
    if len(found) == 1:
        code, name = found[0]
        return code, _spelled(municipality, name)
    listed = municipios_oficiales(municipality)
    options = [m for m in listed if not prov or PROVINCE_CODES[PROVINCIA[m]] == prov]
    if len(options) > 1:
        return _ambiguous(municipality, options)
    whole = _whole(municipality) is not None
    if options and (prov or whole):
        found = _named_in_index(cfg, prov, options[0])
        if len(found) == 1:
            return found[0][0], _spelled(municipality, options[0])
        return None, municipality
    if whole:  # de otra provincia: no es un núcleo de esta
        return None, municipality
    # Cuentan los municipios que dice el nomenclátor, estén o no en el índice: el que falta
    # (los de la gerencia de Jerez, un índice caído) sigue siendo una opción.
    towns = settlement_municipalities(cfg, municipality)
    if towns is None:
        log.warning(
            "No se sabe de qué municipio es «%s» y no se busca: el nomenclátor de Andalucía no "
            "contesta o su lista viene cortada",
            municipality,
        )
        return None, municipality
    homes = {}  # municipio oficial → como lo escribe el nomenclátor
    for said in sorted(towns - {""}):
        official = municipio_oficial(said) or said
        if not prov or official not in PROVINCIA or PROVINCE_CODES[PROVINCIA[official]] == prov:
            homes[official] = said
    if len(homes) > 1:
        return _ambiguous(municipality, list(homes.values()))
    for official, said in homes.items():
        found = _named_in_index(cfg, prov, official)
        if len(found) == 1:
            return found[0][0], said
    return None, municipality


def _whole(written: str) -> str | None:
    """El municipio cuyo nombre oficial es ``written`` entero, también sin la ñ o sin tildes."""
    listed = municipios_oficiales(written)
    if len(listed) == 1 and (
        clave_municipio(listed[0]) == clave_municipio(written) or plain(listed[0]) == plain(written)
    ):
        return listed[0]
    return None


def _named_in_index(cfg: dict, prov: str | None, name: str) -> list[tuple[str, str]]:
    """``[(código, nombre)]`` de los municipios del índice que se llaman así, enteros."""
    key = clave_municipio(name)

    def search(codes) -> list[tuple[str, str]]:
        return [
            (code, m["nombre"])
            for p in codes
            for code, m in atom_municipalities(cfg, p).items()
            if clave_municipio(m["nombre"]) == key
        ]

    provs = [prov] if prov else list(PROVINCE_CODES.values())
    # El segundo índice, solo si hace falta: casi nadie busca un municipio de Jerez.
    return search(provs) or search(SECOND_INDEX[p] for p in provs if p in SECOND_INDEX)


def _spelled(written: str, official: str) -> str:
    """El del anuncio si es el oficial salvo tildes o signos; si no, el oficial.

    El nomenclátor se filtra por la palabra más larga del nombre: vale el que separa más
    («Río-Tinto» sirve también para «Riotinto»), no el que junta («VelezMalaga»).
    """
    w, o = plain(written).split(), plain(official).split()
    return written if "".join(w) == "".join(o) and len(w) >= len(o) else official


def _ambiguous(written: str, options: list[str]) -> tuple[None, str]:
    names = " / ".join(sorted(options))
    log.warning("«%s» puede ser %s: no se elige ninguno", written, names)
    return None, names


def _zip_path(cfg: dict, code: str) -> Path:
    d = Path(cfg["apis"].get("cache_dir", ".cache")) / "atom"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"A.ES.SDGC.CP.{code}.zip"


def download_municipality(cfg: dict, code: str) -> Path | None:
    path = _zip_path(cfg, code)
    if path.exists() and path.stat().st_size > 0:
        return path
    munis = atom_municipalities(cfg, code[:2])
    url = (munis.get(code) or {}).get("url")
    if not url:
        log.warning("El ATOM del Catastro no tiene el municipio %s", code)
        return None
    try:
        r = _fetch(url, cfg, max(120, cfg["apis"].get("request_timeout_s", 45)))
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            if z.testzip() or not any(n.endswith("cadastralparcel.gml") for n in z.namelist()):
                raise zipfile.BadZipFile("el zip llega dañado o sin las parcelas")
    except Exception as e:  # noqa: BLE001
        log.warning("Descarga ATOM del municipio %s fallida: %s", code, e)
        return None
    # A un temporal y se renombra: un corte a medias no deja un zip roto con su nombre.
    tmp = path.with_name(f"{path.name}.{os.getpid()}-{threading.get_ident()}.tmp")
    try:
        tmp.write_bytes(r.content)
        os.replace(tmp, path)
    except PermissionError:
        if not path.exists():  # si está, otro lo ha bajado a la vez y lo está leyendo
            raise
    finally:
        tmp.unlink(missing_ok=True)
    return path


@lru_cache(maxsize=4)
def _load(path: str, code: str) -> Municipality:
    data = Path(path).read_bytes()  # si falla el disco, no es que el zip esté roto
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            name = next((n for n in z.namelist() if n.endswith("cadastralparcel.gml")), None)
            if not name:
                raise zipfile.BadZipFile("sin las parcelas")
            text = z.read(name).decode("utf-8", errors="replace")
    except Exception as e:  # noqa: BLE001 — un byte cambiado da también OSError o RuntimeError
        raise zipfile.BadZipFile(str(e) or type(e).__name__) from e
    zone, parcels = parse_gml(text)
    return Municipality(code, zone, parcels)


def municipality_parcels(cfg: dict, code: str) -> Municipality | None:
    """Parcelas del municipio ``code`` (descarga el zip la primera vez).

    Un zip roto en disco se borra y se vuelve a bajar, una sola vez.
    """
    for _ in range(2):
        path = download_municipality(cfg, code)
        if not path:
            return None
        try:
            return _load(str(path), code)
        except zipfile.BadZipFile as e:
            log.warning("El zip del municipio %s está roto (%s): se borra", code, e)
            path.unlink(missing_ok=True)
    return None
