"""Motor de puntuación de viabilidad.

Combina los criterios investigados (superficie, pendiente, irradiación,
distancia a red eléctrica oficial, espacios protegidos oficiales y contexto)
en una puntuación ponderada 0-100 y emite un veredicto.
"""

from __future__ import annotations

import logging
from dataclasses import replace

from .geo.catastro_clase import land_class
from .geo.context import VIAS_RADIUS_M, get_context
from .geo.entorno import capacity_note, nearest_plant, nearest_way
from .geo.flood import get_flood
from .geo.grid import OSM_RADIUS_KM, get_grid
from .geo.irradiation import get_pv_yield
from .geo.municipios import municipio_exacto
from .geo.protected import OSM_SOURCE, get_protected
from .geo.region import in_andalusia
from .geo.terrain import get_slope
from .models import (
    POINT_INDEPENDENT,
    PRECISION_EXACT,
    CriterionScore,
    Parcel,
    ViabilityResult,
    from_source_label,
)

log = logging.getLogger(__name__)


def _lerp_score(value, good, bad):
    """Interpola 100..0 linealmente entre 'good' y 'bad'."""
    if good < bad:  # menor es mejor
        if value <= good:
            return 100.0
        if value >= bad:
            return 0.0
        return 100.0 * (bad - value) / (bad - good)
    else:  # mayor es mejor
        if value >= good:
            return 100.0
        if value <= bad:
            return 0.0
        return 100.0 * (value - bad) / (good - bad)


def _short(value: float, *limits: float) -> str:
    """Con un decimal, o con los que hagan falta para no parecer justo en un límite sin estarlo."""
    digits = 1
    while digits < 4 and any(value != x and round(value, digits) == x for x in limits):
        digits += 1
    return f"{value:.{digits}f}"


# ── Criterios individuales ──────────────────────────────────────


def score_surface(parcel: Parcel, cfg: dict) -> tuple[CriterionScore, float | None]:
    plant = cfg["plant"]
    ideal_ha = cfg["thresholds"]["surface"]["ideal_ha"]
    ha_per_mw = plant["ha_per_mw"]
    min_mw = plant["min_mw"]
    ha = parcel.size_ha
    if ha is None:
        return CriterionScore(
            "Superficie", 50.0, None, "ha", "No disponible: el anuncio no indica la superficie"
        ), None
    potential_mw = ha / ha_per_mw
    min_ha = min_mw * ha_per_mw
    meta = {"ha": round(ha, 2), "potential_mw": round(potential_mw, 2), "ha_per_mw": ha_per_mw}
    if ha < min_ha:
        score = _lerp_score(ha, min_ha, 0) * 0.5
        hard = ha < (min_ha * 0.5)
        mw = _short(potential_mw, min_mw)
        detail = f"{_short(ha, min_ha)} ha → ~{mw} MW (insuficiente, mín {min_ha:.0f} ha)"
        return CriterionScore(
            "Superficie",
            round(score, 1),
            round(ha, 1),
            "ha",
            detail,
            hard_fail=hard,
            needs_review=not hard,  # por debajo de la potencia mínima no hay VIABLE
            meta=meta,
        ), potential_mw
    # De min_ha (umbral viable) a ideal_ha: 50 → 100. Arranca en 50 para
    # enlazar de forma continua con la rama < min_ha (que tiende a 50⁻) y
    # evitar que la parcela de tamaño mínimo (1 MW) puntúe 0.
    score = 50.0 + 0.5 * _lerp_score(ha, ideal_ha, min_ha)
    detail = f"{ha:.1f} ha → ~{potential_mw:.1f} MW potenciales"
    return CriterionScore(
        "Superficie", round(score, 1), round(ha, 1), "ha", detail, meta=meta
    ), potential_mw


