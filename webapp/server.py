"""Servidor local de la webapp con el agente geolocalizador integrado.

Sirve la webapp estática (igual que ``python -m http.server``) y añade:

  GET  /api/health          → {"ok": true}  (el frontend muestra el botón)
  POST /api/geolocate {id}  → busca la parcela real y re-evalúa la ficha.

El botón «🛰 Afinar ubicación» intenta, en orden de fiabilidad (todo gratis,
sin API de pago):

  1. Catastro por referencia catastral / polígono-parcela, si el CSV de
     entrada aporta descripción, RC o fotos (``--csv``) — + OCR local.
  2. Paraje del título/descripción vía Nominatim/OSM, con guardarraíl de
     municipio (geocode.py).

Si encuentra una coordenada mejor, RE-EVALÚA la parcela entera con el mismo
motor que la CLI (``evaluate_parcel``) y lo guarda en
``data/geo_overrides.json`` (git-ignored), que ``build_data.py`` aplica a los
datos locales (``properties.local.js``). La demo pública no se modifica.

Uso:  python webapp/server.py [--port 8123] [--csv mis_terrenos.csv ...]
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import re
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import build_data  # noqa: E402

from solar_agent.config import load_config  # noqa: E402
from solar_agent.geo import haversine_km  # noqa: E402
from solar_agent.geo.geocode import geocode  # noqa: E402
from solar_agent.geo.geolocate import geolocate_listing  # noqa: E402
from solar_agent.models import PRECISION_EXACT, Parcel  # noqa: E402
from solar_agent.scoring import evaluate_parcel  # noqa: E402

log = logging.getLogger("webapp.server")
DEFAULT_PORT = 8123
OVERRIDES = os.path.join(HERE, "data", "geo_overrides.json")
_LOCK = threading.Lock()

CFG = load_config()
CFG.setdefault("geolocate", {})["enable_vision"] = False  # sin API de pago
EXTRA_CSVS: list[str] = []  # CSV de entrada con descripción/RC/fotos (--csv)


# ── Datos ───────────────────────────────────────────────────────────


def _props_path() -> str:
    """Datos que sirve la web: los locales si existen, si no la demo."""
    return build_data.LOCAL_OUT if os.path.exists(build_data.LOCAL_OUT) else build_data.PUBLIC_OUT


def _load_props() -> list[dict]:
    with open(_props_path(), encoding="utf-8") as f:
        text = f.read()
    payload = text.split("window.SOLAR_PROPERTIES = ", 1)[1]
    return json.loads(payload.strip().rstrip(";"))


def _csv_extras(pid: str) -> dict:
    """Descripción/RC/fotos del anuncio, buscadas en los CSV de ``--csv``."""
    for path in EXTRA_CSVS:
        try:
            with open(path, encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    row = {(k or "").strip().lower(): (v or "") for k, v in row.items()}
                    if str(row.get("id", "")).strip() != pid:
                        continue
                    fotos = row.get("fotos", "")
                    return {
                        "description": row.get("descripcion", "").strip(),
                        "ref_catastral": row.get("ref_catastral", "").strip(),
                        "images": [u for u in re.split(r"[;|]", fotos) if u.strip()],
                    }
        except OSError as e:
            log.warning("CSV %s: %s", path, e)
    return {"description": "", "ref_catastral": "", "images": []}


def _load_overrides() -> dict:
    if os.path.exists(OVERRIDES):
        with open(OVERRIDES, encoding="utf-8") as f:
            return json.load(f)
    return {}


def _save_override(pid: str, data: dict) -> None:
    with _LOCK:
        ov = _load_overrides()
        ov[pid] = data
        with open(OVERRIDES, "w", encoding="utf-8") as f:
            json.dump(ov, f, ensure_ascii=False, indent=1)


# ── Geolocalización + re-evaluación ─────────────────────────────────


def _find_better_coords(prop: dict, extras: dict) -> dict:
    """Devuelve {ok, lat, lon, source, level, moved_km} o {ok: False, message}."""
    lat0, lon0 = prop["lat"], prop["lon"]
    parcel = Parcel(
        id=prop["id"],
        title=prop["title"],
        lat=lat0,
        lon=lon0,
        municipality=prop.get("municipality", ""),
        url=prop.get("url", ""),
        source=prop.get("source", ""),
    )
    has_listing_data = bool(extras["description"] or extras["ref_catastral"] or extras["images"])

    # 1) Catastro / OCR (exacto) — solo si el anuncio aporta algo que leer.
    if has_listing_data:
        loc = geolocate_listing(
            parcel,
            CFG,
            description=extras["description"],
            ref_catastral=extras["ref_catastral"],
            images=extras["images"] or None,
        )
        if loc.get("ok"):
            moved = loc.get("moved_km")
            if moved is None:
                moved = haversine_km(lat0, lon0, loc["lat"], loc["lon"])
            return {
                "ok": True,
                "lat": loc["lat"],
                "lon": loc["lon"],
                "source": loc.get("source", "Catastro"),
                "level": "catastro",
                "moved_km": round(moved, 2),
            }

    # 2) Paraje del título + descripción vía Nominatim/OSM (aproximado, gratis).
    lat, lon, level = geocode(
        CFG, prop["title"], prop.get("municipality", ""), extras.get("description", "")
    )
    if lat is not None and level == "paraje":
        moved = haversine_km(lat0, lon0, lat, lon)
        # Tope de seguridad: un paraje a >18 km del punto original casi seguro
        # es un homónimo en otro sitio. Mejor quedarse con la coordenada
        # aproximada que mover el marcador a un error.
        if moved > 18.0:
            log.info("Paraje de %s descartado: %.1f km es demasiado lejos", prop["id"], moved)
        elif moved >= 0.15:
            return {
                "ok": True,
                "lat": lat,
                "lon": lon,
                "source": "paraje del anuncio (OSM/Nominatim)",
                "level": "paraje",
                "moved_km": round(moved, 2),
            }

    detail = (
        "la descripción y las fotos del anuncio no contienen una "
        "referencia catastral ni un polígono/parcela utilizables"
        if has_listing_data
        else "no hay referencia catastral, descripción ni fotos del anuncio (pásalas con --csv)"
    )
    return {
        "ok": False,
        "message": f"No se pudo mejorar la ubicación: {detail}, y tampoco se encontró "
        "un paraje geocodificable. La coordenada sigue siendo aproximada.",
    }


def _reevaluate(prop: dict, lat: float, lon: float, level: str) -> dict:
    """Evalúa de nuevo la parcela en la coordenada nueva (mismo motor que la
    CLI) y devuelve los campos de la ficha en formato de la webapp."""
    parcel = Parcel(
        id=prop["id"],
        title=prop["title"],
        lat=lat,
        lon=lon,
        size_m2=prop.get("size_m2"),
        price_eur=prop.get("price_eur"),
        municipality=prop.get("municipality", ""),
        url=prop.get("url", ""),
        source=prop.get("source", ""),
        coord_precision=PRECISION_EXACT if level == "catastro" else "",
    )
    web = build_data.to_property(evaluate_parcel(parcel, CFG).to_dict())
    return {
        k: web[k]
        for k in ("criteria", "score", "verdict", "slope_pct", "grid_km", "grid_sub", "grid_kv")
    }


def geolocate_property(pid: str) -> dict:
    props = _load_props()
    prop = next((p for p in props if p["id"] == pid), None)
    if not prop:
        return {"ok": False, "message": f"Parcela {pid} no encontrada."}

    found = _find_better_coords(prop, _csv_extras(pid))
    if not found.get("ok"):
        return {"ok": False, "message": found["message"]}

    old_score, old_verdict = prop.get("score"), prop.get("verdict")
    changes = _reevaluate(prop, found["lat"], found["lon"], found["level"])
    note = (
        f"📍 Coordenadas afinadas por {found['source']}: marcador movido "
        f"{found['moved_km']:.1f} km. Parcela re-evaluada en el punto nuevo "
        f"(antes: {old_verdict} {old_score}/100)."
    )
    override = {
        "lat": round(found["lat"], 6),
        "lon": round(found["lon"], 6),
        "old_lat": prop["lat"],
        "old_lon": prop["lon"],
        "level": found["level"],
        "source": found["source"],
        "moved_km": found["moved_km"],
        "note": note,
        **changes,
    }

    prop.update(
        {
            k: v
            for k, v in override.items()
            if k
            in (
                "lat",
                "lon",
                "criteria",
                "score",
                "verdict",
                "slope_pct",
                "grid_km",
                "grid_sub",
                "grid_kv",
            )
        }
    )
    prop["refined"] = found["level"]
    prop["moved_km"] = found["moved_km"]
    prop["notes"] = [note] + [n for n in prop.get("notes", []) if not n.startswith("📍")]
    if found["level"] == "catastro":
        prop["precision"], prop["precision_label"] = (
            "verificada",
            "Verificada (Catastro, parcela real)",
        )
    else:
        prop["precision"], prop["precision_label"] = ("mejorada", "Mejorada (paraje del anuncio)")

    # Solo se persiste sobre datos locales: la demo versionada no se toca.
    if _props_path() == build_data.LOCAL_OUT:
        _save_override(pid, override)
        _write_local_props(props)  # sobrevive a un F5 sin regenerar nada
        log.info("Ubicación de %s guardada (geo_overrides.json)", pid)
    return {"ok": True, "prop": prop, "message": note}


def _write_local_props(props: list[dict]) -> None:
    with _LOCK, open(build_data.LOCAL_OUT, "w", encoding="utf-8") as f:
        f.write('window.SOLAR_DATASET = "local";\n')
        f.write("window.SOLAR_PROPERTIES = ")
        json.dump(props, f, ensure_ascii=False, separators=(",", ":"))
        f.write(";\n")


# ── HTTP ────────────────────────────────────────────────────────────


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=HERE, **kw)

    def end_headers(self):
        # Datos regenerados a menudo: que el navegador revalide siempre.
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def log_message(self, fmt, *args):  # menos ruido
        log.debug("%s " + fmt, self.address_string(), *args)

    def _json(self, code: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/health":
            return self._json(200, {"ok": True, "agent": "solar-land-agent"})
        if self.path == "/data/properties.local.js" and not os.path.exists(build_data.LOCAL_OUT):
            # Sin datos propios: JS vacío (evita un 404 en la consola).
            body = b"// Sin datos locales: se muestra la demo.\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return None
        return super().do_GET()

    def _same_origin_json(self) -> bool:
        """Solo acepta JSON enviado por la propia webapp.

        Un formulario o un fetch «simple» desde otra web no puede enviar
        ``application/json`` sin preflight CORS (que este servidor no
        responde), y si llega cabecera Origin debe ser la de localhost.
        """
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "")
        allowed = {
            f"http://{host}",
            f"http://localhost:{self.server.server_port}",
            f"http://127.0.0.1:{self.server.server_port}",
        }
        return ctype == "application/json" and (origin is None or origin in allowed)

    def do_POST(self):
        if self.path != "/api/geolocate":
            return self._json(404, {"ok": False, "message": "Ruta desconocida"})
        if not self._same_origin_json():
            return self._json(403, {"ok": False, "message": "Origen no permitido"})
        try:
            n = int(self.headers.get("Content-Length", 0))
            if n > 10_000:
                return self._json(413, {"ok": False, "message": "Petición demasiado grande"})
            data = json.loads(self.rfile.read(n) or b"{}")
            pid = str(data.get("id", "")).strip()
            if not pid:
                return self._json(400, {"ok": False, "message": "Falta el id"})
            log.info("Geolocalizando parcela %s…", pid)
            return self._json(200, geolocate_property(pid))
        except Exception as e:  # noqa: BLE001
            log.exception("geolocate falló")
            return self._json(500, {"ok": False, "message": f"Error interno: {e}"})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Webapp + agente geolocalizador (local).")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument(
        "--csv",
        nargs="*",
        default=[],
        help="CSV de entrada con descripcion/ref_catastral/fotos, para "
        "que «Afinar ubicación» pueda consultar el Catastro.",
    )
    args = ap.parse_args(argv)
    EXTRA_CSVS.extend(args.csv)

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(
        f"Webapp + agente geolocalizador en http://localhost:{args.port} "
        f"(datos: {os.path.relpath(_props_path(), ROOT)})"
    )
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
