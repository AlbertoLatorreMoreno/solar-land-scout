"""Verificación de la ubicación de los candidatos y recalificación.

Flujo para cada candidato N1/N2 (ver :func:`solar_agent.scoring.select_candidates`):

1. **Ficha de pruebas** (:mod:`solar_agent.evidence`): compara el texto, las fotos y los
   planos con las parcelas del municipio y acepta una solo si destaca con claridad.
2. Si no, **cascada determinista** (:func:`~solar_agent.geo.geolocate.geolocate_listing`):
   referencia catastral del anuncio o «polígono X, parcela Y» del texto. No entra si
   el texto cita varias parcelas y la ficha las ha dejado en duda.
3. Si no basta y se pidió (``--verificar``), el **agente**: Claude Code con la
   suscripción del usuario. Si hay nombres oficiales del municipio (descarga
   CAT), aporta **pistas** (:mod:`solar_agent.agents.clues`) y la ficha se rehace
   con ellas: el agente no elige parcela. Si no los hay, busca la parcela con las
   herramientas del servidor MCP local (:mod:`solar_agent.agents.verifier`).
4. **Validación determinista**, la diga quien la diga: la referencia existe en
   el Catastro, el municipio es coherente y la superficie es compatible
   (±25 %; la ficha de pruebas ya la ha sopesado y no la corta). Si falla, la
   ubicación no cuenta como verificada.
5. **Recalificación** con el motor determinista en la parcela real y con su
   superficie oficial (la suma, si son varias), donde ya puede descartar. El
   veredicto solo es firme si el anuncio da una superficie y cuadra con ella
   (±25 %). Si no da ninguna, tampoco se descarta solo por tamaño: la finca puede
   tener más parcelas. Sin el texto del anuncio (el botón de la web sin
   ``--csv``) nada es firme. Si no se encuentra la parcela, el veredicto sigue
   siendo provisional: nunca se descarta por no haberla encontrado. Si hay varias
   posibles, queda **ambigua**, con las mejores para elegir a mano.

Si la finca está en varios anuncios (:mod:`solar_agent.duplicates`) y el suyo no basta,
se prueba con los otros, y la parcela que se encuentre vale para todos.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import replace
from itertools import zip_longest

from . import evidence
from .agents import AgentError, Listing
from .duplicates import find_twins, twins_note
from .geo import haversine_km
from .geo.catastro_atom import province_code, resolve_municipality
from .geo.catastro_local import has_cat, local_parcel
from .geo.geolocate import (
    cadastral_ref_details,
    cadastral_ref_to_coords,
    catastro_limited,
    catastro_requests,
    geolocate_listing,
    normalize_ref,
    service_failures,
    written_point,
    wrong_control,
)
from .geo.municipios import (
    PROVINCIA,
    municipality_matches,
    municipio_exacto,
    municipio_oficial,
    municipios_del_texto,
    trozos_municipio,
)
from .geo.nomenclator import nearest_home, settlement_municipalities
from .listing_signals import POINT_EXACT
from .models import PARTIAL_SALE, PRECISION_EXACT, Parcel, ViabilityResult, from_source_label
from .pii import redact
from .scoring import evaluate_parcel, select_candidates
from .textparse import polygon_parcel_from_text, refs_from_text, surface_m2_from_text

log = logging.getLogger(__name__)

DEFAULT_AREA_TOLERANCE = 0.25
# Peticiones al Catastro para los que no son candidatos: corta hacia las 900 por hora.
REST_REQUESTS = 500
# Fallos con los que no sirve de nada volver a lanzar el agente, y qué se dice.
AGENT_STOPS = {
    "usage_limit": "tu plan de Claude ha llegado a su límite de uso",
    "auth": "Claude Code no tiene la sesión iniciada",
    "not_installed": "Claude Code no está instalado",
}


def listing_province(parcel, cfg: dict) -> tuple[str, str]:
    """``(provincia, de dónde sale)`` del terreno de un anuncio.

    Manda el municipio, si está escrito como en la lista oficial; luego la provincia que
    da el anuncio, y luego la del núcleo, si todos los que se llaman así están en la misma.
    En esos casos es la del «anuncio». Si no, se supone la configurada, que es «dudosa» si
    hay sitios con ese nombre en varias, o si el nomenclátor no contesta y no se sabe: sirve
    para buscar, no para dar nada por verificado.
    """
    names, said = trozos_municipio(parcel.municipality)
    towns = {PROVINCIA[m] for n in names if (m := municipio_exacto(n))}
    if len(towns) == 1:
        return towns.pop(), "anuncio"
    said = said or parcel.province
    if province_code(said):
        return said, "anuncio"
    answers = [settlement_municipalities(cfg, n) for n in names if n]
    if None in answers:  # «San José» no es San José del Valle porque nadie conteste
        return cfg.get("geolocate", {}).get("province", ""), "dudosa"
    homes = {h for found in answers for h in found}
    towns = {PROVINCIA.get(municipio_oficial(h) or "", "") for h in homes}
    if len(towns) == 1 and towns != {""}:
        return towns.pop(), "anuncio"
    town = municipio_oficial(parcel.municipality)
    if town and not homes:  # «Vélez»: incompleto, y ningún núcleo se llama así
        return PROVINCIA[town], "anuncio"
    supposed = cfg.get("geolocate", {}).get("province", "")
    if len(towns) > 1:  # se busca en el más cercano al punto, sin darlo por seguro
        near = (nearest_home(cfg, n, parcel.lat, parcel.lon) for n in names)
        near = {PROVINCIA.get(municipio_oficial(m) or "", "") for m in near} & towns
        supposed = near.pop() if len(near) == 1 else supposed
    return supposed, "dudosa" if len(towns) > 1 else "supuesta"


def _in_municipality(official: str, listing: str, cfg: dict, said: str = "") -> bool | None:
    """¿Es ``official``, el municipio del Catastro, el que dice el anuncio?

    ``said`` es la provincia del anuncio: un núcleo que se llama igual en otra no vale.

    None si falta alguno o si hacía falta el nomenclátor y no contesta. Solo es que no, sin
    preguntarle, si el anuncio da el nombre exacto de otro municipio.
    """
    same = municipality_matches(official, listing)
    if same is not False or municipio_exacto(listing):
        return same
    names, province = trozos_municipio(listing)
    code = province_code(province or said)
    home = PROVINCIA.get(municipio_oficial(official) or "")
    there = not (code and home) or province_code(home) == code
    if there and any(municipality_matches(official, n) for n in names):
        return True
    homes = [settlement_municipalities(cfg, n) for n in names]
    if there and any(municipality_matches(official, m) for h in homes for m in h or ()):
        return True
    return None if None in homes else False


def validate_location(
    ref: str,
    *,
    municipality: str = "",
    surface_m2: float | None = None,
    cfg: dict,
    area_check: bool = True,
    province: str = "",
) -> dict:
    """Comprueba en el Catastro una parcela propuesta (por reglas o por el agente).

    Devuelve ``ok`` y los datos oficiales (clase, municipio, superficie y
    coordenadas). ``checks`` dice qué se comprobó; ``None`` = no comprobable
    (el anuncio no indica municipio o superficie), que no cuenta como fallo. Si lo que falta
    es la respuesta de un servicio, no hay ``ok`` ni rechazo: ``unavailable``. Si es la del
    nomenclátor, ``town_unknown`` lo dice.
    Con ``area_check=False`` la diferencia de superficie se anota, pero no
    rechaza: ya la han sopesado la ficha de pruebas o la persona que elige.
    ``province`` es la del anuncio, si se sabe: distingue los núcleos que se llaman igual.
    """
    tol = float(cfg.get("verifier", {}).get("area_tolerance", DEFAULT_AREA_TOLERANCE))
    rc = normalize_ref(ref)
    out: dict = {"ok": False, "ref": rc, "checks": {}, "reasons": []}
    if wrong_control(ref):
        out["checks"]["exists"] = None
        out["reasons"].append(f"las letras de control de {ref} no cuadran: está mal copiada")
        return out
    before = service_failures()
    near = province or cfg.get("geolocate", {}).get("province", "")
    # Primero la descarga CAT: son los mismos datos y no gasta el límite de la web.
    det = local_parcel(rc, cfg) if has_cat(rc, cfg) else None
    if not det and len(rc) == 14:
        det = cadastral_ref_details(rc, cfg)
    if not det and service_failures() > before:  # la web no contesta: geometría local
        det = local_parcel(rc, cfg, municipality, near)
        if not det:
            out.update(unavailable=True)
            out["checks"]["exists"] = None
            out["reasons"].append(f"el Catastro no contesta ahora: {rc} queda sin comprobar")
            return out
    out["checks"]["exists"] = bool(det)
    if not det:
        out["reasons"].append(f"la referencia {rc or '(vacía)'} no existe en el Catastro")
        return out
    xy = det if "lat" in det else cadastral_ref_to_coords(rc, cfg)
    if not xy:
        xy = local_parcel(rc, cfg, municipality, det.get("province", "")) or {}
    out.update(
        cls=det["cls"],
        municipality=det["municipality"],
        surface_m2=det["surface_m2"],
        lat=xy.get("lat"),
        lon=xy.get("lon"),
    )
    out["checks"]["coords"] = xy.get("lat") is not None
    if not out["checks"]["coords"]:
        out["reasons"].append("el Catastro no devuelve coordenadas de la parcela")
    muni_ok = _in_municipality(det["municipality"], municipality, cfg, province)
    out["checks"]["municipality"] = muni_ok
    if muni_ok is False:
        out["reasons"].append(
            f"municipio incoherente: el Catastro dice {det['municipality']}, "
            f"el anuncio {municipality}"
        )
    area_ok = None
    if surface_m2 and det.get("surface_m2"):
        diff = abs(det["surface_m2"] - surface_m2) / surface_m2
        area_ok = diff <= tol
        out["checks"]["surface_diff"] = round(diff, 3)
        if not area_ok and area_check:
            out["reasons"].append(
                f"superficie incompatible: {_dots(det['surface_m2'])} m² en el Catastro frente a "
                f"{_dots(surface_m2)} m² del anuncio (±{tol:.0%})"
            )
    out["checks"]["surface"] = area_ok
    if muni_ok is None and municipality_matches(det["municipality"], municipality) is False:
        if not out["reasons"]:  # con otro motivo, sí se rechaza
            out["unavailable"] = True
        out["town_unknown"] = (
            f"no se sabe si «{municipality}» es de {det['municipality']}: el nomenclátor de "
            "Andalucía no contesta o su lista viene cortada"
        )
        out["reasons"].append(out["town_unknown"])
    out["ok"] = not out["reasons"]
    return out


def listing_from_parcel(parcel, cfg: dict) -> Listing:
    """Lo que el agente recibe de un anuncio: texto ANONIMIZADO y pistas."""
    return Listing(
        text=redact(parcel.description or parcel.title or ""),
        municipality=parcel.municipality,
        province=listing_province(parcel, cfg)[0],
        surface_m2=parcel.size_m2,
        lat=parcel.lat,
        lon=parcel.lon,
        images=list(parcel.images or []),
        plans=list(parcel.plans or []),
    )


def _cascade(parcel, cfg: dict) -> dict | None:
    """Cascada determinista: RC del anuncio o polígono/parcela del texto.

    Las fotos no entran: lo que llevan impreso puede ser de otra finca, y aquí nadie lo
    sopesa. De eso se encarga la ficha de pruebas.
    """
    if not (parcel.ref_catastral or parcel.description):
        return None
    # El Catastro busca el polígono por el municipio oficial y su provincia, no por el núcleo.
    province = listing_province(parcel, cfg)[0]
    if not municipio_exacto(parcel.municipality):
        code, town = resolve_municipality(cfg, province, parcel.municipality)
        parcel = replace(parcel, municipality=town) if code else parcel
    loc = geolocate_listing(
        parcel,
        {**cfg, "geolocate": {**cfg.get("geolocate", {}), "province": province}},
        description=parcel.description,
        ref_catastral=parcel.ref_catastral,
    )
    if not (loc.get("ok") and loc.get("ref_catastral")):
        return None
    return {
        "method": "cascada",
        "source": loc["source"],
        "ref_catastral": loc["ref_catastral"],
        "confidence": "alta",
        "evidence": [f"{loc['source']}: RC {loc['ref_catastral']}"],
    }


def _by_evidence(parcel, cfg: dict, hints=None) -> dict | None:
    """Ficha de pruebas del anuncio, o None si no se puede hacer."""
    if not cfg.get("verifier", {}).get("evidence", True) or not evidence.WEIGHTS_FILE.exists():
        return None
    says = parcel.description or parcel.plans or parcel.point_kind
    if not (says and parcel.municipality) or parcel.ref_catastral:
        return None
    point, kind = (parcel.lat, parcel.lon) if parcel.point_kind else None, parcel.point_kind
    written = written_point(parcel.description)
    if written and kind != POINT_EXACT:  # lo escribe quien vende, como el punto exacto
        point, kind = written, POINT_EXACT

    def locate(municipality: str, prov: str) -> dict | None:
        res = evidence.locate(
            parcel.description,
            municipality,
            prov,
            cfg,
            area_m2=parcel.size_m2,
            hints=hints,
            point=point,
            point_kind=kind,
            plans=parcel.plans,
            photos=[u for u in parcel.images or [] if u not in (parcel.plans or [])],
        )
        return res if res["status"] != "sin_municipio" else None

    province, origin = listing_province(parcel, cfg)
    provs = (province,) if origin == "anuncio" else dict.fromkeys((province, ""))
    own = next((res for prov in provs if (res := locate(parcel.municipality, prov))), None)
    others = municipios_del_texto(parcel.description, parcel.municipality)
    if not others:
        return own
    return _in_several_towns(own, {t: locate(t, PROVINCIA[t]) for t in others}, parcel)


def _in_several_towns(own: dict | None, others: dict[str, dict | None], parcel) -> dict | None:
    """Una sola ficha cuando el texto sitúa la finca en otro municipio que el del anuncio.

    No se sabe cuál de los dos se equivoca. Solo se acepta la parcela, o el conjunto, que el
    texto da con su referencia: lleva dentro el municipio, y un polígono y parcela existen en
    los dos. Si no, queda ambigua, con las candidatas de todos alternadas.
    """
    cards = [card for card in (own, *others.values()) if card]
    if not cards:
        return None
    towns = {"towns": list(others), "unseen": [t for t, card in others.items() if not card]}
    refs = set(refs_from_text(parcel.description))
    sure = [c for c in cards if c["status"] == "aceptada"]
    if len(sure) == 1 and refs.issuperset(sure[0].get("group") or [sure[0]["ranking"][0]["ref"]]):
        return {**sure[0], **towns}
    cards.sort(key=lambda card: card["status"] != "aceptada")
    rows = [row for turn in zip_longest(*(c["ranking"] for c in cards)) for row in turn if row]
    return {
        "status": "ambigua" if rows else cards[0]["status"],
        "ranking": rows,
        "p_none": max(card["p_none"] for card in cards),
        **towns,
    }


def _accepted(dossier: dict | None, method: str, source: str, extra=()) -> dict | None:
    """La parcela que acepta una ficha de pruebas, con el formato de la verificación."""
    if not dossier or dossier["status"] != "aceptada":
        return None
    top = dossier["ranking"][0]
    found = {
        "method": method,
        "source": source,
        "ref_catastral": top["ref"],
        "confidence": f"{top['p']:.0%}",
        "evidence": [*evidence.explain(top), *extra],
        "parcel_m2": top["area_m2"],  # la de su geometría, como la que suman los grupos
    }
    group = dossier.get("group")
    if group:
        total = sum(r["area_m2"] for r in dossier["ranking"] if r["ref"] in group)
        shown = _dots(total)
        says = {
            "planos": "los planos señalan",
            "linderos": "las parcelas vecinas que cita el texto rodean",
            "superficies": "las superficies del anuncio coinciden al metro con",
            "cultivos": "se reparte entre los mismos cultivos, y en la misma proporción,",
        }.get(dossier.get("group_from"), "el texto cita")
        several = f"{len(group)} parcelas que suman" if len(group) > 1 else "una parcela que mide"
        found.update(
            confidence="alta",
            parcels=group,
            parcels_m2=total,
            evidence=[
                f"{says} {several} {shown} m², como el anuncio",
                *extra,
            ],
        )
    return found


def _by_rules(parcel, cfg: dict) -> tuple[dict | None, dict | None]:
    """``(ficha, encontrada)`` sin el agente: la ficha de pruebas y, si no, la cascada."""
    dossier = _by_evidence(parcel, cfg)
    found = _accepted(dossier, "pruebas", "ficha de pruebas")
    if not found and not _cites_several(parcel, dossier):
        found = _cascade(parcel, cfg)
        if found and _contradicted(dossier, found["ref_catastral"]):
            found = None
        # Un polígono y una parcela no bastan: la cascada solo los busca en un municipio.
        if found and _town_in_doubt(parcel, dossier) and not _cited(found["ref_catastral"], parcel):
            found = None
    return dossier, found


def _town_in_doubt(parcel, dossier: dict | None) -> bool:
    """¿Sitúan el texto o el punto del anuncio la finca en otro municipio que el suyo?"""
    if (dossier or {}).get("elsewhere"):
        return True
    return bool(municipios_del_texto(parcel.description, parcel.municipality))


def _cited(ref: str, *ads: Parcel) -> bool:
    """¿Da alguno de estos anuncios esa referencia? Lleva dentro el municipio."""
    given = (r for ad in ads for r in (ad.ref_catastral, *refs_from_text(ad.description)))
    return normalize_ref(ref) in map(normalize_ref, given)


def _contradicted(dossier: dict | None, ref: str) -> bool:
    """¿Ha sopesado la ficha esa parcela y es más probable que no sea la finca?

    O la cita el texto por su número, pero ni mide lo que dice ni nada la sitúa ahí.
    """
    rows = (dossier or {}).get("ranking", [])
    return any(row["ref"] == ref and (row["p"] < 0.5 or row.get("unplaced")) for row in rows)


def _cites_several(parcel, dossier: dict | None) -> bool:
    """¿Cita el texto varias parcelas y la ficha, si la hay, no sabe cuál es la finca?

    La cascada cogería la primera que lea, que puede ser la de un vecino: mejor que elija
    una persona.
    """
    if dossier is None and not parcel.ref_catastral:
        return len(refs_from_text(parcel.description)) > 1
    cited = [r for r in (dossier or {}).get("ranking", []) if r.get("direct") == "explicita"]
    return len(cited) > 1


def _from_twins(twins: list[Parcel], cfg: dict) -> dict | None:
    """La parcela que da otro anuncio de la misma finca, si no se contradicen entre ellos."""
    hits = [(t, found) for t in twins if (found := _by_rules(t, cfg)[1])]
    if not hits:
        return None
    refs = [set(f.get("parcels") or [f["ref_catastral"]]) for _, f in hits]
    if not set.intersection(*refs):
        log.warning("Los anuncios %s dan parcelas distintas", ", ".join(t.id for t, _ in hits))
        return None
    ad, found = max(hits, key=lambda h: len(h[1].get("parcels") or []))
    return {
        **found,
        "source": f"{found['source']} del anuncio {ad.id}",
        "evidence": [f"la da otro anuncio de la misma finca: {ad.id}", *found["evidence"]],
    }


def _by_agent_clues(parcel, dossier: dict | None, cfg: dict, runner):
    """Rehace la ficha con las pistas del agente: ``(encontrada, ficha, consumo)``.

    None si no hay con qué trabajar: ni nombres oficiales del municipio ni planos.
    """
    from .agents.clues import municipality_names, propose_hints

    listing = listing_from_parcel(parcel, cfg)
    names = ()
    for prov in dict.fromkeys((listing.province, "")):  # como la ficha: si no es de ahí, las demás
        names = names or municipality_names(cfg, listing.municipality, prov)
    if dossier is None or not (names or listing.plans):
        return None
    out = propose_hints(listing, cfg, names, runner=runner)
    if out["hints"]:
        dossier = _by_evidence(parcel, cfg, out["hints"]) or dossier
    clues = [f"pista del agente: «{h['cita']}» → {h['nombre']}" for h in out["accepted"]]
    spent = {
        "usage": out["usage"],
        "model": out["model"],
        "tool_calls": len(out["tool_calls"]),
        "clues": clues,
    }
    found = _accepted(dossier, "pistas", "pistas del agente y ficha de pruebas", clues)
    return ({**found, **spent} if found else None), dossier, spent


def _is_house(row: dict, said_m2: float) -> bool:
    """¿Es una casa o un solar que no llega a la mitad de lo anunciado, y el texto no la cita?

    El punto del anuncio cae a menudo en una casa del diseminado: dice por dónde está la
    finca, pero no es ella. Solo deja su sitio en la lista a otra; su probabilidad no se
    reparte, así que no hace más segura a ninguna.
    """
    rustic = re.fullmatch(r"\d{5}[A-Z]\d{8}", row["ref"])
    return not rustic and not row.get("direct") and row["area_m2"] < said_m2 / 2


def _shortlist(
    res: dict | None, cfg: dict, municipality: str = "", said_m2: float | None = None, n: int = 3
) -> list[dict]:
    """Las mejores candidatas de una ficha ambigua, para revisarlas a mano.

    ``said_m2``: lo que dice el anuncio que mide la finca.
    """
    if not res or res["status"] != "ambigua":
        return []
    out = []
    rows = [row for row in res["ranking"] if not _is_house(row, said_m2 or 0)] or res["ranking"]
    for row in rows[:n]:
        # La geometría del municipio ya está cargada: la web, solo si no la tiene.
        xy = local_parcel(row["ref"], cfg, municipality) or {}
        xy = xy or cadastral_ref_to_coords(row["ref"], cfg) or {}
        out.append(
            {
                "ref": row["ref"],
                "p": row["p"],
                "surface_m2": row["area_m2"],
                "names": row["names"],
                "lat": xy.get("lat"),
                "lon": xy.get("lon"),
                "evidence": evidence.explain(row),
            }
        )
    return out


def _from_the_air(parcel, dossier: dict, said_m2: float, cfg: dict, runner) -> dict | None:
    """Lo que dice la foto aérea de las finalistas (:mod:`.agents.aerial`), o None.

    Es un añadido: si falla algo, queda lo que había.
    """
    from .agents.aerial import point_out

    rows = [row for row in dossier["ranking"] if not _is_house(row, said_m2)]
    try:
        return point_out(listing_from_parcel(parcel, cfg), rows, cfg, runner=runner)
    except Exception as e:  # noqa: BLE001
        log.warning("Sin mirar la foto aérea de las finalistas de %s: %s", parcel.id, e)
        return None


def _dots(x: float) -> str:
    """5832 → «5.832»: con coma se leería 5,8."""
    return f"{x:,.0f}".replace(",", ".")


def _missing_citation(parcel, dossier: dict | None) -> str:
    """Aviso si la parcela que cita el anuncio no está en el municipio o no parece la finca."""
    rows = (dossier or {}).get("ranking", [])
    named = [r for r in rows if r.get("direct") in ("explicita", "implicita")]
    if named and all(r.get("unplaced") for r in named):  # con otra bien situada, serán varias
        odd = named[0]
        return (
            f" La parcela que cita el anuncio, {odd['ref']}, mide {_dots(odd['area_m2'])} m² y nada "
            f"más la sitúa en {parcel.municipality}: comprueba el dato o el municipio."
        )
    cited = [(a, b) for a, b, sure in polygon_parcel_from_text(parcel.description) if sure]
    refs = {row["ref"][6:14] for row in rows}
    if not cited or any(f"{int(a):03d}{int(b):05d}" in refs for a, b in cited):
        return ""
    said = ", ".join(f"polígono {a}, parcela {b}" for a, b in cited[:3])
    return (
        f" El anuncio cita {said}, que no se ha encontrado en {parcel.municipality}: "
        "comprueba el dato o el municipio."
    )


def _other_towns(parcel, dossier: dict | None) -> str:
    """Aviso si el texto o el punto sitúan la finca en otro municipio que el del anuncio."""
    towns = (dossier or {}).get("towns")
    if why := (dossier or {}).get("elsewhere"):
        return f" Comprueba el municipio: el anuncio pone {parcel.municipality}, pero {why}."
    if not towns:
        return ""
    unseen = dossier["unseen"]
    note = (
        f" El texto la sitúa en {' o '.join(map(_title, towns))}, pero el anuncio la pone en "
        f"{parcel.municipality}: comprueba el municipio."
    )
    if unseen:
        note += f" No se ha podido mirar en {' ni en '.join(map(_title, unseen))}."
    return note


def _title(town: str) -> str:
    """«EL PALMAR DE TROYA» → «El Palmar de Troya»."""
    small = {"De", "Del", "La", "El", "Las", "Los", "Y"}
    words = town.title().split()
    return " ".join([*words[:1], *(w.lower() if w in small else w for w in words[1:])])


def _several_towns(parcel, province: str, cfg: dict) -> str:
    """«A o B», si el municipio del anuncio puede ser varios; si no, «»."""
    if not parcel.municipality or municipio_exacto(parcel.municipality):
        return ""
    code, town = resolve_municipality(cfg, province, parcel.municipality)
    return " o ".join(town.split(" / ")) if not code and " / " in town else ""


def _only_by_size(r: ViabilityResult, cfg: dict) -> bool:
    """¿Dejaría de descartarse si la finca fuera mayor?"""
    big = cfg["thresholds"]["surface"]["ideal_ha"] * 10_000  # la que da la nota máxima
    if (r.parcel.size_m2 or 0) >= big:
        return False
    return evaluate_parcel(replace(r.parcel, size_m2=big), cfg).verdict != "DESCARTAR"


# Cómo se nombra en los avisos cada forma de encontrar la parcela.
_BY = {
    "agente": "por el agente",
    "cascada": "por la cita del anuncio",
    "pistas": "por las pistas del agente",
    "pruebas": "por las pruebas",
    "repetido": "por otro anuncio de la misma finca",
}


def _check_surface(r: ViabilityResult, said: dict[str, float], unread: bool, cfg: dict) -> None:
    """Contrasta la superficie del anuncio con la oficial y quita la firmeza si toca.

    ``said``: quién da cada cifra del anuncio; manda la primera. El veredicto solo es firme
    si hay alguna, cuadran entre sí y la oficial de las parcelas conocidas cuadra con ella.
    Sin ninguna no se descarta solo por tamaño. Si solo la da el texto, que puede hablar de
    una parcela de varias, ese descarte se da sin firmeza.
    """
    tol = float(cfg.get("verifier", {}).get("area_tolerance", DEFAULT_AREA_TOLERANCE))
    official = r.verification["catastro_surface_m2"]

    def m2(x: float) -> str:
        return f"{_dots(x)} m²"

    by_size = (
        "el portal" not in said
        and bool(official)
        and r.verdict == "DESCARTAR"
        and _only_by_size(r, cfg)
    )
    built = " construidos" if r.parcel.catastro_class == "UR" else ""
    note = (
        f"el Catastro da {m2(official)}{built}" if official else "el Catastro no da la superficie"
    )
    if not said:
        where = "ni en el portal ni en el título" if unread else "en el anuncio no"
        note += f" y {where} se ha encontrado ninguna cifra. El veredicto no es firme: "
        if by_size:
            r.criteria[0].hard_fail = False
            lifted = ("Descarte automático por Superficie", "Puntuación de ")
            r.notes = [n for n in r.notes if not n.startswith(lifted)]
            r.verdict = "REVISAR"
            note += (
                "la finca puede tener más parcelas, así que no se descarta solo por tamaño. "
                "Pide todas las referencias."
            )
        else:
            note += "confirma que la parcela es la finca entera."
    else:
        main = next(iter(said.values()))
        if not official:
            why = "la superficie del anuncio queda sin contrastar."
        elif official < main * (1 - tol):
            why = "la finca tendrá más parcelas (o el anuncio exagera). Pide todas las referencias."
        elif official > main * (1 + tol):
            why = "puede que solo se venda una parte. Confirma qué se vende."
        elif max(said.values()) > min(said.values()) * (1 + tol):
            why = "las cifras del anuncio no cuadran entre sí. Confirma qué se vende."
        elif by_size:
            why = (
                "el portal no da la superficie total y esa puede ser la de una sola parcela "
                "de varias. Pide todas las referencias."
            )
        else:
            return
        figures = ", ".join(f"{who} dice {m2(x)}" for who, x in said.items())
        note += f"; {figures}. El veredicto no es firme: {why}"
    r.provisional = True
    r.notes.insert(1, f"⚠ Superficie: {note}")


def verify_result(
    result: ViabilityResult,
    cfg: dict,
    *,
    use_agent: bool = False,
    runner=None,
    chosen_ref: str = "",
    twins: list[Parcel] | None = None,
    known: ViabilityResult | None = None,
) -> ViabilityResult:
    """Busca la parcela real de un candidato, la valida y, si procede, recalifica.

    ``chosen_ref``: la que ha elegido una persona entre las candidatas.
    ``twins``: otros anuncios de la misma finca, por si con el suyo no basta.
    ``known``: uno de ellos, ya verificado; su parcela vale para este sin volver a buscar.
    """
    p = result.parcel
    if p.listed_m2 is not None:  # se compara con lo que dice el anuncio, no con lo oficial
        p = replace(p, size_m2=p.listed_m2 or None)
    province, origin = listing_province(p, cfg)
    twins = twins or []
    src_from = from_source_label(p.source)
    previous = {
        "verdict": result.verdict,
        "score": result.overall_score,
        "lat": p.lat,
        "lon": p.lon,
    }
    said = p.size_m2 or surface_m2_from_text(p.description)
    dossier = None
    failures = service_failures()
    if chosen_ref:
        found = {
            "method": "a mano",
            "source": "elección a mano",
            "ref_catastral": chosen_ref,
            "confidence": "",
            "evidence": ["elegida a mano entre las candidatas"],
        }
    elif known:
        found = {
            "method": "repetido",
            "source": f"anuncio {known.parcel.id}",
            "confidence": known.verification.get("confidence", ""),
            "evidence": [f"la misma finca que el anuncio {known.parcel.id}, ya verificado"],
            "parcel_m2": known.verification.get("catastro_surface_m2"),
            **{
                k: known.verification[k]
                for k in ("ref_catastral", "parcels", "parcels_m2")
                if k in known.verification
            },
        }
    else:
        dossier, found = _by_rules(p, cfg)
        found = found or _from_twins(twins, cfg)
    spent, card_of = {}, p  # de qué anuncio es la ficha
    if found is None and use_agent:
        from .agents.verifier import locate_with_agent

        try:
            ad = next((q for q in (p, *twins) if q.plans), p)  # el que tenga planos que leer
            by_clues = _by_agent_clues(
                ad, dossier if ad is p else _by_evidence(ad, cfg), cfg, runner
            )
            if by_clues:
                found, dossier, spent = by_clues
                card_of = ad
            elif catastro_limited():
                raise AgentError(
                    "catastro",
                    "el Catastro ha cortado por su límite de peticiones por hora y el agente "
                    "no puede buscar sin él; vuelve a intentarlo más tarde",
                )
            else:
                found = locate_with_agent(listing_from_parcel(p, cfg), cfg, runner=runner)
                found.pop("_usage", None)
                found["tool_calls"] = len(found.get("tool_calls") or [])
        except AgentError as e:
            log.warning("Agente no disponible para %s: %s", p.id, e)
            result.verification = {"status": "error", "error_kind": e.kind, "error": str(e)}
            options = _shortlist(dossier, cfg, p.municipality, said)
            if options:  # lo que ya sabía la ficha no se pierde porque falle el agente
                result.verification.update(status="ambigua", method="pruebas", candidates=options)
            result.notes.append(f"📍 No se pudo lanzar el agente verificador ({e.kind}): {e}")
            return result

    if not found or not found.get("ref_catastral"):
        record = {"status": "no_encontrada", "method": "agente" if use_agent else "cascada"}
        if spent:
            record.update({k: spent[k] for k in ("usage", "model", "tool_calls")})
            record.update(method="pistas", evidence=spent["clues"])
        if found:
            keep = ("status", "evidence", "usage", "model", "confidence", "tool_calls")
            record.update({k: found.get(k) for k in keep})
            record["agent_status"] = record.pop("status") or ""
            record["status"] = "no_encontrada"
        result.verification = record
        seen = None
        if use_agent and dossier and dossier["status"] == "ambigua" and card_of.description:
            seen = _from_the_air(card_of, dossier, said or 0, cfg, runner)
        pointed, n = seen["ref"] if seen else "", 3
        if seen:
            record["aerial"] = {k: seen[k] for k in ("ref", "detail", "error_kind") if seen.get(k)}
            total = Counter(record.get("usage") or {})
            total.update(seen["usage"].summary())
            record["usage"] = dict(total)
            record["model"] = ",".join(filter(None, (record.get("model"), seen["usage"].model)))
        if pointed:  # la primera, sin quitarle el sitio a ninguna de las tres
            refs = [row["ref"] for row in dossier["ranking"]]
            n += pointed not in refs[:3]
            rows = sorted(dossier["ranking"], key=lambda row: row["ref"] != pointed)
            dossier = {**dossier, "ranking": rows}
        options = _shortlist(dossier, cfg, p.municipality, said, n)
        if options:
            record.update(status="ambigua", candidates=options)
            if not use_agent:
                record["method"] = "pruebas"
            if pointed:
                what = seen["detail"] or "la señalan las dos miradas"
                options[0]["evidence"].insert(0, f"foto aérea: {what}")
            # Sin porcentajes: en los dudosos la ficha promete el doble de lo que acierta.
            result.notes.append(
                f"📍 Ubicación ambigua: ninguna parcela destaca. Las {len(options)} mejores, por "
                f"orden, son {', '.join(c['ref'] for c in options)}, pero puede no ser ninguna: "
                "en las subastas de prueba, la buena estaba entre ellas una de cada cinco veces. "
                f"Se mantiene la ubicación aproximada {src_from} y el veredicto provisional."
                + (f" La foto aérea señala {pointed}: mírala primero." if pointed else "")
                + (_other_towns(p, dossier) or _missing_citation(p, dossier))
            )
            return result
        if service_failures() > failures and not use_agent:  # no contestar no es no encontrar
            error = "el Catastro no contesta ahora y no se ha podido buscar la parcela"
            record.update(status="error", error_kind="catastro", error=error)
            result.notes.append(
                f"📍 {error[0].upper()}{error[1:]}. Vuelve a verificarla más tarde."
            )
            return result
        towns = _several_towns(p, province, cfg)
        if use_agent:
            why = "ni la cascada determinista ni el agente la encontraron"
        elif towns:
            why = f"«{p.municipality}» puede ser {towns}. Escribe el municipio entero"
        else:
            why = "el anuncio no trae referencia ni polígono/parcela utilizables"
            if result.candidate:
                why += " (con --verificar la buscaría el agente)"
        result.notes.append(
            f"📍 Parcela real no localizada: {why}. Se mantiene la ubicación aproximada "
            f"{src_from} y el veredicto provisional (no se descarta por esto)."
        )
        return result

    def validate(municipality: str) -> dict:
        return validate_location(
            found["ref_catastral"],
            municipality=municipality,
            surface_m2=p.size_m2,
            cfg=cfg,
            area_check=found["method"] not in ("pruebas", "pistas", "a mano", "repetido"),
            province=province if origin == "anuncio" else "",
        )

    val = validate(p.municipality)
    cited = _cited(val["ref"], p, *twins)
    moved_town = ""
    if val["checks"].get("municipality") is False and (chosen_ref or cited):
        # El portal puede errar el municipio: vale el del texto, si además es el de la parcela.
        for town in municipios_del_texto(p.description, p.municipality):
            again = validate(town)
            if again["ok"]:
                val, moved_town = again, _title(town)
                break
    doubt = ""
    if val["ok"] and not (chosen_ref or cited):
        if origin == "dudosa":
            doubt = (
                f"puede haber sitios llamados «{p.municipality}» en varias provincias y el anuncio "
                "no dice en cuál está (añade la columna «provincia»)"
            )
        elif _town_in_doubt(p, dossier):
            doubt = f"el texto o el punto del anuncio la sitúan fuera de {p.municipality}"
    if doubt:
        val["ok"] = False
        val["reasons"].append(doubt)
        if dossier:  # sus candidatas quedan para elegir a mano
            dossier = {**dossier, "status": "ambigua"}
    record = {
        **found,
        "ref_catastral": val["ref"],
        "checks": val["checks"],
        "reasons": val["reasons"],
        "previous": previous,
    }
    if not val["ok"]:
        record["status"] = "rechazada"
        result.verification = record
        proposed = "elegida a mano" if chosen_ref else f"propuesta {_BY[found['method']]}"
        note = (
            f"📍 La parcela {proposed} (RC {val['ref']}) no pasa la "
            f"validación: {'; '.join(val['reasons'])}. Se mantiene el veredicto provisional."
        )
        if val.get("unavailable"):  # no contestar no es rechazar
            record.update(status="error", error_kind="catastro", error=val["reasons"][0])
            note = f"📍 {val['reasons'][0]}. Vuelve a verificarla más tarde."
        options = _shortlist(dossier, cfg, p.municipality, said)
        if options:  # la propuesta no pasa, pero la ficha dejó candidatas para revisar
            record.update(status="ambigua", candidates=options)
            note += f" Quedan por revisar a mano: {', '.join(c['ref'] for c in options)}."
        result.notes.append(note)
        return result

    moved = haversine_km(p.lat, p.lon, val["lat"], val["lon"])
    urban = val.get("cls") == "UR"  # ahí la cifra del Catastro es lo construido, no el terreno
    own = None if urban else found.get("parcel_m2")
    official = found.get("parcels_m2") or own or val.get("surface_m2")
    unread = bool(result.verification.get("text_unread"))  # lo dice el botón de la web
    text_m2 = surface_m2_from_text(p.description)
    if not p.description:  # la que se leyó al verificarlo con el texto delante
        text_m2 = result.verification.get("listing_text_m2")
    p2 = replace(
        p,
        size_m2=official if official and not urban else p.size_m2,
        lat=val["lat"],
        lon=val["lon"],
        coord_precision=PRECISION_EXACT,
        point_kind="",  # lat/lon ya no son el punto del anuncio, sino la parcela
        ref_catastral=val["ref"],
        catastro_class=val.get("cls", ""),
        # La parcela se acaba de comprobar, y su superficie, abajo; lo que se vende, no.
        doubt=p.doubt.split(". Además, ")[0] if p.doubt.startswith(PARTIAL_SALE) else "",
        listed_m2=p.size_m2 or 0.0,
    )
    r2 = evaluate_parcel(p2, cfg)
    r2.candidate = list(result.candidate)
    r2.verification = {
        **record,
        "status": "verificada",
        "moved_km": round(moved, 2),
        "catastro_surface_m2": official,
        "listing_surface_m2": p.size_m2,
        "listing_text_m2": text_m2,
        "surface_checked": True,
    }
    manual = found["method"] == "a mano"
    how = "a mano (elegida" if manual else f"{_BY[found['method']]} ({found['source']}"
    r2.notes.insert(
        0,
        f"📍 Ubicación verificada {how}, RC {val['ref']}): "
        f"parcela real a {moved:.1f} km de la posición aproximada {src_from}. Recalificada en "
        f"la parcela real (con la ubicación aproximada era {result.verdict} "
        f"{result.overall_score}/100, provisional).",
    )
    if moved_town:
        r2.notes.insert(
            1,
            f"⚠ Municipio: el anuncio la pone en {p.municipality}, pero su texto y la parcela "
            f"son de {moved_town}.",
        )
    figures = {
        "el portal": p.size_m2,
        "el texto": text_m2,
        "el título": surface_m2_from_text(p.title),
    }
    _check_surface(r2, {who: m2 for who, m2 in figures.items() if m2}, unread, cfg)
    if unread:  # en él puede haber otra superficie
        r2.provisional = True
        r2.notes.insert(
            1,
            "⚠ Sin el texto del anuncio no se sabe si da otra superficie, así que el veredicto "
            "no es firme. Arranca el servidor con --csv y la columna «descripcion».",
        )
    return r2


def verify_candidates(
    results: list[ViabilityResult], cfg: dict, *, use_agent: bool = False, runner=None
) -> list[ViabilityResult]:
    """Marca los candidatos N1/N2, los verifica y devuelve la lista actualizada.

    El agente es solo para los candidatos, y deja de lanzarse en cuanto no puede trabajar
    (límite del plan, sin sesión o sin instalar). Los demás se buscan después sin él, que es
    gratis, hasta gastar ``verifier.rest_requests`` peticiones al Catastro. Los repetidos de
    una finca verificada también se sitúan, sin volver a buscarla.
    """
    if not cfg.get("geolocate", {}).get("enabled", True):
        return results
    twins = find_twins([r.parcel for r in results])
    chosen = {id(r) for r in select_candidates(results, cfg, twins)}
    log.info(
        "Candidatos a verificación: %d (N1/N2)%s",
        len(chosen),
        " — con agente" if use_agent else " — solo cascada determinista",
    )

    def verify(r: ViabilityResult, **how) -> ViabilityResult:
        try:
            return verify_result(r, cfg, twins=twins.get(id(r.parcel)), **how)
        except Exception as e:  # noqa: BLE001  (una verificación no tumba el ranking)
            log.error("Verificación de %s falló: %s", r.parcel.id, e)
            r.notes.append(f"📍 La verificación falló ({type(e).__name__}); sigue provisional.")
            return r

    out = list(results)
    found: dict[int, ViabilityResult] = {}  # anuncio → su resultado, si se ha verificado
    stopped, without_agent = "", 0
    for i, r in enumerate(results):
        if id(r) not in chosen:
            continue
        log.info("Verificando ubicación de %s [%s]…", r.parcel.id, "+".join(r.candidate))
        out[i] = new = verify(r, use_agent=use_agent and not stopped, runner=runner)
        if new.verification.get("status") == "verificada":
            found[id(r.parcel)] = new
        elif stopped:
            without_agent += 1
            new.notes.append(f"📍 Sin pasar por el agente: {stopped}.")
        stopped = stopped or AGENT_STOPS.get(new.verification.get("error_kind", ""), "")
        if new.verification.get("aerial", {}).get("error_kind") in AGENT_STOPS:
            # Puede ser el límite de un solo modelo: las pistas siguen, la foto aérea no.
            cfg = {**cfg, "verifier": {**cfg.get("verifier", {}), "aerial": False}}
    if without_agent:
        log.warning("%d candidatos sin pasar por el agente: %s", without_agent, stopped)

    rest = [
        i
        for i, r in enumerate(results)
        if id(r) not in chosen and r.parcel.coord_precision != PRECISION_EXACT
    ]
    rest.sort(key=lambda i: not _cites(results[i].parcel))  # antes, los que dicen su parcela
    limit = int(cfg.get("verifier", {}).get("rest_requests", REST_REQUESTS))
    start, unseen = catastro_requests(), 0
    for i in rest:
        r = results[i]
        known = next((found[id(t)] for t in twins.get(id(r.parcel), []) if id(t) in found), None)
        if known:
            out[i] = verify(r, known=known)
        elif r.verdict == "DESCARTAR":
            continue
        elif catastro_limited() or catastro_requests() - start >= limit:
            unseen += 1
        else:
            out[i] = verify(r)
            if out[i].verification.get("status") == "verificada":
                found[id(r.parcel)] = out[i]
    if unseen:
        log.warning(
            "%d anuncios sin buscar su parcela, para no agotar el límite por hora del Catastro. "
            "Repite la orden dentro de una hora: lo ya consultado está guardado.",
            unseen,
        )
    for i, r in enumerate(results):
        if same := twins.get(id(r.parcel)):
            out[i].notes.append(twins_note(r.parcel, same))
    return out


def _cites(parcel) -> bool:
    """¿Dice el anuncio su referencia o su polígono y parcela?"""
    if parcel.ref_catastral or refs_from_text(parcel.description):
        return True
    return any(sure for _, _, sure in polygon_parcel_from_text(parcel.description))