def score_slope(slope_res: dict, cfg: dict) -> CriterionScore:
    """Puntúa la pendiente con tramos calibrados según el informe técnico:
    ≤5% óptima · ≤15% aceptable · 15-25% construible con sobrecoste ·
    25-30% sobrecoste alto · >30% (~17°) inviable -> descarte."""
    th = cfg["thresholds"]["slope"]
    if not slope_res.get("ok"):
        return CriterionScore(
            "Pendiente", 50.0, None, "%", f"No disponible ({slope_res.get('error', '')[:40]})"
        )
    slope = slope_res["slope_pct"]
    exc = th["excellent_pct"]
    acc = th["acceptable_pct"]
    rev = th.get("review_pct", (acc + th["max_pct"]) / 2)
    mx = th["max_pct"]
    if slope <= exc:
        score, q = 100.0, "óptima"
    elif slope <= acc:
        score = 100 - 30 * (slope - exc) / (acc - exc)
        q = "aceptable"
    elif slope <= rev:
        score = 70 - 40 * (slope - acc) / (rev - acc)
        q = "elevada (construible con sobrecoste de explanación)"
    elif slope <= mx:
        score = 30 - 30 * (slope - rev) / (mx - rev)
        q = "fuerte (sobrecoste alto)"
    else:
        score, q = 0.0, "muy elevada — inviable"
    hard = slope > mx
    detail = f"{slope:.1f}% (elev. {slope_res['elevation_m']} m) — {q}"
    return CriterionScore(
        "Pendiente",
        round(score, 1),
        slope,
        "%",
        detail,
        hard_fail=hard,
        source="Open-Meteo (modelo de elevación)",
        meta={"elevation_m": slope_res["elevation_m"], "sobrecoste": acc < slope <= mx},
    )


def score_irradiation(parcel: Parcel, cfg: dict) -> CriterionScore:
    return irradiation_criterion(get_pv_yield(parcel.lat, parcel.lon, cfg), cfg)


def irradiation_criterion(res: dict, cfg: dict) -> CriterionScore:
    """Puntúa un resultado de :func:`get_pv_yield` (sin red, para la calibración)."""
    ref = cfg["thresholds"]["irradiation"]["ref_kwh_kwp_year"]
    if not res.get("ok"):
        return CriterionScore(
            "Irradiación", 60.0, None, "kWh/kWp", f"No disponible ({res.get('error', '')[:40]})"
        )
    sy = res["specific_yield"]
    score = _lerp_score(sy, ref, ref * 0.7)
    detail = f"{sy:.0f} kWh/kWp/año (irrad. plano {res['plane_irradiation']:.0f} kWh/m²)"
    return CriterionScore(
        "Irradiación",
        round(score, 1),
        round(sy, 0),
        "kWh/kWp",
        detail,
        source="PVGIS (Comisión Europea)",
        meta={"plane_irradiation": round(res["plane_irradiation"])},
    )


def score_grid(parcel: Parcel, cfg: dict) -> CriterionScore:
    # En la franja de la frontera, donde el contorno no basta, decide el municipio.
    border = municipio_exacto(parcel.municipality) and not in_andalusia(parcel.lat, parcel.lon)
    where = {"andalusian": True} if border else {}
    return grid_criterion(get_grid(parcel.lat, parcel.lon, cfg, **where), cfg)


