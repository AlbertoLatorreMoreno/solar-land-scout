"""Servidor local de la webapp con el verificador de ubicación integrado.

Sirve la webapp estática (igual que ``python -m http.server``) y añade:

  GET  /api/health          → {"ok": true, "agent": …}  (el frontend muestra el botón)
  POST /api/geolocate {id}  → busca la parcela real, la valida y re-evalúa la ficha.

El botón «🛰 Verificar ubicación» usa el mismo flujo que ``solar-agent
--verificar`` (``solar_agent/verification.py``):

  1. Ficha de pruebas y, si no basta, cascada determinista: lo que dice el
     anuncio (``--csv`` con descripción, RC, fotos o planos) frente al Catastro.
  2. Si no basta, el agente verificador: Claude Code con tu suscripción y las
     herramientas del servidor MCP local (sin API de pago). Se desactiva con
     ``--sin-agente`` o si ``claude`` no está instalado.
  3. Validación determinista (la referencia existe, municipio coherente,
     superficie ±25 %) y re-evaluación con el motor de la CLI en la parcela real.

Si se verifica, se guarda en ``data/geo_overrides.json`` (git-ignored), que
``build_data.py`` aplica a los datos locales (``properties.local.js``). La
demo pública no se modifica. Si no se encuentra la parcela, la ficha sigue
con veredicto provisional.

Uso:  python webapp/server.py [--port 8123] [--csv mis_terrenos.csv ...] [--sin-agente]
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

from solar_agent.agents import AgentError  # noqa: E402
from solar_agent.agents.verifier import find_claude  # noqa: E402
from solar_agent.config import load_config  # noqa: E402
from solar_agent.duplicates import same_land, twins_note  # noqa: E402
from solar_agent.models import (  # noqa: E402
    PRECISION_APPROX,
    Parcel,
    ViabilityResult,
    normalize_point,
)
from solar_agent.sources.manual import load_csv  # noqa: E402
from solar_agent.verification import verify_result  # noqa: E402

log = logging.getLogger("webapp.server")
DEFAULT_PORT = 8123
OVERRIDES = os.path.join(HERE, "data", "geo_overrides.json")
_LOCK = threading.Lock()

CFG = load_config()
EXTRA_CSVS: list[str] = []  # CSV de entrada con descripción/RC/fotos (--csv)
AGENT = {"on": False}  # ¿se puede lanzar el agente (claude -p)?


# ── Datos ───────────────────────────────────────────────────────────


def _props_path() -> str:
    """Datos que sirve la web: los locales si existen, si no la demo."""
    return build_data.LOCAL_OUT if os.path.exists(build_data.LOCAL_OUT) else build_data.PUBLIC_OUT


def _load_props() -> list[dict]:
    with open(_props_path(), encoding="utf-8") as f:
        text = f.read()
    payload = text.split("window.SOLAR_PROPERTIES = ", 1)[1]
    return json.loads(payload.strip().rstrip(";"))


def _csv_point(row: dict) -> tuple[float, float] | None:
    try:
        return float(row.get("lat", "")), float(row.get("lon", ""))
    except ValueError:
        return None


def _csv_extras(pid: str) -> dict:
    """Descripción, RC, punto, fotos y planos del anuncio, de los CSV de ``--csv``."""
    for path in EXTRA_CSVS:
        try:
            with open(path, encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    row = {(k or "").strip().lower(): (v or "") for k, v in row.items()}
                    if str(row.get("id", "")).strip() != pid:
                        continue
                    fotos, planos = row.get("fotos", ""), row.get("planos", "")
                    point = _csv_point(row)
                    return {
                        "description": row.get("descripcion", "").strip(),
                        "ref_catastral": row.get("ref_catastral", "").strip(),
                        "images": [u for u in re.split(r"[;|]", fotos) if u.strip()],
                        "plans": [u for u in re.split(r"[;|]", planos) if u.strip()],
                        "point": point,
                        "point_kind": normalize_point(row.get("punto")) if point else "",
                    }
        except OSError as e:
            log.warning("CSV %s: %s", path, e)
    return {
        "description": "",
        "ref_catastral": "",
        "images": [],
        "plans": [],
        "point": None,
        "point_kind": "",
    }


def _csv_twins(parcel: Parcel) -> list[Parcel]:
    """Otros anuncios de la misma finca en los CSV de ``--csv``."""
    out: dict[str, Parcel] = {}
    for path in EXTRA_CSVS:
        try:
            for p in load_csv(path):
                if p.id != parcel.id and same_land(parcel, p):
                    out.setdefault(p.id, p)
        except (OSError, ValueError) as e:
            log.warning("CSV %s: %s", path, e)
    return list(out.values())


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


# ── Verificación de la ubicación ────────────────────────────────────


def _parcel_from_prop(prop: dict, extras: dict) -> Parcel:
    # El punto del anuncio, no el del mapa: si la finca ya se movió a una parcela,
    # usar ese sería darle la razón a la verificación anterior.
    lat, lon = extras["point"] if extras["point_kind"] else (prop["lat"], prop["lon"])
    # Lo mismo con la superficie: una vez verificada, ``size_m2`` es la oficial.
    ver = prop.get("verification") or {}
    size = ver.get("listing_surface_m2") if ver.get("surface_checked") else prop.get("size_m2")
    return Parcel(
        id=prop["id"],
        title=prop["title"],
        lat=lat,
        lon=lon,
        size_m2=size,
        price_eur=prop.get("price_eur"),
        municipality=prop.get("municipality", ""),
        province=prop.get("province", ""),
        url=prop.get("url", ""),
        source=prop.get("source", ""),
        description=extras["description"],
        ref_catastral=extras["ref_catastral"],
        images=extras["images"],
        plans=extras["plans"],
        point_kind=extras["point_kind"],
        coord_precision=PRECISION_APPROX,
    )


def geolocate_property(pid: str, *, ref: str = "", runner=None) -> dict:
    """Verifica la ubicación de una parcela, o aplica la que se ha elegido a mano."""
    props = _load_props()
    prop = next((p for p in props if p["id"] == pid), None)
    if not prop:
        return {"ok": False, "message": f"Parcela {pid} no encontrada."}

    parcel = _parcel_from_prop(prop, _csv_extras(pid))
    result = ViabilityResult(
        parcel=parcel,
        overall_score=prop.get("score") or 0.0,
        verdict=prop.get("verdict", ""),
        provisional=True,
        candidate=list(prop.get("candidate") or []),
        # Lo que ya se leyó del texto y si ahora falta: sin él no habrá veredicto firme.
        verification={**(prop.get("verification") or {}), "text_unread": not parcel.description},
    )
    twins = _csv_twins(parcel)
    try:
        r2 = verify_result(
            result,
            CFG,
            use_agent=AGENT["on"] and not ref,
            runner=runner,
            chosen_ref=ref,
            twins=twins,
        )
    except AgentError as e:  # pragma: no cover  (verify_result ya lo recoge)
        return {"ok": False, "message": f"Agente no disponible: {e}"}
    status = r2.verification.get("status")
    if status != "verificada":
        msg = next((n for n in reversed(r2.notes) if n.startswith("📍")), "")
        return {
            "ok": False,
            "message": msg.lstrip("📍 ") or "No se pudo verificar la ubicación.",
            "verification": r2.verification,
        }

    if twins:
        r2.notes.append(twins_note(parcel, twins))
    web = build_data.to_property(r2.to_dict())
    override = {k: web[k] for k in build_data.OVERRIDE_KEYS if k in web}
    prop.update(override)
    prop["precision"], prop["precision_label"] = build_data.precision_of(web, web["source"], None)
    # Solo se persiste sobre datos locales: la demo versionada no se toca.
    if _props_path() == build_data.LOCAL_OUT:
        _save_override(pid, override)
        _write_local_props(props)  # sobrevive a un F5 sin regenerar nada
        log.info("Ubicación de %s guardada (geo_overrides.json)", pid)
    return {"ok": True, "prop": prop, "message": web["notes"][0].lstrip("📍 ")}


def _write_local_props(props: list[dict]) -> None:
    with _LOCK, open(build_data.LOCAL_OUT, "w", encoding="utf-8") as f:
        f.write('window.SOLAR_DATASET = "local";\n')
        f.write("window.SOLAR_PROPERTIES = ")
        json.dump(props, f, ensure_ascii=False, separators=(",", ":"))
        f.write(";\n")


def _flag_old_props() -> None:
    """Marca los datos locales que generó una versión anterior: el navegador los lee tal cual."""
    if not os.path.exists(build_data.LOCAL_OUT):
        return
    try:
        props = _load_props()
    except (OSError, ValueError, IndexError) as e:
        log.warning("No se han podido revisar los datos locales: %s", e)
        return
    if sum(map(build_data.flag_unchecked, props)):
        _write_local_props(props)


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
            return self._json(200, {"ok": True, "agent": AGENT["on"]})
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
            ref = str(data.get("ref", "")).strip().upper()
            if ref and not re.fullmatch(r"[0-9A-Z]{14}", ref):
                return self._json(400, {"ok": False, "message": "Referencia no válida"})
            log.info("Verificando la ubicación de %s%s…", pid, f" en {ref}" if ref else "")
            return self._json(200, geolocate_property(pid, ref=ref))
        except Exception as e:  # noqa: BLE001
            log.exception("geolocate falló")
            return self._json(500, {"ok": False, "message": f"Error interno: {e}"})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Webapp + verificador de ubicación (local).")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument(
        "--csv",
        nargs="*",
        default=[],
        help="CSV de entrada con descripcion/ref_catastral/fotos, para "
        "que «Verificar ubicación» tenga el texto y las fotos del anuncio.",
    )
    ap.add_argument(
        "--sin-agente",
        action="store_true",
        help="No lanzar el agente (Claude Code): solo la cascada determinista.",
    )
    args = ap.parse_args(argv)
    EXTRA_CSVS.extend(args.csv)
    if not args.sin_agente:
        try:
            find_claude(CFG)
            AGENT["on"] = True
        except AgentError as e:
            log.warning("Agente desactivado: %s", e)

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    _flag_old_props()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(
        f"Webapp + verificador de ubicación en http://localhost:{args.port} "
        f"(datos: {os.path.relpath(_props_path(), ROOT)}; "
        f"agente: {'sí' if AGENT['on'] else 'no'})"
    )
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
