"""Casos del benchmark: lotes reales de subastas del BOE con verdad del Catastro.

Por qué esta fuente:

* **Textos reales y variados.** Las descripciones registrales de las subastas
  (2015-2026) traen superficies en letra, en «ha, a, ca», referencias con
  espacios, polígono/parcela en cualquier orden… lo mismo que un anuncio.
* **Verdad oficial, no de un LLM.** La ficha de cada lote trae a veces la
  referencia catastral como campo aparte. Ese campo es la clave de respuesta:
  se **oculta** a los sistemas, que solo ven la descripción, y de él salen,
  vía Catastro, la clase (rústica/urbana), la superficie y las coordenadas.
  Sin referencia, la clase sale de la categoría oficial del lote en el BOE.
* **Privacidad.** Las descripciones traen nombre y NIF de titulares y
  colindantes: se anonimizan (``pii.redact``) antes de guardar nada, el HTML
  bruto no se guarda y el conjunto de datos vive en una carpeta ignorada por git.

Uso: ``solar-bench build --per-province 15 --other 6``.
"""

from __future__ import annotations

import html as htmllib
import json
import logging
import random
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..agents import Listing
from ..geo import get_session
from ..geo.geolocate import cadastral_ref_details, cadastral_ref_to_coords, normalize_ref
from ..pii import contains_pii, redact
from ..sources.boe import PROVINCES, parse_search

log = logging.getLogger(__name__)

BOE = "https://subastas.boe.es/"
# Subtipos de inmueble del buscador del BOE.
RUSTIC = "507"
OTHER_SUBTYPES = {"501": "Vivienda", "506": "Solar", "505": "Nave industrial", "502": "Local"}


@dataclass
class Case:
    id: str
    url: str
    input: dict  # Listing: text, municipality, province
    gold: dict  # is_rustic, surface_m2, ref_catastral, lat, lon
    provenance: dict = field(default_factory=dict)
    tags: dict = field(default_factory=dict)

    @property
    def listing(self) -> Listing:
        return Listing(**self.input)

    def to_dict(self) -> dict:
        return asdict(self)


def load_cases(path: str | Path) -> list[Case]:
    with open(path, encoding="utf-8") as f:
        return [Case(**json.loads(line)) for line in f if line.strip()]


def save_cases(path: str | Path, cases: list[Case]) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for c in cases:
            f.write(json.dumps(c.to_dict(), ensure_ascii=False) + "\n")


# ── Parseo de la ficha de un lote (funciones puras) ──────────────────


def _cell(s: str) -> str:
    s = re.sub(r"<br\s*/?>", " ", s, flags=re.I)
    return " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", s)).split())


def parse_lot(page: str) -> dict | None:
    """Primer lote de la pestaña «Bienes»: categoría y campos de la tabla."""
    m = re.search(r"<h4>\s*(Bien\s+\d+\s*-\s*[^<]+)</h4>(.*?)</table>", page, re.S)
    if not m:
        return None
    head = _cell(m.group(1))
    cat = re.search(r"\(([^)]+)\)\s*$", head)
    fields = {
        _cell(k): _cell(v)
        for k, v in re.findall(r"<th>(.*?)</th>\s*<td>(.*?)</td>", m.group(2), re.S)
    }
    return {"category": cat.group(1) if cat else head, "fields": fields}


def _field(fields: dict, *names: str) -> str:
    for want in names:
        for k, v in fields.items():
            if k.lower().startswith(want.lower()):
                return v
    return ""


def _squash(s: str) -> str:
    return re.sub(r"[\s.\-/]+", "", s or "").upper()


def polpar_in_text(text: str, pol: str, par: str) -> bool:
    """¿Aparecen el polígono y la parcela del Catastro en el texto? (etiqueta, no sistema)."""
    if not (pol and par):
        return False
    t = text.lower()
    p1 = re.search(rf"pol[ií]?g?\w*\.?\s*(?:n[ºo°.]*\s*)?0*{int(pol)}\b", t)
    p2 = re.search(rf"parc\w*\.?\s*(?:n[ºo°.]*\s*)?0*{int(par)}\b", t)
    return bool(p1 and p2)


def make_case(auction_id: str, lot: dict, province_name: str, cfg: dict) -> Case | None:
    fields = lot["fields"]
    raw = _field(fields, "Descripci")
    if len(raw) < 30:
        return None
    text = redact(raw)
    if contains_pii(text):  # algo se coló: mejor perder el caso
        log.warning("Caso %s descartado: quedan datos personales tras anonimizar", auction_id)
        return None
    category = lot["category"]
    municipality = _field(fields, "Localidad")
    province = _field(fields, "Provincia") or province_name
    struct_rc = normalize_ref(_field(fields, "Referencia catastral"))

    gold: dict = {"is_rustic": None, "surface_m2": None, "ref_catastral": None}
    prov: dict = {}
    tags: dict = {"category": category, "province": province}
    det = cadastral_ref_details(struct_rc, cfg) if len(struct_rc) == 14 else None
    if det:
        xy = cadastral_ref_to_coords(struct_rc, cfg) or {}
        gold.update(ref_catastral=struct_rc, lat=xy.get("lat"), lon=xy.get("lon"))
        prov["ref_catastral"] = "boe:campo Referencia catastral (validado en Catastro)"
        gold["is_rustic"] = det["cls"] == "RU"
        prov["is_rustic"] = "catastro:clase"
        if det["cls"] == "RU" and det["surface_m2"]:
            gold["surface_m2"] = det["surface_m2"]
            prov["surface_m2"] = "catastro:suma de subparcelas"
        tags["rc_in_text"] = struct_rc in _squash(text)
        tags["polpar_in_text"] = polpar_in_text(text, det["poligono"], det["parcela"])
        boe_rustic = "stica" in category.lower()
        tags["class_disagreement"] = boe_rustic != (det["cls"] == "RU")
    else:
        gold["is_rustic"] = "stica" in category.lower()
        prov["is_rustic"] = "boe:categoría del lote"
        tags["rc_in_text"] = False
        tags["polpar_in_text"] = False
    if tags.get("rc_in_text"):
        tags["difficulty"] = "ref_en_texto"
    elif tags.get("polpar_in_text"):
        tags["difficulty"] = "poligono_parcela"
    elif gold["ref_catastral"]:
        tags["difficulty"] = "sin_pistas_directas"
    else:
        tags["difficulty"] = "sin_referencia"
    return Case(
        id=auction_id,
        url=f"{BOE}detalleSubasta.php?idSub={auction_id}",
        input={"text": text, "municipality": municipality, "province": province},
        gold=gold,
        provenance=prov,
        tags=tags,
    )