def grid_criterion(res: dict, cfg: dict) -> CriterionScore:
    """Puntúa un resultado de :func:`get_grid` (sin red: la calibración lo
    reutiliza con distancias recalculadas sobre otro catálogo)."""
    th = cfg["thresholds"]["grid"]
    outside = res.get("outside_andalusia", False)
    meta = {"outside_andalusia": True, "not_firm": True} if outside else {}
    no_catalogue = "fuera de Andalucía o cerca de su límite, sin catálogo oficial completo"
    ask = "pregunta a la distribuidora por un punto de conexión antes de avanzar."
    if not res.get("ok"):
        why = f"No disponible ({res.get('error', '')[:40]})"
        if outside:
            why += f"; {no_catalogue}"
            meta["review_note"] = f"La distancia a la red no se conoce ({no_catalogue}): {ask}"
        return CriterionScore(
            "Conexión a red", 50.0, None, "km", why, needs_review=outside, meta=meta
        )
    sub = res.get("substation_km")
    line = res.get("powerline_km")
    source = res.get("source", "")
    # Sin ninguna en el radio de búsqueda, la más cercana está más allá: se puntúa con ese mínimo.
    dist = OSM_RADIUS_KM if sub is None else sub
    how_far = (
        f"a más de {dist:.0f} km"
        if sub is None
        else f"a {_short(dist, th['max_km'], th['acceptable_km'])} km"
    )
    score = _lerp_score(dist, th["excellent_km"], th["max_km"])
    hard = sub is None or dist > th["max_km"]
    name = res.get("substation_name", "")
    volt = res.get("substation_voltage", "")
    tag = f" «{name}»" if name else ""
    tag += f" {volt}" if volt else ""
    if sub is None:
        detail = f"ninguna subestación en {dist:.0f} km: la más cercana está {how_far}"
    else:
        detail = f"subestación{tag} {how_far}"
    if line is not None:
        detail += f"; línea a {line:.1f} km"
    detail += (
        " — dentro del límite económico (5 km)"
        if dist <= th["acceptable_km"]
        else " — supera el límite económico recomendado"
    )
    # Lejos de toda subestación, pero con una línea cerca (o sin poder comprobarlo): no descarta.
    near = res.get("near_line_km")
    spared = hard and (near is not None or "near_line_error" in res)
    if spared:
        detail += (
            f", pero hay una línea de 50-400 kV a {near:.1f} km"
            if near is not None
            else "; no se ha podido comprobar si hay una línea cerca"
        )
    far_note = f"La subestación más cercana está {how_far} y lo normal sería descartarla"
    review_note = f"{far_note}: {ask}" if spared else ""
    if outside:
        detail += f"; {no_catalogue}"
        review_note = f"La distancia a la red no es firme ({no_catalogue}): {ask}"
        if hard:
            review_note = f"{far_note}, pero el dato no es firme ({no_catalogue}): {ask}"
    elif res.get("fallback"):
        detail += "; dato de OpenStreetMap, el catálogo oficial no contesta"
        review_note = (
            f"La subestación más cercana está {how_far} según OpenStreetMap, porque el catálogo "
            "oficial no contesta. El dato no es firme: vuelve a analizarla más tarde."
        )
    if review_note:
        meta["review_note"] = review_note
    if res.get("fallback") or "near_line_error" in res:
        meta["not_firm"] = True
    return CriterionScore(
        "Conexión a red",
        round(score, 1),
        None if sub is None else round(dist, 1),  # el radio de búsqueda no es una distancia
        "km",
        detail,
        hard_fail=hard and not review_note,
        needs_review=bool(review_note),
        source=source,
        meta={
            "substation_name": name,
            "voltage": volt,
            "owner": res.get("substation_owner", ""),
            "powerline_km": line,
            "near_line_km": near,
            **meta,
        },
    )


def score_protected(parcel: Parcel, cfg: dict, prot: dict) -> CriterionScore:
    if not prot.get("ok"):
        return CriterionScore(
            "Espacios protegidos", 50.0, None, "", f"No disponible ({prot.get('error', '')[:40]})"
        )
    source = prot.get("source", "")
    name = prot.get("name", "")
    code = prot.get("code", "")
    ptype = prot.get("type", "")
    label = name + (f" [{code}]" if code else "")
    if prot.get("inside") and source != OSM_SOURCE:  # OSM solo ve que hay un borde cerca
        detail = f"⛔ DENTRO de Red Natura: {label} — {ptype}"
        return CriterionScore(
            "Espacios protegidos",
            0.0,
            None,
            "",
            detail,
            hard_fail=True,
            source=source,
            meta={"name": name, "code": code, "type": ptype, "status": "dentro"},
        )
    if prot.get("nearby"):
        buf = cfg["thresholds"]["protected"]["buffer_m"]
        detail = f"⚠ Espacio protegido a < {buf / 1000:.0f} km: {label} — {ptype}"
        return CriterionScore(
            "Espacios protegidos",
            35.0,
            None,
            "",
            detail,
            needs_review=source == OSM_SOURCE,
            source=source,
            meta={
                "name": name,
                "code": code,
                "type": ptype,
                "status": "cercano",
                "not_firm": source == OSM_SOURCE,
            },
        )
    detail = "Sin Red Natura/espacios protegidos en el radio de alerta"
    return CriterionScore(
        "Espacios protegidos", 100.0, None, "", detail, source=source, meta={"status": "limpio"}
    )


