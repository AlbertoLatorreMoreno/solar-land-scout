"""Extracción determinista de los datos de la parcela a partir del texto.

La extracción NO es agéntica: el texto registral se lee con reglas
(:mod:`solar_agent.textparse`) y lo que se localiza se confirma en el Catastro.
Dos sistemas, que el benchmark usa como línea base del agente verificador:

* :class:`RulesV1` — el comportamiento de la versión 2.1.0, sin tocar: las
  expresiones regulares de ``sources/boe.py`` y ``geo/geolocate.py``. Es la
  línea base contra la que se mide todo lo demás.
* :class:`RulesV2` — reglas mejoradas a partir de los fallos que encontró el
  benchmark (superficies en letras y en «ha, a, ca», referencias catastrales
  con separadores, provincia correcta en polígono/parcela) y, sobre todo,
  **datos oficiales**: si se localiza la parcela, la clase y la superficie salen
  del Catastro, no del texto.
"""

from __future__ import annotations

import re

from ..geo.geolocate import parse_cadastral_refs, parse_poligono_parcela
from ..sources.boe import looks_like_land, surface_from_text
from ..textparse import (  # noqa: F401  (reexportados para los tests)
    class_from_text,
    polygon_parcel_from_text,
    refs_from_text,
    surface_m2_from_text,
    words_to_number,
)
from . import Listing, ParcelFacts, Trace
from .tools import Toolbox, plain_upper

# ── Resolución en el Catastro (compartida por RulesV2 y el agente) ──


def resolve(
    facts: ParcelFacts,
    listing: Listing,
    box: Toolbox,
    refs: list[str],
    polpar: list[tuple[str, str]],
    municipality: str = "",
) -> ParcelFacts:
    """Localiza la parcela y, si aparece, toma clase y superficie del Catastro."""
    muni = municipality or listing.municipality
    for rc in refs:
        res = box.parcel(rc)
        if res.get("found"):
            return enrich(facts, res)
    for pol, par in polpar:
        hit = box.polygon_parcel(listing.province, muni, pol, par)
        if hit.get("found"):
            res = box.parcel(hit["ref_catastral"])
            if res.get("found"):
                return enrich(facts, res)
    return facts


def enrich(facts: ParcelFacts, res: dict) -> ParcelFacts:
    """Datos oficiales de la parcela localizada (mandan sobre el texto)."""
    facts.ref_catastral = res["ref_catastral"]
    facts.lat, facts.lon = res.get("lat"), res.get("lon")
    facts.provenance["ref_catastral"] = "catastro"
    if res.get("clase") in ("rústica", "urbana"):
        facts.is_rustic = res["clase"] == "rústica"
        facts.provenance["is_rustic"] = "catastro"
    if res.get("clase") == "rústica" and res.get("superficie_m2"):
        facts.surface_m2 = float(res["superficie_m2"])
        facts.provenance["surface_m2"] = "catastro"
    return facts


# ── Sistemas ─────────────────────────────────────────────────────────


class RulesV1:
    """La versión 2.1.0 tal cual: regex de ``boe.py`` + cascada de ``geolocate.py``."""

    name = "rules"
    uses_agent = False

    def run(self, listing: Listing, cfg: dict) -> tuple[ParcelFacts, Trace]:
        trace, box = Trace(), Toolbox(cfg)
        facts = ParcelFacts(
            is_rustic=looks_like_land(listing.text),
            surface_m2=surface_from_text(listing.text),
            provenance={"is_rustic": "texto", "surface_m2": "texto"},
        )
        # La cascada original busca RC y polígono/parcela en el texto. Usa la
        # provincia de config.yaml, como hace la versión 2.1.0.
        province = cfg.get("geolocate", {}).get("province", "MALAGA")
        refs = parse_cadastral_refs(listing.text)
        polpar = parse_poligono_parcela(listing.text)
        for rc in refs:
            res = box.parcel(rc)
            if res.get("found"):
                facts.ref_catastral, facts.lat, facts.lon = rc, res.get("lat"), res.get("lon")
                break
        else:
            for pol, par in polpar:
                hit = box.polygon_parcel(province, listing.municipality, pol, par)
                if hit.get("found"):
                    res = box.parcel(hit["ref_catastral"])
                    facts.ref_catastral = hit["ref_catastral"]
                    facts.lat, facts.lon = res.get("lat"), res.get("lon")
                    break
        trace.tool_calls = box.calls
        return facts, trace


class RulesV2:
    """Reglas mejoradas + datos oficiales del Catastro."""

    name = "rules+catastro"
    uses_agent = False

    def run(self, listing: Listing, cfg: dict) -> tuple[ParcelFacts, Trace]:
        trace, box = Trace(), Toolbox(cfg)
        facts = ParcelFacts(
            is_rustic=class_from_text(listing.text),
            surface_m2=surface_m2_from_text(listing.text),
            provenance={"is_rustic": "texto", "surface_m2": "texto"},
        )
        polpar = [(a, b) for a, b, explicit in polygon_parcel_from_text(listing.text) if explicit]
        facts = resolve(facts, listing, box, refs_from_text(listing.text), polpar)
        trace.tool_calls = box.calls
        return facts, trace


def normalize_muni(name: str) -> str:
    return re.sub(r"[^A-Z]", "", plain_upper(name))
