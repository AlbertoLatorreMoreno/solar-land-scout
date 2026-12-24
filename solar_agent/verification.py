"""Verificación de la ubicación de los candidatos y recalificación.

Flujo para cada candidato N1/N2 (ver :func:`solar_agent.scoring.select_candidates`):

1. **Ficha de pruebas** (:mod:`solar_agent.evidence`): compara el texto, las fotos y los
   planos con las parcelas del municipio y acepta una solo si destaca con claridad.
2. Si no, **cascada determinista** (:func:`~solar_agent.geo.geolocate.geolocate_listing`):
   referencia catastral del anuncio o «polígono X, parcela Y» del texto.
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
   superficie oficial (la suma, si son varias), donde ya puede descartar. Si la
   del anuncio no cuadra con ella (±25 %), el veredicto no es firme. Un descarte
   solo por tamaño necesita además la cifra del portal para ser firme, y sin
   ninguna cifra no se da: la finca puede tener más parcelas. Sin el texto del
   anuncio (el botón de la web sin ``--csv``) nada es firme. Si no se encuentra
   la parcela, el veredicto sigue siendo provisional: nunca se descarta por no
   haberla encontrado. Si hay varias posibles, queda **ambigua**, con las mejores
   para elegir a mano.

Si la finca está en varios anuncios (:mod:`solar_agent.duplicates`) y el suyo no basta,
se prueba con los otros, y la parcela que se encuentre vale para todos.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import replace

from . import evidence
from .agents import AgentError, Listing
from .duplicates import MIN_AREA_M2, _areas, find_twins, twins_note
from .geo import haversine_km
from .geo.catastro_local import has_cat, local_parcel
from .geo.geolocate import (
    cadastral_ref_details,
    cadastral_ref_to_coords,
    catastro_limited,
    geolocate_listing,
    normalize_ref,
    service_failures,
)
from .geo.nomenclator import settlement_municipalities
from .models import PRECISION_EXACT, Parcel, ViabilityResult, from_source_label
from .pii import redact
from .scoring import evaluate_parcel, select_candidates
from .textparse import (
    _COMMA_THOUSANDS,
    _DIGITS_RE,
    _QTY_RE,
    _SPACED_DECIMAL,
    _WORDS_RE,
    _deaccent,
    _num,
    _unit_kind,
    surface_m2_from_text,
)

log = logging.getLogger(__name__)

DEFAULT_AREA_TOLERANCE = 0.25


def _plain(name: str) -> str:
    s = unicodedata.normalize("NFKD", name or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).upper()
    return re.sub(r"[^A-Z]", "", s)


def municipality_matches(catastro_muni: str, listing_muni: str) -> bool | None:
    """¿Es el municipio del Catastro el del anuncio? None si falta alguno.

    Tolera tildes, guiones y artículos («VELEZ-MALAGA» = «Vélez-Málaga»,
    «ALORA» = «Álora»; el Catastro a veces abrevia o antepone el artículo).
    """
    a, b = _plain(catastro_muni), _plain(listing_muni)
    if not a or not b:
        return None
    return a == b or a in b or b in a


def validate_location(
    ref: str,
    *,
    municipality: str = "",
    surface_m2: float | None = None,
    cfg: dict,
    area_check: bool = True,
) -> dict:
    """Comprueba en el Catastro una parcela propuesta (por reglas o por el agente).

    Devuelve ``ok`` y los datos oficiales (clase, municipio, superficie y
    coordenadas). ``checks`` dice qué se comprobó; ``None`` = no comprobable
    (el anuncio no indica municipio o superficie), que no cuenta como fallo.
    Con ``area_check=False`` la diferencia de superficie se anota, pero no
    rechaza: ya la han sopesado la ficha de pruebas o la persona que elige.
    """
    tol = float(cfg.get("verifier", {}).get("area_tolerance", DEFAULT_AREA_TOLERANCE))
    rc = normalize_ref(ref)
    out: dict = {"ok": False, "ref": rc, "checks": {}, "reasons": []}
    before = service_failures()
    province = cfg.get("geolocate", {}).get("province", "")
    # Primero la descarga CAT: son los mismos datos y no gasta el límite de la web.
    det = local_parcel(rc, cfg) if has_cat(rc, cfg) else None
    if not det and len(rc) == 14:
        det = cadastral_ref_details(rc, cfg)
    if not det and service_failures() > before:  # la web no contesta: geometría local
        det = local_parcel(rc, cfg, municipality, province)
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
    muni_ok = municipality_matches(det["municipality"], municipality)
    if muni_ok is False:  # puede ser un núcleo de ese municipio
        homes = settlement_municipalities(cfg, municipality)
        muni_ok = any(municipality_matches(det["municipality"], h) for h in homes)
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
                f"superficie incompatible: {det['surface_m2']:,.0f} m² en el Catastro frente a "
                f"{surface_m2:,.0f} m² del anuncio (±{tol:.0%})"
            )
    out["checks"]["surface"] = area_ok
    out["ok"] = not out["reasons"]
    return out


def listing_from_parcel(parcel, cfg: dict) -> Listing:
    """Lo que el agente recibe de un anuncio: texto ANONIMIZADO y pistas."""
    return Listing(
        text=redact(parcel.description or parcel.title or ""),
        municipality=parcel.municipality,
        province=cfg.get("geolocate", {}).get("province", ""),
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
    loc = geolocate_listing(
        parcel,
        cfg,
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
    province = cfg.get("geolocate", {}).get("province", "")
    for prov in dict.fromkeys((province, "")):  # la configurada; si no es de ahí, las demás
        res = evidence.locate(
            parcel.description,
            parcel.municipality,
            prov,
            cfg,
            area_m2=parcel.size_m2,
            hints=hints,
            point=(parcel.lat, parcel.lon) if parcel.point_kind else None,
            point_kind=parcel.point_kind,
            plans=parcel.plans,
            photos=[u for u in parcel.images or [] if u not in (parcel.plans or [])],
        )
        if res["status"] != "sin_municipio":
            return res
    return None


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
        shown = f"{total:,.0f}".replace(",", ".")
        says = "los planos señalan" if dossier.get("group_from") == "planos" else "el texto cita"
        found.update(
            confidence="alta",
            parcels=group,
            parcels_m2=total,
            evidence=[
                f"{says} {len(group)} parcelas que suman {shown} m², como el anuncio",
                *extra,
            ],
        )
    return found


def _by_rules(parcel, cfg: dict) -> tuple[dict | None, dict | None]:
    """``(ficha, encontrada)`` sin el agente: la ficha de pruebas y, si no, la cascada."""
    dossier = _by_evidence(parcel, cfg)
    found = _accepted(dossier, "pruebas", "ficha de pruebas") or _cascade(parcel, cfg)
    return dossier, found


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


def _shortlist(res: dict | None, cfg: dict, municipality: str = "", n: int = 3) -> list[dict]:
    """Las mejores candidatas de una ficha ambigua, para revisarlas a mano."""
    if not res or res["status"] != "ambigua":
        return []
    out = []
    for row in res["ranking"][:n]:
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


# Formas de escribir una superficie que textparse no lee: «2 millones de m2», «200 000 m2»,
# «doscientos mil metros», «20 hect.» o «200.000 m.».
_MILLIONS = re.compile(
    rf"\b({_DIGITS_RE}|{_WORDS_RE}|medio)\s+millon(?:es)?(\s+y\s+medio)?(?:\s+de)?"
    r"(?=\s*(?:m2|m\b|mts|metros))"
)
_SPACE_THOUSANDS = re.compile(
    r"(?<![\d.,])\d{1,3}(?: \d{3})+(?=(?:,\d+)?\s*(?:m2|m\b|mts|metros|ha\b|has\b))"
)
_WORD_METRES = re.compile(rf"\b({_WORDS_RE})(?=\s+metros\b)")
_SHORT_HA = re.compile(r"(?<=\d)\s*(?:hs|hects?)\b\.?")
_SHORT_METRES = re.compile(r"(?<=\d{3}) ?m\b")
# Medidas de cada comarca: no se convierten.
_LOCAL_UNITS = re.compile(
    r"\b(?:fanegas?|aranzadas?|marjal(?:es)?|celemin(?:es)?|obradas?|tahullas?)\b|\d\s*tareas\b"
)


def _plain_figures(text: str) -> str:
    """El texto sin tildes y con las cifras escritas como las lee :mod:`textparse`."""

    def millions(m: re.Match) -> str:
        n = 0.5 if m[1] == "medio" else _num(m[1])
        return m[0] if n is None else f"{(n + (0.5 if m[2] else 0)) * 1_000_000:.0f}"

    def words(m: re.Match) -> str:
        n = _num(m[1])
        return m[0] if n is None else f"{n:.0f}"

    t = _SPACED_DECIMAL.sub(r"\1,\2", _deaccent(" ".join(text.split())))
    t = _COMMA_THOUSANDS.sub(lambda m: m[1].replace(",", ""), t)
    t = _MILLIONS.sub(millions, t)
    t = _SPACE_THOUSANDS.sub(lambda m: m[0].replace(" ", ""), t)
    t = _WORD_METRES.sub(words, t)
    t = _SHORT_HA.sub(" ha", t)
    return _SHORT_METRES.sub(" metros", t)


def _text_surface(p: Parcel, before: dict, official: float | None) -> float | None:
    """La mayor superficie que dan el título y el texto del anuncio.

    Cuentan todas las cifras, vayan separadas como vayan: de «0,6 ha más otra de 20 ha»,
    la de 20. Sin texto, también la que se leyó al verificarlo.
    """
    t = _plain_figures(f"{p.title}. {p.description}")
    found = [surface_m2_from_text(t)]  # esta función solo da una
    for m in _QTY_RE.finditer(t):
        if _unit_kind(m["u"]) == "m2":
            found.append(_num(m["n"]))
        else:  # desde aquí, para leer entero «X ha, Y a y Z ca»
            found.append(surface_m2_from_text(t[m.start() :]))
    if official:  # «200.000 metros» puede ser una distancia: solo cuenta si da más finca
        found += [x for x in _areas(t) if x > official]
    if not p.description:
        found.append(before.get("listing_text_m2"))
    m2 = max((x for x in found if x), default=0)
    return m2 if m2 >= MIN_AREA_M2 else None  # menos es una nave o una casa


def _says_fanegas(p: Parcel, before: dict) -> bool:
    if not p.description and before.get("listing_fanegas"):
        return True
    return bool(_LOCAL_UNITS.search(_deaccent(f"{p.title} {p.description}")))


def _only_by_size(r: ViabilityResult, cfg: dict) -> bool:
    """¿Dejaría de descartarse si la finca fuera mayor?"""
    big = cfg["thresholds"]["surface"]["ideal_ha"] * 10_000  # la que da la nota máxima
    if (r.parcel.size_m2 or 0) >= big:
        return False
    return evaluate_parcel(replace(r.parcel, size_m2=big), cfg).verdict != "DESCARTAR"


def _check_surface(
    r: ViabilityResult, portal: float | None, text: float | None, unread: bool, cfg: dict
) -> None:
    """Contrasta la superficie del anuncio con la oficial y quita la firmeza si toca.

    Con cifra en el anuncio (del portal o del texto) el veredicto solo es firme si la oficial
    de las parcelas conocidas cuadra con ella. Sin cifra, más parcelas solo harían la finca
    mayor: un VIABLE vale, pero un descarte solo por tamaño no se da. Con la cifra solo en el
    texto, que puede ser la de una parcela de varias, ese descarte se da sin firmeza.
    """
    tol = float(cfg.get("verifier", {}).get("area_tolerance", DEFAULT_AREA_TOLERANCE))
    official = r.verification["catastro_surface_m2"]
    said = portal or text

    def m2(x: float) -> str:
        return f"{x:,.0f} m²".replace(",", ".")

    def fits(x: float) -> bool:
        return abs(official - x) <= tol * x

    # Una medida local sin su equivalente en metros no se puede comparar.
    unmeasured = r.verification["listing_fanegas"] and not text
    # Solo importa sin la cifra del portal, o si el texto da una que no se puede comparar.
    by_size = (
        (not portal or unmeasured)
        and bool(official)
        and r.verdict == "DESCARTAR"
        and _only_by_size(r, cfg)
    )
    if not said:
        fanegas = r.verification["listing_fanegas"]
        if not (official and (by_size or fanegas)):
            return
        if fanegas:
            what = "el anuncio la da en fanegas u otra medida local, que cambia según la comarca"
        elif unread:
            what = "ni el portal ni el título dan ninguna cifra"
        else:
            what = "el anuncio no indica ninguna cifra"
        note = f"el Catastro da {m2(official)} y {what}. "
        if by_size:
            r.criteria[0].hard_fail = False
            r.notes = [n for n in r.notes if not n.startswith("Descarte automático por Superficie")]
            r.verdict = "REVISAR"
            note += (
                "La finca puede tener más parcelas, así que no se descarta solo por tamaño: "
                "pide todas las referencias."
            )
        else:
            note += "El veredicto no es firme: confirma que la parcela es la finca entera."
    elif not official:
        note = (
            "el Catastro no da la superficie de la parcela, así que la del anuncio "
            f"({m2(said)}) queda sin contrastar. El veredicto no es firme."
        )
    else:
        # Del texto, una cifra menor puede ser de una nave; una mayor dice que hay más finca.
        differ = not fits(said) or bool(text and text > official and not fits(text))
        if not differ and not by_size:
            return
        shown, who = text, "el texto del anuncio habla de"
        if portal and not (differ and fits(portal)):
            shown, who = portal, "el anuncio dice"
        if not differ and portal:
            why = (
                "el texto la da además en fanegas u otra medida local, que no se convierte, y "
                "la finca puede ser mayor. Confirma qué se vende."
            )
        elif not differ:
            why = (
                "el portal no da la superficie total y esa puede ser la de una sola parcela "
                "de varias. Pide todas las referencias."
            )
        elif official < shown:
            why = "la finca tendrá más parcelas (o el anuncio exagera). Pide todas las referencias."
        else:
            why = "puede que solo se venda una parte. Confirma qué se vende."
        built = " construidos" if r.parcel.catastro_class == "UR" else ""
        note = (
            f"el Catastro da {m2(official)}{built} y {who} {m2(shown)}. "
            f"El veredicto no es firme: {why}"
        )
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
    twins = twins or []
    src_from = from_source_label(p.source)
    previous = {
        "verdict": result.verdict,
        "score": result.overall_score,
        "lat": p.lat,
        "lon": p.lon,
    }
    dossier = None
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
    spent = {}
    if found is None and use_agent:
        from .agents.verifier import locate_with_agent

        try:
            ad = next((q for q in (p, *twins) if q.plans), p)  # el que tenga planos que leer
            by_clues = _by_agent_clues(
                ad, dossier if ad is p else _by_evidence(ad, cfg), cfg, runner
            )
            if by_clues:
                found, dossier, spent = by_clues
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
            options = _shortlist(dossier, cfg, p.municipality)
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
        options = _shortlist(dossier, cfg, p.municipality)
        if options:
            record.update(status="ambigua", candidates=options)
            if not use_agent:
                record["method"] = "pruebas"
            total = sum(c["p"] for c in options)
            result.notes.append(
                f"📍 Ubicación ambigua: ninguna parcela destaca. Las {len(options)} mejores suman "
                f"un {total:.0%} de probabilidad ({', '.join(c['ref'] for c in options)}). Se "
                f"mantiene la ubicación aproximada {src_from} y el veredicto provisional."
            )
            return result
        why = (
            "ni la cascada determinista ni el agente la encontraron"
            if use_agent
            else "el anuncio no trae referencia ni polígono/parcela utilizables "
            "(con --verificar la buscaría el agente)"
        )
        result.notes.append(
            f"📍 Parcela real no localizada: {why}. Se mantiene la ubicación aproximada "
            f"{src_from} y el veredicto provisional (no se descarta por esto)."
        )
        return result

    val = validate_location(
        found["ref_catastral"],
        municipality=p.municipality,
        surface_m2=p.size_m2,
        cfg=cfg,
        area_check=found["method"] not in ("pruebas", "pistas", "a mano", "repetido"),
    )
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
        note = (
            f"📍 La parcela propuesta por {found['method']} (RC {val['ref']}) no pasa la "
            f"validación: {'; '.join(val['reasons'])}. Se mantiene el veredicto provisional."
        )
        if val.get("unavailable"):  # no contestar no es rechazar
            record.update(status="error", error_kind="catastro", error=val["reasons"][0])
            note = f"📍 {val['reasons'][0]}. Vuelve a verificarla más tarde."
        options = _shortlist(dossier, cfg, p.municipality)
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
    text_m2 = _text_surface(p, result.verification, official)
    p2 = replace(
        p,
        size_m2=official if official and not urban else p.size_m2,
        lat=val["lat"],
        lon=val["lon"],
        coord_precision=PRECISION_EXACT,
        point_kind="",  # lat/lon ya no son el punto del anuncio, sino la parcela
        ref_catastral=val["ref"],
        catastro_class=val.get("cls", ""),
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
        "listing_fanegas": _says_fanegas(p, result.verification),
        "surface_checked": True,
    }
    manual = found["method"] == "a mano"
    how = "a mano (elegida" if manual else f"por {found['method']} ({found['source']}"
    r2.notes.insert(
        0,
        f"📍 Ubicación verificada {how}, RC {val['ref']}): "
        f"parcela real a {moved:.1f} km de la posición aproximada {src_from}. Recalificada en "
        f"la parcela real (con la ubicación aproximada era {result.verdict} "
        f"{result.overall_score}/100, provisional).",
    )
    _check_surface(r2, p.size_m2, text_m2, unread, cfg)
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

    Los repetidos de una finca verificada también se sitúan, sin volver al agente.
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

    out = []
    found: dict[int, ViabilityResult] = {}  # anuncio → su resultado, si se ha verificado
    for r in results:
        new = r
        if id(r) in chosen:
            log.info("Verificando ubicación de %s [%s]…", r.parcel.id, "+".join(r.candidate))
            new = verify(r, use_agent=use_agent, runner=runner)
            if new.verification.get("status") == "verificada":
                found[id(r.parcel)] = new
        out.append(new)
    for i, r in enumerate(results):
        same = twins.get(id(r.parcel), [])
        known = next((found[id(t)] for t in same if id(t) in found), None)
        if known and id(r) not in chosen and r.parcel.coord_precision != PRECISION_EXACT:
            out[i] = verify(r, known=known)
        if same:
            out[i].notes.append(twins_note(r.parcel, same))
    return out