def score_access(parcel: Parcel, cfg: dict, context: dict) -> CriterionScore:
    th = cfg["thresholds"]["urban"]
    if not context.get("ok"):
        return CriterionScore("Acceso / núcleos", 50.0, None, "km", "No disponible")
    urban_km = context.get("urban_km")
    name = context.get("urban_name") or ""
    river_km = context.get("river_km")
    meta = {"urban_name": name, "river_km": river_km}
    if urban_km is None:
        return CriterionScore(
            "Acceso / núcleos",
            40.0,
            None,
            "km",
            "Sin núcleos urbanos próximos (acceso dudoso)",
            meta=meta,
        )
    min_km = th["min_distance_m"] / 1000.0
    if urban_km < min_km:
        detail = f"Muy pegado a {name} ({urban_km * 1000:.0f} m)"
        score = 50.0
    else:
        score = _lerp_score(urban_km, min_km + 1.0, th["max_useful_km"])
        detail = f"Núcleo más cercano: {name} a {urban_km:.1f} km"
    if river_km is not None and river_km < 0.2:
        # Solo avisa: como tope de la puntuación no distinguía nada (docs/CALIBRATION.md).
        detail += f"; ⚠ cauce a {river_km * 1000:.0f} m"
    return CriterionScore(
        "Acceso / núcleos",
        round(score, 1),
        round(urban_km, 1),
        "km",
        detail,
        source="OpenStreetMap",
        meta=meta,
    )


def score_flood(cfg: dict, flood: dict, slope_res: dict, context: dict) -> CriterionScore:
    """Inundabilidad según el mapa oficial (SNCZI) en el punto de la parcela.

    Lo que el mapa no ha estudiado no puntúa: no es buena señal ni mala. Un cauce cercano en
    terreno llano solo se apunta; como puntuación no distinguía nada (docs/CALIBRATION.md).
    """
    name, source = "Inundabilidad", flood.get("source", "")
    if not flood.get("ok"):
        why = f"No disponible ({flood.get('error', '')[:40]})"
        return CriterionScore(name, 50.0, None, "", why, source=source)
    years, depth = flood["years"], flood["depth_m"]
    if years:
        by_sea = " por el mar" if flood["sea"] else ""
        return CriterionScore(
            name,
            15.0 if years <= 100 else 50.0,
            depth,
            "m",
            f"⚠ Zona inundable{by_sea}: {depth:.1f} m de agua con periodo de retorno de {years} años",
            needs_review=years <= 100,
            source=source,
            meta={"status": f"inundable {years}", "sea": flood["sea"]},
        )
    if flood["studied"]:
        detail = "Zona estudiada y seca, incluso con periodo de retorno de 500 años"
        return CriterionScore(name, 100.0, None, "", detail, source=source, meta={"status": "seco"})
    detail, meta = "Sin estudiar en el mapa oficial: no puntúa", {"status": "sin estudiar"}
    th = cfg["thresholds"].get("flood", {})
    river_km = context.get("river_km") if context.get("ok") else None
    flat = slope_res.get("ok") and slope_res["slope_pct"] < th.get("flat_slope_pct", 4)
    if river_km is not None and river_km * 1000 < th.get("river_near_m", 250) and flat:
        meta["river_m"] = round(river_km * 1000)
        detail += f" · ⚠ cauce a {meta['river_m']} m en terreno llano"
    return CriterionScore(name, None, None, "", detail, source=source, meta=meta)


