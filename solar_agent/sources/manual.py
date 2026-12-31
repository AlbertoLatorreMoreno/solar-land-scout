"""Fuente manual: carga parcelas desde un CSV.

Columnas (cabecera): id,title,lat,lon,size_m2,price_eur,municipality,url
Sólo `lat` y `lon` son obligatorias. Opcionales:

* ``precision``: ``exacta`` si lat/lon son las de la parcela real (no se
  intenta afinar la ubicación) o ``aproximada`` (centro del municipio/paraje).
* ``descripcion``, ``ref_catastral``, ``fotos`` (URLs separadas por ``;``):
  datos del anuncio para localizar la parcela real vía Catastro.
* ``planos``: como ``fotos``, las que el portal marca como plano. Se miran antes y
  se compara su forma con la de las parcelas.
* ``punto``: ``exacto`` si lat/lon son el punto que el anuncio da por exacto, u
  ``oculto`` si el portal avisa de que es aproximado. Es una pista, no la verdad.
* ``source``: origen del dato (por defecto ``manual``).

Robusto frente a Excel: detecta automáticamente el separador (`,` `;` o
tabulador) y admite números con coma decimal (formato español) cuando el
separador es `;`.
"""

from __future__ import annotations

import csv
import logging
import re

from ..models import Parcel, normalize_point, normalize_precision

log = logging.getLogger(__name__)


def _detect_delimiter(sample: str) -> str:
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t").delimiter
    except csv.Error:
        # Heurística simple si el sniffer falla.
        if sample.count(";") > sample.count(","):
            return ";"
        return ","


def _to_float(value: str | None, decimal_comma: bool):
    """Convierte un número de CSV, tolerando el formato español de Excel.

    Con separador ``;`` (Excel en español) se admiten ``1.234,56`` y
    ``-4,4214``; un valor solo con puntos se interpreta como miles si todos los
    grupos tras el punto tienen 3 cifras (``95.000``) y, si no, como decimal
    (``36.72``), para no convertir una latitud en 3672.
    """
    v = (value or "").strip()
    if not v:
        return None
    if decimal_comma:
        if "," in v:
            v = v.replace(".", "").replace(",", ".")  # 1.234,56 -> 1234.56
        elif re.fullmatch(r"-?\d{1,3}(\.\d{3})+", v):
            v = v.replace(".", "")  # 95.000 -> 95000
    return float(v)


def _valid_coords(lat: float, lon: float) -> bool:
    return -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0


def load_csv(path: str) -> list[Parcel]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        sample = f.read(4096)
        f.seek(0)
        delim = _detect_delimiter(sample)
        decimal_comma = delim == ";"
        reader = csv.DictReader(f, delimiter=delim)
        parcels: list[Parcel] = []
        for i, row in enumerate(reader):
            # Normaliza claves (quita espacios/may.) para tolerar cabeceras sucias.
            row = {(k or "").strip().lower(): v for k, v in row.items()}
            try:
                lat = _to_float(row.get("lat"), decimal_comma)
                lon = _to_float(row.get("lon"), decimal_comma)
                if lat is None or lon is None or not _valid_coords(lat, lon):
                    log.warning("Fila %d sin lat/lon válidas; se omite", i + 1)
                    continue
                # Columnas opcionales para geolocalizar la parcela real:
                desc = (row.get("descripcion") or row.get("description") or "").strip()
                refc = (row.get("ref_catastral") or row.get("referencia") or "").strip()
                fotos = (row.get("fotos") or row.get("images") or "").strip()
                imgs = [u.strip() for u in re.split(r"[;|]", fotos) if u.strip()]
                planos = [u.strip() for u in re.split(r"[;|]", row.get("planos") or "")]
                parcels.append(
                    Parcel(
                        id=(row.get("id") or f"manual-{i + 1}").strip(),
                        title=(row.get("title") or "Terreno manual").strip(),
                        lat=lat,
                        lon=lon,
                        size_m2=_to_float(row.get("size_m2"), decimal_comma),
                        price_eur=_to_float(row.get("price_eur"), decimal_comma),
                        municipality=(row.get("municipality") or "").strip(),
                        province=(row.get("provincia") or row.get("province") or "").strip(),
                        url=(row.get("url") or "").strip(),
                        source=(row.get("source") or "manual").strip() or "manual",
                        description=desc,
                        ref_catastral=refc,
                        images=imgs,
                        plans=[u for u in planos if u],
                        point_kind=normalize_point(row.get("punto")),
                        coord_precision=normalize_precision(
                            row.get("precision") or row.get("precision_coord")
                        ),
                    )
                )
            except (TypeError, ValueError) as e:
                log.warning("Fila %d con datos inválidos (%s); se omite", i + 1, e)
        if not parcels:
            raise ValueError(
                f"No se cargó ninguna parcela de {path}. Revisa que tenga "
                "cabecera con columnas lat,lon y al menos una fila válida."
            )
        log.debug("Cargadas %d parcelas (separador '%s')", len(parcels), delim)
        return parcels
