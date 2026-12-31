"""Genera los datos de la webapp a partir de las salidas del agente.

Uso (desde la raíz del proyecto)::

    python webapp/build_data.py                       # demo pública
    python webapp/build_data.py --results "output/results*.json"
    python webapp/build_data.py --download-grid       # refresca la red eléctrica

Entradas:
  - Resultados del agente (JSON de ``solar-agent``). Por defecto, la demo
    versionada ``examples/demo_results.json``; con ``--results`` se fusionan
    los archivos indicados, deduplicando por id de parcela (gana el primero, pero
    uno sin analizar nunca tapa un análisis).
  - ``webapp/data/lineas_raw.json`` y ``subestaciones_raw.json``: GeoJSON del
    WFS oficial de la Agencia Andaluza de la Energía (capas MIEA:LineasElect y
    MIEA:subestaciones). Se descargan con ``--download-grid``.

Salidas (cargables con <script>, así ``index.html`` funciona con doble clic,
sin servidor ni problemas de CORS):
  - ``data/properties.js`` → ``window.SOLAR_PROPERTIES`` (SOLO la demo pública).
  - ``data/properties.local.js`` → tus resultados propios. Está en .gitignore
    y la web lo prefiere cuando existe, así tus datos nunca acaban en el repo.
  - ``data/grid.js`` → ``window.GRID_LINES`` / ``window.GRID_SUBS``.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DATA = os.path.join(HERE, "data")
DEMO_RESULTS = os.path.join(ROOT, "examples", "demo_results.json")
PUBLIC_OUT = os.path.join(DATA, "properties.js")
LOCAL_OUT = os.path.join(DATA, "properties.local.js")

WFS_BASE = "https://www.agenciaandaluzadelaenergia.es/mapwms/wfs"
GRID_LAYERS = {
    "lineas_raw.json": ("MIEA:LineasElect", 50000),
    "subestaciones_raw.json": ("MIEA:subestaciones", 10000),
}


# ── Red eléctrica oficial ───────────────────────────────────────────


def download_grid() -> None:
    """Descarga las capas de líneas y subestaciones del WFS oficial."""
    os.makedirs(DATA, exist_ok=True)
    for fname, (layer, count) in GRID_LAYERS.items():
        params = urllib.parse.urlencode(
            {
                "service": "WFS",
                "version": "2.0.0",
                "request": "GetFeature",
                "typeNames": layer,
                "srsName": "EPSG:4326",
                "outputFormat": "application/json",
                "count": count,
            }
        )
        req = urllib.request.Request(
            f"{WFS_BASE}?{params}",
            headers={"User-Agent": "solar-land-agent/2.1 (open-source PV site screening)"},
        )
        with urllib.request.urlopen(req, timeout=120) as r:
            data = r.read()
        json.loads(data)  # valida que es JSON antes de sobrescribir
        with open(os.path.join(DATA, fname), "wb") as f:
            f.write(data)
        print(f"{fname}: {len(data) / 1024:.0f} KB descargados ({layer})")


def _round_coords(obj, ndigits=5):
    """Redondea recursivamente las coordenadas de una geometría GeoJSON."""
    if isinstance(obj, list):
        if obj and all(isinstance(x, (int, float)) for x in obj):
            return [round(float(x), ndigits) for x in obj]
        return [_round_coords(x, ndigits) for x in obj]
    return obj


def build_grid() -> None:
    """Compacta los GeoJSON crudos del WFS en ``data/grid.js``."""
    with open(os.path.join(DATA, "lineas_raw.json"), encoding="utf-8") as f:
        lines = json.load(f)
    with open(os.path.join(DATA, "subestaciones_raw.json"), encoding="utf-8") as f:
        subs = json.load(f)

    out_lines = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {
                    "type": ft["geometry"]["type"],
                    "coordinates": _round_coords(ft["geometry"]["coordinates"]),
                },
                "properties": {
                    "n": ft["properties"].get("NOMBRE", ""),
                    "v": ft["properties"].get("TENSION", ""),
                    "p": ft["properties"].get("PROPIEDAD", ""),
                },
            }
            for ft in lines.get("features", [])
            if ft.get("geometry")
        ],
    }
    out_subs = [
        {
            "lat": round(ft["geometry"]["coordinates"][1], 5),
            "lon": round(ft["geometry"]["coordinates"][0], 5),
            "n": ft["properties"].get("NOMBRE", ""),
            "v": ft["properties"].get("TENSION_MAX", ""),
            "lv": ft["properties"].get("NIVELES_TENSION_kV", ""),
            "o": ft["properties"].get("PROPIETARIO", ""),
        }
        for ft in subs.get("features", [])
        if ft.get("geometry") and ft["geometry"].get("type") == "Point"
    ]

    path = os.path.join(DATA, "grid.js")
    with open(path, "w", encoding="utf-8") as f:
        f.write(
            "// Red eléctrica de Andalucía. Fuente: Agencia Andaluza de la Energía\n"
            "// (WFS MapMiea). Generado por webapp/build_data.py.\n"
        )
        f.write("window.GRID_LINES = ")
        json.dump(out_lines, f, ensure_ascii=False, separators=(",", ":"))
        f.write(";\nwindow.GRID_SUBS = ")
        json.dump(out_subs, f, ensure_ascii=False, separators=(",", ":"))
        f.write(";\n")
    kb = os.path.getsize(path) / 1024
    print(
        f"grid.js: {len(out_lines['features'])} líneas + {len(out_subs)} "
        f"subestaciones ({kb:.0f} KB)"
    )


# ── Propiedades evaluadas ───────────────────────────────────────────


def _criterion(result: dict, name: str) -> dict:
    for c in result.get("criteria", []):
        if c.get("name") == name:
            return c
    return {}


# Dominios → origen del anuncio (para resultados con source="manual").
_DOMAIN_SOURCES = (
    ("idealista.com", "idealista"),
    ("fotocasa.es", "fotocasa"),
    ("pisos.com", "pisos.com"),
    ("milanuncios.com", "milanuncios"),
    ("subastas.boe.es", "subastas-boe"),
)


def source_of(parcel: dict) -> str:
    """Origen del anuncio: el explícito del CSV o, si es 'manual', el dominio."""
    src = (parcel.get("source") or "").strip()
    if src and src != "manual":
        return src
    url = parcel.get("url") or ""
    for dom, name in _DOMAIN_SOURCES:
        if dom in url:
            return name
    return src or "manual"


def precision_of(parcel: dict, source: str, ov: dict | None) -> tuple[str, str]:
    """Precisión honesta de la coordenada: de dónde sale y cuánto fiarse."""
    ver = parcel.get("verification") or {}
    if ver.get("status") == "verificada":
        how = {
            "agente": "hallada por el agente",
            "pruebas": "hallada por la ficha de pruebas",
            "pistas": "hallada con las pistas del agente",
            "a mano": "elegida a mano",
            "repetido": "hallada en otro anuncio de la misma finca",
        }.get(ver.get("method"), "hallada por el anuncio")
        return ("verificada", f"Verificada (parcela real del Catastro, {how})")
    if ov:
        lvl = (ov.get("level") or "").lower()
        if lvl == "catastro":
            return ("verificada", "Verificada (Catastro, parcela real)")
        if lvl == "paraje":
            return ("mejorada", "Mejorada (paraje del anuncio)")
        return ("mejorada", "Mejorada por el agente")
    if parcel.get("coord_precision") == "exacta" and parcel.get("doubt"):
        return ("exacta", "Exacta, pero puede no ser la parcela que se vende")
    if parcel.get("coord_precision") == "exacta":
        return ("exacta", "Exacta (coordenada de la parcela)")
    if source in ("fotocasa", "pisos.com"):
        return ("anuncio", "Coordenada publicada por el anuncio")
    return ("aproximada", "Aproximada — geocodificada al municipio")


def ad_key(r: dict) -> dict:
    """Lo que dice de qué anuncio es un resultado, aunque luego se mueva a su parcela."""
    p, ver = r["parcel"], r.get("verification") or {}
    m2 = p.get("listed_m2")
    if m2 is None:  # una vez verificada, ``size_m2`` es la superficie oficial
        m2 = ver.get("listing_surface_m2") if ver.get("surface_checked") else p.get("size_m2")
    moved = ver.get("status") == "verificada"
    return {
        "title": p.get("title") or "",
        "url": (p.get("url") or "").strip(),
        "town": p.get("municipality") or "",
        "m2": m2 or None,
        "point": None if moved else [p.get("lat"), p.get("lon")],
    }


def _base(pid: str) -> str:
    return pid.split("@")[0]


def _same_ad(pid: str, a: dict, b: dict) -> bool:
    """¿Son el mismo anuncio dos con el mismo identificador? (``a`` y ``b``: :func:`ad_key`)

    Cada CSV sin columna ``id`` numera sus filas desde ``manual-1``, y sin ``title`` todas se
    llaman igual: ahí hace falta algo más. En la duda son dos: mejor repetida que perdida.
    """
    if a["url"] and b["url"]:
        return a["url"] == b["url"]
    if a["title"] != b["title"]:
        return False
    if not re.fullmatch(r"manual-\d+", _base(pid)):
        return True
    if (a["town"], a["m2"]) != (b["town"], b["m2"]):
        return False
    return bool(a["m2"]) or bool(a["point"] and a["point"] == b["point"])


def _free_id(pid: str, r: dict, path: str, merged: dict[str, dict]) -> str:
    """``id``, o ``id@fichero`` si ese identificador ya es de otro anuncio."""
    stem = os.path.splitext(os.path.basename(path))[0]
    names = [pid, f"{pid}@{stem}", *(f"{pid}@{stem}-{i}" for i in range(2, 100_000))]
    key = ad_key(r)
    return next(n for n in names if n not in merged or _same_ad(pid, ad_key(merged[n]), key))


def load_results(patterns: list[str]) -> list[dict]:
    """Carga y fusiona resultados del agente, deduplicando por id de parcela.

    Dos anuncios distintos con el mismo id se conservan los dos (:func:`_free_id`).
    """
    merged: dict[str, dict] = {}
    for pattern in patterns:
        paths = sorted(glob.glob(pattern)) or [pattern]
        for path in paths:
            if not os.path.exists(path):
                print(f"(no existe: {path})")
                continue
            with open(path, encoding="utf-8") as f:
                results = json.load(f)
            added, analyzed_at = 0, os.path.getmtime(path)
            for r in results:
                r["analyzed_at"] = analyzed_at
                pid = str(r.get("parcel", {}).get("id", ""))
                if not pid:
                    continue
                pid = _free_id(pid, r, path, merged)
                r = {**r, "parcel": {**r["parcel"], "id": pid}}
                if pid not in merged:
                    added += 1
                # Gana el primero, salvo que aquel fallara al analizarse y este no.
                elif not merged[pid].get("error") or r.get("error"):
                    continue
                merged[pid] = r
            print(f"{os.path.relpath(path, ROOT)}: {len(results)} resultados, {added} nuevos")
    return list(merged.values())


_UNCHECKED = (
    "⚠ Superficie: esta ubicación se verificó antes de contrastar la superficie oficial, así "
    "que el veredicto no es firme. Vuelve a verificarla: analiza de nuevo el anuncio con "
    "solar-agent (si la afinaste con el botón, borra antes su entrada de "
    "webapp/data/geo_overrides.json)."
)


_STALE = (
    "⚠ El veredicto es el que se calculó al afinar la ubicación, anterior al último análisis. "
    "Para recalcularlo, borra su entrada de webapp/data/geo_overrides.json."
)


def _not_firm(prop: dict, note: str) -> None:
    notes = list(prop.get("notes") or [])
    if note not in notes:
        notes.insert(1, note)
    prop.update(notes=notes, provisional=True)


def flag_unchecked(prop: dict) -> bool:
    """Quita la firmeza a lo que se verificó sin contrastar la superficie oficial."""
    ver = prop.get("verification") or {}
    verified = ver.get("status") == "verificada" or prop.get("refined") == "catastro"  # 2.1
    if not verified or ver.get("surface_checked"):
        return False
    _not_firm(prop, _UNCHECKED)
    return True


def to_property(r: dict) -> dict:
    """Resultado del agente → registro compacto que consume la webapp."""
    p = r["parcel"]
    grid = _criterion(r, "Conexión a red")
    slope = _criterion(r, "Pendiente")
    irr = _criterion(r, "Irradiación")
    prop = {
        "id": str(p["id"]),
        "ad": ad_key(r),
        "title": p.get("title", ""),
        "lat": p["lat"],
        "lon": p["lon"],
        "size_m2": p.get("size_m2"),
        "size_ha": p.get("size_ha"),
        "price_eur": p.get("price_eur"),
        "price_m2": p.get("price_per_m2"),
        "municipality": p.get("municipality", ""),
        "province": p.get("province", ""),
        "url": p.get("url", ""),
        "source": source_of(p),
        "coord_precision": p.get("coord_precision", ""),
        "ref_catastral": p.get("ref_catastral", ""),
        "doubt": p.get("doubt", ""),
        "listed_m2": p.get("listed_m2"),
        "score": r.get("overall_score"),
        "verdict": r.get("verdict", ""),
        "provisional": bool(r.get("provisional")),
        "candidate": list(r.get("candidate") or []),
        "verification": _verification(r.get("verification") or {}),
        "mw": r.get("potential_mw"),
        "notes": list(r.get("notes", [])),
        "grid_km": grid.get("value"),
        "grid_sub": (grid.get("meta") or {}).get("substation_name", ""),
        "grid_kv": (grid.get("meta") or {}).get("voltage", ""),
        "slope_pct": slope.get("value"),
        "irr_kwh": irr.get("value"),
        "criteria": [
            {
                "name": c.get("name"),
                "score": c.get("score"),
                "value": c.get("value"),
                "unit": c.get("unit", ""),
                "detail": c.get("detail", ""),
                "hard_fail": bool(c.get("hard_fail")),
                "would_discard": bool(c.get("would_discard")),
                "source": c.get("source", ""),
            }
            for c in r.get("criteria", [])
        ],
    }
    flag_unchecked(prop)
    return prop


# Campos que cambia una verificación de ubicación (botón del servidor local).
OVERRIDE_KEYS = (
    "lat",
    "lon",
    "size_m2",
    "size_ha",
    "price_m2",
    "mw",
    "coord_precision",
    "ref_catastral",
    "doubt",
    "listed_m2",
    "criteria",
    "score",
    "verdict",
    "provisional",
    "verification",
    "notes",
    "slope_pct",
    "grid_km",
    "grid_sub",
    "grid_kv",
    "irr_kwh",
)


def _verification(v: dict) -> dict:
    """Lo que la ficha muestra de la verificación (sin trazas internas)."""
    if not v:
        return {}
    keep = (
        "status", "method", "source", "ref_catastral", "confidence", "evidence", "checks",
        "reasons", "moved_km", "model", "usage", "tool_calls", "agent_status", "error_kind",
        "candidates", "parcels", "catastro_surface_m2", "listing_surface_m2", "listing_text_m2",
        "surface_checked",
    )  # fmt: skip
    out = {k: v[k] for k in keep if v.get(k) not in (None, "", [], {})}
    prev = v.get("previous") or {}
    if prev:
        out["previous"] = {"verdict": prev.get("verdict"), "score": prev.get("score")}
    return out


def _override_of(prop: dict, overrides: dict) -> dict | None:
    """Lo guardado para esta parcela, y no para otra que lleve el mismo número.

    El sufijo de ``id@fichero`` depende de qué ficheros se junten, así que no se mira.
    """
    pid, base = prop["id"], _base(prop["id"])
    exact = overrides.get(pid)
    if exact and "ad" not in exact:  # las de antes no dicen de qué anuncio son
        return None if re.fullmatch(r"manual-\d+", base) else exact
    if "ad" not in prop:
        return exact
    for key, ov in overrides.items():
        if _base(key) == base and "ad" in ov and _same_ad(base, ov["ad"], prop["ad"]):
            return ov
    return None


def override_key(pid: str, ad: dict | None, overrides: dict) -> str:
    """Dónde guardar la ubicación de un anuncio sin pisar la de otro con el mismo número."""
    if not ad:
        return pid
    names = [pid, *(f"{_base(pid)}@{i}" for i in range(2, 100_000))]
    names = [k for k in overrides if _base(k) == _base(pid) and "ad" in overrides[k]
             and _same_ad(pid, overrides[k]["ad"], ad)] + names  # fmt: skip
    return next(
        k for k in names
        if k not in overrides or "ad" not in overrides[k] or _same_ad(pid, overrides[k]["ad"], ad)
    )  # fmt: skip


def apply_overrides(
    props: list[dict], overrides: dict, analyzed_at: dict[str, float] | None = None
) -> int:
    """Aplica las ubicaciones afinadas por el agente (botón «afinar ubicación»).

    ``analyzed_at``: cuándo se analizó cada anuncio. Lo guardado antes no pisa un análisis
    posterior de la misma parcela; si la parcela es otra, se respeta pero se avisa.
    """
    n = 0
    for prop in props:
        ov = _override_of(prop, overrides)
        if not ov:
            if prop["id"] in overrides:
                print(
                    f"⚠ La ubicación guardada para {prop['id']} no se aplica a "
                    f"«{prop.get('title', '')}»: puede ser de otro anuncio con el mismo número. "
                    "Vuelve a verificarla."
                )
            continue
        old = "size_m2" not in ov  # guardada sin la superficie oficial
        stale = ov.get("saved_at", 0) < (analyzed_at or {}).get(prop["id"], 0)
        same = ov.get("ref_catastral") and ov["ref_catastral"] == prop.get("ref_catastral")
        if not old and stale and same and prop["verification"].get("surface_checked"):
            continue
        # Si los resultados ya traen una verificación nueva, manda esa: lo antiguo se
        # calculó con la superficie anunciada.
        superseded = old and (prop.get("verification") or {}).get("surface_checked")
        if "verification" in ov:  # formato 2.2: la ficha verificada completa
            if superseded:
                ref = ov.get("ref_catastral")
                by_hand = ov["verification"].get("method") == "a mano"
                if by_hand and ref != prop.get("ref_catastral"):
                    _not_firm(
                        prop,
                        f"📍 A mano habías elegido la parcela RC {ref}, pero se guardó sin su "
                        "superficie oficial y ya no se aplica. Confirma cuál es la buena.",
                    )
                continue
            prop.update({k: ov[k] for k in OVERRIDE_KEYS if k in ov})
            if not old:  # el precio puede haber cambiado desde que se guardó
                price, size = prop.get("price_eur"), prop.get("size_m2")
                prop["price_m2"] = price / size if price and size else None
        else:  # formato 2.1 (afinado sin verificación)
            if superseded:
                continue
            prop.update({k: ov[k] for k in OVERRIDE_KEYS if k in ov and k != "notes"})
            prop["refined"] = ov.get("level", "agente")
            prop["moved_km"] = ov.get("moved_km")
            note = ov.get("note")
            prop["notes"] = ([note] if note else []) + [
                x for x in prop.get("notes", []) if not x.startswith("📍")
            ]
        if stale and not old and "saved_at" in ov:
            prop["notes"] = [*prop["notes"], _STALE]
        flag_unchecked(prop)
        n += 1
    return n


def build_properties(patterns: list[str], out_path: str) -> list[dict]:
    results = load_results(patterns)
    props = [to_property(r) for r in results]
    analyzed_at = {str(r["parcel"]["id"]): r["analyzed_at"] for r in results}
    if not props:
        raise SystemExit(
            "No hay resultados que publicar (revisa --results). Para la demo: "
            "solar-agent --csv examples/demo_parcels.csv --out-dir output/demo && "
            "copia output/demo/results.json a examples/demo_results.json"
        )

    # Correcciones persistidas por webapp/server.py (solo datos locales).
    overrides: dict = {}
    ov_path = os.path.join(DATA, "geo_overrides.json")
    if out_path != PUBLIC_OUT and os.path.exists(ov_path):
        with open(ov_path, encoding="utf-8") as f:
            overrides = json.load(f)
        n_ov = apply_overrides(props, overrides, analyzed_at)
        if n_ov:
            print(f"geo_overrides.json: {n_ov} parcelas con ubicación afinada")

    counts: dict[str, int] = {}
    for prop in props:
        key, label = precision_of(prop, prop["source"], _override_of(prop, overrides))
        prop["precision"], prop["precision_label"] = key, label
        counts[key] = counts.get(key, 0) + 1
    print(f"precisión de ubicación: {counts}")

    props.sort(key=lambda x: -(x["score"] or 0))
    dataset = "demo" if os.path.abspath(out_path) == os.path.abspath(PUBLIC_OUT) else "local"
    if dataset == "demo":  # solo sirve para guardar ubicaciones, y en la demo no se guardan
        for prop in props:
            del prop["ad"]
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(f'window.SOLAR_DATASET = "{dataset}";\n')
        f.write("window.SOLAR_PROPERTIES = ")
        json.dump(props, f, ensure_ascii=False, separators=(",", ":"))
        f.write(";\n")
    verdicts: dict[str, int] = {}
    for x in props:
        verdicts[x["verdict"]] = verdicts.get(x["verdict"], 0) + 1
    print(
        f"{os.path.relpath(out_path, ROOT)}: {len(props)} propiedades {verdicts} "
        f"({os.path.getsize(out_path) / 1024:.0f} KB)"
    )
    if pending := verdicts.get("SIN ANALIZAR"):
        print(f"Sin analizar: {pending} de {len(props)} (el motivo va en las notas de cada una)")
    return props


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Genera los datos de la webapp.")
    ap.add_argument(
        "--results",
        nargs="+",
        help="JSON(s) de resultados del agente (admite comodines). "
        "Por defecto, la demo pública examples/demo_results.json.",
    )
    ap.add_argument(
        "--out",
        help="Archivo de salida. Por defecto data/properties.js "
        "para la demo y data/properties.local.js para el resto.",
    )
    ap.add_argument(
        "--grid",
        action="store_true",
        help="Regenera también data/grid.js desde los GeoJSON crudos.",
    )
    ap.add_argument(
        "--download-grid",
        action="store_true",
        help="Descarga la red eléctrica del WFS oficial y regenera grid.js.",
    )
    args = ap.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    os.makedirs(DATA, exist_ok=True)
    if args.download_grid:
        download_grid()
    if args.grid or args.download_grid:
        build_grid()

    patterns = args.results or [DEMO_RESULTS]
    is_demo = patterns == [DEMO_RESULTS]
    out = args.out or (PUBLIC_OUT if is_demo else LOCAL_OUT)
    if not is_demo and os.path.abspath(out) == os.path.abspath(PUBLIC_OUT):
        print(
            "Aviso: estás escribiendo datos propios en properties.js, que está "
            "versionado. Revisa el diff antes de hacer commit."
        )
    build_properties(patterns, out)
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