# Por debajo de esta producción (kWh/kWp al año) queda el 1,5 % del suelo rústico andaluz y
# ninguna planta conocida; todo ello se descarta ya por otra regla (docs/CALIBRATION.md). Solo vale
# para el panel por defecto.
LOWEST_YIELD = 1513
_USUAL_PANEL = {"panel_tilt_deg": 30, "panel_azimuth_deg": 0, "system_loss_pct": 14}


def _lowest_scores(parcel: Parcel, cfg: dict) -> dict[str, float]:
    """Lo peor que puede puntuar un criterio de poco peso cuyo servicio no contesta.

    Si ni así baja del umbral, el dato que falta no cambia el veredicto. Los que no salen aquí
    exigen dato real, porque pueden descartar o retener.
    """
    lowest = {"Acceso / núcleos": 0.0}
    usual = all(cfg["plant"].get(k, v) == v for k, v in _USUAL_PANEL.items())
    if usual and in_andalusia(parcel.lat, parcel.lon):
        ref = cfg["thresholds"]["irradiation"]["ref_kwh_kwp_year"]
        lowest["Irradiación"] = _lerp_score(LOWEST_YIELD, ref, ref * 0.7)
    return lowest


# ── Orquestador ─────────────────────────────────────────────────


LEGAL_TRIGGER_HA = 150  # ocupación a partir de la cual también hay incidencia territorial
POINT_CRITERIA_LABEL = "pendiente, red, espacios protegidos, inundabilidad, acceso e irradiación"


