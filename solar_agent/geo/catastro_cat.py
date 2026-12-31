"""Fichas rústicas del Catastro desde la descarga masiva CAT (sin peticiones).

El servicio web del Catastro corta a los pocos cientos de consultas por hora, y
elegir entre las candidatas de un anuncio pide unas 60. El fichero CAT de una
provincia trae lo mismo —paraje, vías, cultivos y construcciones— de todas sus
parcelas rústicas. Es gratuito, pero hay que descargarlo a mano en la Sede
Electrónica del Catastro (certificado digital o DNIe) y su licencia no permite
republicarlo: se guarda en ``apis.catastro_cat_dir``, fuera de git.

Es opcional: sin el fichero de una provincia, las fichas se piden por la web.

Registros usados (posiciones desde 1, latin-1): la referencia va siempre en
31–44; 11 finca (paraje 266–295), 14 construcción (uso 71–73), 15 inmueble (vía
206–230, paraje 308–337) y 17 cultivo (superficie 56–65, nombre 68–107).
"""

from __future__ import annotations

import gzip
import logging
import re
import zipfile
from functools import lru_cache
from pathlib import Path

from .catastro_atom import SECOND_INDEX, is_public_domain
from .nomenclator import plain

log = logging.getLogger(__name__)


@lru_cache(maxsize=8)
def _province_zip(folder: str, prov: str) -> str | None:
    """La descarga más reciente de la provincia. Los municipios de Jerez van en la de Cádiz."""
    prov = next((p for p, second in SECOND_INDEX.items() if second == prov), prov)
    root = Path(folder)
    found = list(root.glob(f"**/{prov}_R_*_CAT.zip")) if root.is_dir() else []

    def date(path: Path) -> str:  # «11_R_14082026_CAT.zip»: día, mes y año
        d = path.name.split("_")[2]
        return d[4:] + d[2:4] + d[:2]

    return str(max(found, key=date)) if found else None


def parse_cat(text: str) -> dict[str, dict]:
    """``{referencia: ficha}`` con las claves de ``cadastral_ref_details``.

    Y una más, ``crop_areas``: los metros que ocupa cada cultivo.
    """
    out: dict[str, dict] = {}

    def add(ref: str, key: str, value: str) -> None:
        value = value.strip()
        if value and value not in out[ref][key]:
            out[ref][key].append(value)

    for line in text.splitlines():
        kind = line[:2]
        if kind not in ("11", "14", "15", "17"):
            continue
        ref = line[30:44]
        d = out.setdefault(
            ref,
            {
                "ref": ref,
                "paraje": "",
                "names": [],
                "crops": [],
                "crop_areas": {},
                "buildings": [],
                "surface_m2": 0.0,
            },
        )
        if kind == "11":
            d["paraje"] = line[265:295].strip()
            add(ref, "names", line[265:295])
        elif kind == "14":
            add(ref, "buildings", line[70:73])
        elif kind == "15":
            add(ref, "names", line[205:230])
            add(ref, "names", line[307:337])
        else:
            crop = line[67:107].strip().upper()
            add(ref, "crops", crop)
            area = float(line[55:65]) if line[55:65].isdigit() else 0.0
            d["surface_m2"] += area
            d["crop_areas"][crop] = d["crop_areas"].get(crop, 0.0) + area
    return out


@lru_cache(maxsize=4)
def _municipality(zip_path: str, code: str) -> dict[str, dict]:
    with zipfile.ZipFile(zip_path) as z:
        rx = re.compile(rf"(^|/){code}R_\d+\.CAT\.gz$", re.I)
        name = next((n for n in z.namelist() if rx.search(n)), None)
        if not name:
            log.warning("El CAT %s no tiene el municipio %s", Path(zip_path).name, code)
            return {}
        return parse_cat(gzip.decompress(z.read(name)).decode("latin-1"))


def cat_municipality(cfg: dict, code: str) -> dict[str, dict]:
    """Fichas de un municipio (código de 5 cifras), o ``{}`` si no hay CAT."""
    folder = cfg.get("apis", {}).get("catastro_cat_dir")
    path = _province_zip(str(folder), code[:2]) if folder else None
    return _municipality(path, code) if path else {}


@lru_cache(maxsize=4)
def _official_names(zip_path: str, code: str) -> tuple[dict, ...]:
    out: dict[tuple[str, str], dict] = {}
    for ref, d in _municipality(zip_path, code).items():
        kind = "paraje"
        if is_public_domain(ref):
            kind = "agua" if any("HIDROGRAF" in plain(c) for c in d["crops"]) else "camino"
        for name in d["names"]:
            row = out.setdefault((plain(name), kind), {"nombre": name, "tipo": kind, "parcelas": 0})
            row["parcelas"] += 1
    return tuple(out.values())


def official_names(cfg: dict, code: str) -> tuple[dict, ...]:
    """Nombres que el Catastro usa en un municipio: ``{nombre, tipo, parcelas}``.

    ``tipo``: ``paraje`` (o vía de un diseminado), ``camino`` (también carreteras
    y vías férreas) o ``agua`` (arroyos, ríos, canales). Vacío si no hay CAT.
    """
    folder = cfg.get("apis", {}).get("catastro_cat_dir")
    path = _province_zip(str(folder), code[:2]) if folder else None
    return _official_names(path, code) if path else ()


def cat_details(ref: str, cfg: dict) -> dict | None:
    """Ficha de una parcela rústica desde el CAT local, o None si no está."""
    if not re.match(r"^\d{5}[A-Z]\d{8}$", ref):
        return None  # formato urbano: no empieza por el código del municipio
    return cat_municipality(cfg, ref[:5]).get(ref)