# ── Descarga ─────────────────────────────────────────────────────────


def _search(session, code: str, subtype: str, pause: float) -> list[str]:
    params = {
        "campo[2]": "SUBASTA.ESTADO.CODIGO",
        "dato[2]": "",  # cualquier estado: también las concluidas
        "campo[3]": "BIEN.TIPO",
        "dato[3]": "I",
        "campo[4]": "BIEN.SUBTIPO",
        "dato[4]": subtype,
        "campo[8]": "BIEN.COD_PROVINCIA",
        "dato[8]": code,
        "sort_field[0]": "SUBASTA.FECHA_FIN",
        "sort_order[0]": "desc",
        "page_hits": "500",
        "accion": "Buscar",
    }
    time.sleep(pause)
    r = session.get(BOE + "subastas_ava.php", params=params, timeout=60)
    r.raise_for_status()
    return [sid for sid, _ in parse_search(r.text)]


def build_boe_dataset(
    cfg: dict,
    out_path: str | Path,
    *,
    per_province: int = 15,
    other: int = 6,
    provinces: list[str] | None = None,
    seed: int = 7,
    pause: float = 1.0,
    require_ref: bool = False,
    append: bool = False,
    split: str | None = None,
) -> list[Case]:
    """Muestra estratificada por provincia: ``per_province`` fincas rústicas y
    ``other`` inmuebles urbanos (vivienda, solar, nave, local) por provincia.

    ``require_ref`` guarda solo los lotes con referencia catastral validada
    (los únicos con verdad para superficie y localización); ``append`` añade
    los casos nuevos a ``out_path`` sin repetir subastas ya incluidas ni
    parcelas ya presentes (una misma finca puede subastarse varias veces: así
    ninguna parcela del conjunto de test reaparece en desarrollo). ``split``
    etiqueta los casos nuevos (p. ej. ``dev``).
    """
    rng = random.Random(seed)
    session = get_session(cfg)
    existing = load_cases(out_path) if append and Path(out_path).exists() else []
    seen = {c.id for c in existing}
    known_refs = {c.gold.get("ref_catastral") for c in existing} - {None, ""}
    cases: list[Case] = []
    for key in provinces or list(PROVINCES):
        code, name = PROVINCES[key]
        picks: list[str] = []
        try:
            rustic_ids = [i for i in _search(session, code, RUSTIC, pause) if i not in seen]
            picks += rng.sample(rustic_ids, min(per_province, len(rustic_ids)))
            pool: list[str] = []
            for sub in OTHER_SUBTYPES if other else ():
                pool += _search(session, code, sub, pause)[:60]
            pool = [p for p in dict.fromkeys(pool) if p not in picks and p not in seen]
            picks += rng.sample(pool, min(other, len(pool)))
        except Exception as e:  # noqa: BLE001
            log.warning("BOE %s: búsqueda fallida (%s)", name, e)
            continue
        log.info("BOE %s: %d subastas seleccionadas", name, len(picks))
        for sid in picks:
            try:
                time.sleep(pause)
                r = session.get(
                    f"{BOE}detalleSubasta.php", params={"idSub": sid, "ver": "3"}, timeout=60
                )
                r.raise_for_status()
                lot = parse_lot(r.text)
            except Exception as e:  # noqa: BLE001
                log.debug("BOE %s: %s", sid, e)
                continue
            if lot:
                case = make_case(sid, lot, name, cfg)
                if not case or not (case.gold.get("ref_catastral") or not require_ref):
                    continue
                ref = case.gold.get("ref_catastral")
                if ref and ref in known_refs:
                    log.info("BOE %s: parcela %s ya en el conjunto; se omite", sid, ref)
                    continue
                if split:
                    case.tags["split"] = split
                known_refs.add(ref)
                cases.append(case)
    save_cases(out_path, existing + cases)
    return existing + cases


def describe(cases: list[Case]) -> dict:
    """Resumen del conjunto: tamaño, balance de clases y dificultad."""
    from collections import Counter

    return {
        "cases": len(cases),
        "rustic": sum(1 for c in cases if c.gold.get("is_rustic")),
        "with_ref": sum(1 for c in cases if c.gold.get("ref_catastral")),
        "with_surface": sum(1 for c in cases if c.gold.get("surface_m2")),
        "difficulty": dict(Counter(c.tags.get("difficulty") for c in cases)),
        "provinces": dict(Counter(c.tags.get("province") for c in cases)),
        "class_disagreement": sum(1 for c in cases if c.tags.get("class_disagreement")),
    }