def evaluate_parcel(parcel: Parcel, cfg: dict, context: dict | None = None) -> ViabilityResult:
    """Evalúa una parcela contra todos los criterios.

    Con coordenada exacta (``coord_precision == "exacta"``) todos los criterios
    pueden descartar. Con ubicación aproximada, los que dependen del punto
    puntúan y avisan pero no descartan: el veredicto queda **provisional** y
    solo descarta lo independiente del punto (superficie < 1 ha).

    Si la parcela no cuadra con el anuncio (``parcel.doubt``), también es
    provisional y como mucho REVISAR: no descarta nada, salvo la superficie cuando es demasiado
    pequeña tanto en el Catastro como en el anuncio.

    ``context``: el de :func:`get_context`, si ya se tiene y no hay que pedirlo.
    """
    weights = cfg["weights"]
    result = ViabilityResult(parcel=parcel)
    exact = parcel.coord_precision == PRECISION_EXACT
    land_hold = ""  # por qué no se sabe la clase del suelo, aunque el punto sea exacto
    if exact and not parcel.catastro_class:
        land = land_class(parcel.lat, parcel.lon, parcel.ref_catastral, cfg)
        land_hold = land["hold"]
        parcel = result.parcel = replace(parcel, catastro_class=land["cls"])
        if land["cls"] == "UR":
            return _urban_discard(parcel, cfg, result, land["rc"])
    if parcel.catastro_class == "UR":
        return _urban_discard(parcel, cfg, result)

    prot = get_protected(parcel.lat, parcel.lon, cfg)
    context = context or get_context(parcel.lat, parcel.lon, cfg)
    # La pendiente se calcula una sola vez y se reutiliza en inundabilidad.
    slope_res = get_slope(parcel.lat, parcel.lon, cfg)
    flood = get_flood(parcel.lat, parcel.lon, cfg)

    surf_c, potential_mw = score_surface(parcel, cfg)
    result.potential_mw = round(potential_mw, 1) if potential_mw else None
    grid_c = score_grid(parcel, cfg)
    flood_c = score_flood(cfg, flood, slope_res, context)

    result.criteria = [
        surf_c,
        score_slope(slope_res, cfg),
        score_irradiation(parcel, cfg),
        grid_c,
        score_protected(parcel, cfg, prot),
        score_access(parcel, cfg, context),
        flood_c,
    ]

    wmap = {
        "Superficie": weights["surface"],
        "Pendiente": weights["slope"],
        "Irradiación": weights["irradiation"],
        "Conexión a red": weights["grid_distance"],
        "Espacios protegidos": weights["protected_area"],
        "Acceso / núcleos": weights["access_urban"],
        "Inundabilidad": weights.get("flood", 0.0),
    }
    # Normalización defensiva: el resultado es 0-100 aunque los pesos no
    # sumen exactamente 1.0 (p.ej. si se editan a mano en config.yaml) o alguno no puntúe.
    scored = [c for c in result.criteria if c.score is not None]
    wsum = sum(wmap.get(c.name, 0.0) for c in scored) or 1.0

    def total(instead: dict[str, float]) -> float:
        points = sum(instead.get(c.name, c.score) * wmap.get(c.name, 0.0) for c in scored)
        return round(points / wsum, 1)

    result.overall_score = total({})

    # ── Avisos informativos (no afectan a la puntuación) ──────────
    # 1) Pendiente en el tramo de sobrecoste.
    for c in result.criteria:
        if c.name == "Pendiente" and c.meta.get("sobrecoste"):
            result.notes.append(
                "Pendiente 15-30%: construible pero con sobrecoste de explanación/estructura."
            )
    # 2) Informe de incidencia territorial (Instrucción 1/2025): cerca de un núcleo o de otra
    #    planta, o de mucha superficie.
    trig = cfg["thresholds"]["urban"].get("legal_trigger_km", 3)
    reasons = []
    if context.get("ok") and context.get("urban_km") is not None and context["urban_km"] < trig:
        town = context.get("urban_name") or "un núcleo"
        reasons.append(f"está a {context['urban_km']:.1f} km de {town}")
    plant = nearest_plant(parcel.lat, parcel.lon, cfg)
    if plant and plant["km"] < trig:
        reasons.append(
            f"tiene a {plant['km']:.1f} km otra planta, {plant['name']} ({plant['mw']:.0f} MW)"
        )
    if (parcel.size_ha or 0) > LEGAL_TRIGGER_HA:
        reasons.append(f"pasa de {LEGAL_TRIGGER_HA} ha, si la planta la ocupa entera")
    if reasons:
        result.notes.append(
            f"Activa evaluación de incidencia territorial (Instrucción 1/2025: <{trig} km o "
            f">{LEGAL_TRIGGER_HA} ha): {'; '.join(reasons)}."
        )
    # 3) Vía pecuaria cercana, del inventario oficial o, si no contesta, de OSM (parcial).
    way = nearest_way(parcel.lat, parcel.lon, cfg)
    via = ""
    if way:
        via = f"Vía pecuaria {way['name']} a ~{way['m']} m (inventario oficial, trazado aproximado)"
    elif way is None and context.get("ok") and context.get("via_m") is not None:
        nm = f" «{context['via_name']}»" if context.get("via_name") else ""
        near = context["via_m"] < VIAS_RADIUS_M
        how_far = f"~{context['via_m']} m" if near else f"menos de {VIAS_RADIUS_M} m"
        via = f"Posible vía pecuaria{nm} a {how_far} (OSM)"
    if via:
        result.notes.append(f"{via}: dominio público con servidumbre de paso — confirmar en REVPA.")

    # 4) Inundabilidad: lo que nadie ha estudiado y lo que prohíbe la ley.
    if flood_c.score is None:
        river_m = flood_c.meta.get("river_m")
        clue = f" Hay un cauce a {river_m} m en terreno llano." if river_m is not None else ""
        result.notes.append(
            "Nadie ha estudiado oficialmente si aquí se inunda, y la puntuación no lo cuenta: "
            f"pregunta al organismo de cuenca.{clue}"
        )
    elif flood_c.needs_review and not flood_c.meta["sea"]:
        result.notes.append(
            "Si cae en la zona de flujo preferente, no se admiten instalaciones nuevas de media "
            "o alta tensión (RDPH, art. 9 bis)."
        )

    # 5) Lo que la red deja sin cerrar: lejos pero con una línea cerca, o sin catálogo oficial.
    if grid_c.needs_review:
        result.notes.append(grid_c.meta["review_note"])
    room = capacity_note(parcel.lat, parcel.lon, cfg)
    if room:
        result.notes.append(room)
    if land_hold:
        result.notes.append(land_hold)

    # Aviso de completitud: criterios sin datos reales (puntuación neutral).
    missing = [c.name for c in result.criteria if c.detail.startswith("No disponible")]
    if missing:
        result.notes.append(
            "Fiabilidad reducida — sin datos en: "
            + ", ".join(missing)
            + " (se usó puntuación neutral)"
        )
    # Entre qué notas puede quedar con los datos que faltan.
    highest = total(dict.fromkeys(missing, 100.0))
    floor = {name: s for name, s in _lowest_scores(parcel, cfg).items() if name in missing}
    worst = total(floor) if floor.keys() == set(missing) else None  # None: puede ser cualquiera
    settled = worst is not None and worst >= cfg["verdict"]["viable_min_score"]

    if not exact or parcel.doubt:
        # Sin la parcela real, o con dudas de que lo sea, el punto no puede descartar.
        result.provisional = True
        firm = POINT_INDEPENDENT
        if parcel.doubt:
            listed_c, _ = score_surface(replace(parcel, size_m2=parcel.listed_m2), cfg)
            firm = POINT_INDEPENDENT if listed_c.hard_fail else set()
        for c in result.criteria:
            if c.hard_fail and c.name not in firm:
                c.hard_fail, c.would_discard = False, True

    v = cfg["verdict"]
    hard = [c for c in result.criteria if c.hard_fail]
    would = [c for c in result.criteria if c.would_discard]
    held = [c for c in result.criteria if c.needs_review]
    if hard:
        result.verdict = "DESCARTAR"
        for c in hard:
            result.notes.append(f"Descarte automático por {c.name}: {c.detail}")
    elif would:
        result.verdict = "REVISAR"
        real = (
            "la parcela de la referencia" if parcel.doubt and exact else "esta ubicación aproximada"
        )
        for c in would:
            result.notes.append(
                f"Descartaría por {c.name} si {real} fuera la real: "
                f"{c.detail} — pendiente de verificar la parcela."
            )
    elif result.overall_score >= v["viable_min_score"]:
        if missing and not settled and v.get("require_complete_data", True):
            # Un VIABLE debe estar respaldado por datos reales en TODOS los
            # criterios: con huecos (puntuación neutral) se queda en REVISAR.
            result.verdict = "REVISAR"
            result.notes.append(
                f"Score de VIABLE ({result.overall_score}) con datos incompletos: "
                "se marca REVISAR hasta disponer de todos los criterios."
            )
        for c in held:
            result.verdict = "REVISAR"
            result.notes.append(
                f"Score de VIABLE ({result.overall_score}), pero {c.name} lo deja en REVISAR."
            )
        if land_hold:
            result.verdict = "REVISAR"
            result.notes.append(
                f"Score de VIABLE ({result.overall_score}), pero sin saber la clase del suelo se "
                "queda en REVISAR."
            )
        if parcel.doubt:
            # Se ha puntuado una parcela que puede no ser la que se vende.
            result.verdict = "REVISAR"
            result.notes.append(
                f"Score de VIABLE ({result.overall_score}), pero se queda en REVISAR hasta "
                "aclarar qué parcela se vende."
            )
        if not result.verdict:
            result.verdict = "VIABLE"
            if missing and settled:
                result.notes.append(
                    f"VIABLE aunque falte {' y '.join(missing)}: con el peor valor esperable "
                    f"la nota sería {worst}."
                )
            if "Acceso / núcleos" in missing:
                result.notes.append(
                    "Sin comprobar por falta de OpenStreetMap: núcleo a menos de 3 km "
                    "(Instrucción 1/2025)"
                    + (", cauces y vías pecuarias." if way is None else " y cauces.")
                )
    elif (
        highest >= v["review_min_score"]
        or result.provisional
        or any(c.meta.get("not_firm") for c in result.criteria)
    ):
        # Con ubicación aproximada, o sin datos firmes, una nota baja tampoco descarta.
        result.verdict = "REVISAR"
    else:
        result.verdict = "DESCARTAR"
        result.notes.append(
            f"Puntuación de {result.overall_score}, por debajo del mínimo de "
            f"{v['review_min_score']} para revisarla."
        )
    if parcel.doubt:
        result.notes.insert(0, f"📍 Veredicto provisional: {parcel.doubt}")
    elif result.provisional:
        result.notes.insert(
            0,
            f"📍 Veredicto provisional: ubicación aproximada {from_source_label(parcel.source)}. "
            f"Los criterios que dependen del punto ({POINT_CRITERIA_LABEL}) puntúan pero no "
            "descartan hasta verificar la parcela real.",
        )
    return result


def _urban_discard(
    parcel: Parcel, cfg: dict, result: ViabilityResult, rc: str = ""
) -> ViabilityResult:
    """Suelo urbano según el Catastro: se descarta sin consultar el resto de datos."""
    surf_c, potential_mw = score_surface(parcel, cfg)
    result.potential_mw = round(potential_mw, 1) if potential_mw else None
    result.criteria = [surf_c]
    result.overall_score = 0.0
    result.verdict = "DESCARTAR"
    rc = rc or parcel.ref_catastral
    ref = f" (RC {rc})" if rc else ""
    result.notes.append(
        f"Descarte automático: suelo urbano según el Catastro{ref}. "
        "El proyecto solo criba suelo rústico."
    )
    return result


# ── Candidatos a verificación de ubicación ─────────────────────────


def _surface_only_key(r: ViabilityResult) -> tuple:
    """Puntuación sin los criterios de ubicación (solo la superficie, que no
    depende del punto); a igualdad, el más barato por m²."""
    surface = next((c.score for c in r.criteria if c.name == "Superficie"), 0.0)
    ppm = r.parcel.price_per_m2
    return (-surface, ppm if ppm is not None else float("inf"))


def select_candidates(
    results: list[ViabilityResult], cfg: dict, twins: dict[int, list] | None = None
) -> list[ViabilityResult]:
    """Elige qué parcelas verifica el agente y las marca en ``result.candidate``.

    * **N1**: las mejores por la puntuación provisional completa.
    * **N2**: las mejores por la puntuación SIN los criterios de ubicación (la
      superficie; a igualdad, el menor precio por m²).

    Se toma la unión. Una parcela en las dos listas se verifica una sola vez y
    se marca como doble candidato (buena señal: es buena con y sin la
    ubicación). No se rellena con las siguientes de la lista. Solo compiten las
    parcelas con ubicación no exacta y no descartadas.

    ``twins``: los anuncios de una misma finca (:func:`.duplicates.find_twins`). Solo
    ocupan un puesto, el del primero que salga.
    """
    vcfg = cfg.get("verifier", {})
    n1, n2 = int(vcfg.get("n1", 5)), int(vcfg.get("n2", 5))
    pool = [
        r
        for r in results
        if r.parcel.coord_precision != PRECISION_EXACT and r.verdict != "DESCARTAR"
    ]
    by_score = sorted(pool, key=lambda r: -r.overall_score)
    by_surface = sorted(pool, key=_surface_only_key)
    chosen: list[ViabilityResult] = []
    for tag, ranked, n in (("N1", by_score, n1), ("N2", by_surface, n2)):
        taken: list[ViabilityResult] = []
        for r in ranked:
            if len(taken) >= n:
                break
            same = {id(r.parcel), *(id(p) for p in (twins or {}).get(id(r.parcel), ()))}
            r = next((c for c in chosen if id(c.parcel) in same), r)
            if any(r is t for t in taken):
                continue
            taken.append(r)
            if tag not in r.candidate:
                r.candidate.append(tag)
            if not any(r is c for c in chosen):
                chosen.append(r)
    return chosen
