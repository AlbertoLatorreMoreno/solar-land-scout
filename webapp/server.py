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
import time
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
)
from solar_agent.sources.manual import load_csv  # noqa: E402
from solar_agent.verification import verify_result  # noqa: E402

log = logging.getLogger("webapp.server")
DEFAULT_PORT = 8123
OVERRIDES = os.path.join(HERE, "data", "geo_overrides.json")
_LOCK = threading.Lock()  # leer, cambiar y escribir los datos locales va siempre dentro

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
    props = json.loads(payload.strip().rstrip(";"))
    for prop in props:  # lo que verificó una versión anterior no es firme
        build_data.flag_unchecked(prop)
    return props


def _read_csvs() -> tuple[list[Parcel], list[str]]:
    """Los anuncios de los CSV de ``--csv`` y un aviso por cada uno que no se puede leer."""
    ads, problems = [], []
    for path in EXTRA_CSVS:
        try:
            ads += load_csv(path)
        except (OSError, ValueError, csv.Error) as e:
            log.warning("CSV %s: %s", path, e)
            why = str(e).rstrip(".")
            if isinstance(e, FileNotFoundError):
                why = "no existe"
            elif isinstance(e, UnicodeDecodeError):
                why = "no está en UTF-8 (en Excel, guárdalo como «CSV UTF-8»)"
            problems.append(f"No se ha podido leer {os.path.basename(path)}: {why}.")
    return ads, problems


def _only_by_title(p: Parcel, pid: str) -> bool:
    """¿Hace falta el título para saber si ``p`` es el anuncio ``pid`` del mapa?

    ``manual-N`` es solo el número de fila, y ``id@fichero`` lo pone ``build_data`` cuando
    dos ficheros repiten identificador: ninguno de los dos dice por sí solo cuál es.
    """
    return p.id != pid or bool(re.fullmatch(r"manual-\d+", pid))


def _is_ad(p: Parcel, pid: str, title: str) -> bool:
    """¿Es ``p``, leído de un CSV, el anuncio ``pid`` del mapa?"""
    if _only_by_title(p, pid) and p.title != title:
        return False
    return p.id == pid or pid.startswith(f"{p.id}@")


def _csv_extras(pid: str, title: str = "", ads: list[Parcel] | None = None) -> dict:
    """Descripción, RC, punto, fotos y planos del anuncio, de los CSV de ``--csv``.

    ``missing`` dice qué falta y cómo darlo, si no hay descripción.
    """
    ads = _read_csvs()[0] if ads is None else ads
    found = [p for p in ads if _is_ad(p, pid, title)]
    # Antes el identificador entero que sin «@fichero» y, si se repite, el del mismo título.
    found.sort(key=lambda p: (p.id != pid, p.title != title))
    ad = found[0] if found else None
    # Con el mismo título y otra dirección no se sabe cuál es: mejor ninguno que el de otra finca.
    several = bool(ad) and _only_by_title(ad, pid)
    several = several and len({p.url or (p.lat, p.lon) for p in found}) > 1
    if several:
        ad = None
    if not EXTRA_CSVS:
        missing = "arranca el servidor con --csv y el CSV del anuncio, con la columna «descripcion»"
    elif several:
        missing = (
            "en los CSV de --csv hay varios anuncios con ese título y sin identificador propio. "
            "Arranca el servidor solo con el CSV de este"
        )
    elif not ad:
        missing = (
            "no está en los CSV de --csv. Hace falta el suyo, con el mismo identificador (o el "
            "mismo título, si no tiene), lat, lon y la columna «descripcion»"
        )
    else:
        missing = "" if ad.description else "su columna «descripcion» está vacía en el CSV de --csv"
    return {
        "description": ad.description if ad else "",
        "ref_catastral": ad.ref_catastral if ad else "",
        "images": ad.images if ad else [],
        "plans": ad.plans if ad else [],
        "point": (ad.lat, ad.lon) if ad else None,
        "point_kind": ad.point_kind if ad else "",
        "missing": f"Falta el texto del anuncio: {missing}." if missing else "",
    }


def _csv_twins(parcel: Parcel, ads: list[Parcel]) -> list[Parcel]:
    """Otros anuncios de la misma finca en los CSV de ``--csv``."""
    out: dict[tuple[str, str], Parcel] = {}
    for p in ads:
        if not _is_ad(p, parcel.id, parcel.title) and same_land(parcel, p):
            out.setdefault((p.id, p.title), p)
    return list(out.values())


def _write_atomic(path: str, text: str) -> None:
    """Escribe en un temporal y lo renombra: el fichero nunca queda a medias."""
    tmp = f"{path}.tmp_raw.json"  # lleva datos privados: .gitignore ya cubre «*_raw.json»
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        for wait in (0.05, 0.1, 0.2, 0.4, 0.8, 1.6):
            try:
                return os.replace(tmp, path)
            except PermissionError:  # Windows no deja mientras alguien lo está leyendo
                time.sleep(wait)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _load_overrides() -> dict:
    if os.path.exists(OVERRIDES):
        with open(OVERRIDES, encoding="utf-8") as f:
            return json.load(f)
    return {}


def _save_override(pid: str, data: dict, ad: dict | None = None) -> None:
    """Se llama con ``_LOCK`` cogido, como ``_write_local_props``.

    ``ad`` dice de qué anuncio es: ``manual-1`` es la primera fila de cualquier CSV.
    """
    ov = _load_overrides()
    ov[build_data.override_key(pid, ad, ov)] = data | ({"ad": ad} if ad else {})
    _write_atomic(OVERRIDES, json.dumps(ov, ensure_ascii=False, indent=1))


# ── Verificación de la ubicación ────────────────────────────────────


def _parcel_from_prop(prop: dict, extras: dict) -> Parcel:
    # El punto del anuncio, no el del mapa: si la finca ya se movió a una parcela,
    # usar ese sería darle la razón a la verificación anterior.
    lat, lon = extras["point"] if extras["point_kind"] else (prop["lat"], prop["lon"])
    # Lo mismo con la superficie: una vez verificada, ``size_m2`` es la oficial.
    ver = prop.get("verification") or {}
    size = ver.get("listing_surface_m2") if ver.get("surface_checked") else prop.get("size_m2")
    if prop.get("listed_m2") is not None:
        size = prop["listed_m2"] or None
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
        doubt=prop.get("doubt", ""),
    )


def geolocate_property(pid: str, *, ref: str = "", runner=None) -> dict:
    """Verifica la ubicación de una parcela, o aplica la que se ha elegido a mano."""
    with _LOCK:
        props = _load_props()
    prop = next((p for p in props if p["id"] == pid), None)
    if not prop:
        return {"ok": False, "message": f"Parcela {pid} no encontrada."}

    ads, problems = _read_csvs()
    extras = _csv_extras(pid, prop["title"], ads)
    parcel = _parcel_from_prop(prop, extras)
    result = ViabilityResult(
        parcel=parcel,
        overall_score=prop.get("score") or 0.0,
        verdict=prop.get("verdict", ""),
        provisional=True,
        candidate=list(prop.get("candidate") or []),
        # Lo que ya se leyó del texto y si ahora falta: sin él no habrá veredicto firme.
        verification={**(prop.get("verification") or {}), "text_unread": not parcel.description},
    )
    twins = _csv_twins(parcel, ads)
    try:
        r2 = verify_result(
            result,
            CFG,
            # Solo con el título, el agente gastaría la suscripción a ciegas.
            use_agent=AGENT["on"] and not ref and bool(parcel.description),
            runner=runner,
            chosen_ref=ref,
            twins=twins,
        )
    except AgentError as e:  # pragma: no cover  (verify_result ya lo recoge)
        return {"ok": False, "message": f"Agente no disponible: {e}"}
    if prop.get("score") is None:  # su análisis falló: antes no había nota, ni siquiera un 0
        r2.verification.pop("previous", None)
        r2.notes = [
            re.sub(r"\(con la ubicación aproximada era .*?\)", "(antes no estaba analizada)", n)
            for n in r2.notes
        ]
    unread = "".join(f" ⚠ {p}" for p in problems)
    status = r2.verification.get("status")
    if status != "verificada":
        msg = next((n for n in reversed(r2.notes) if n.startswith("📍")), "")
        msg = msg.lstrip("📍 ") or "No se pudo verificar la ubicación."
        if extras["missing"] and not ref:
            no_agent = " Sin él no se lanza el agente." if AGENT["on"] else ""
            msg = f"{extras['missing']}{no_agent} {msg}"
        return {"ok": False, "message": msg + unread, "verification": r2.verification}

    if twins:
        r2.notes.append(twins_note(parcel, twins))
    web = build_data.to_property(r2.to_dict())
    override = {k: web[k] for k in build_data.OVERRIDE_KEYS if k in web}
    title = prop["title"]
    with _LOCK:
        # Se relee: la verificación tarda minutos y mientras se ha podido guardar otra.
        props = _load_props()
        prop = next((p for p in props if p["id"] == pid and p["title"] == title), None)
        if not prop:
            return {
                "ok": False,
                "message": "Los datos del mapa han cambiado mientras se verificaba y este anuncio "
                "ya no está, así que no se ha guardado nada. Recarga la página.",
            }
        prop.update(override)
        override["saved_at"] = time.time()
        precision = build_data.precision_of(web, web["source"], None)
        prop["precision"], prop["precision_label"] = precision
        # Solo se persiste sobre datos locales: la demo versionada no se toca.
        if _props_path() == build_data.LOCAL_OUT:
            _save_override(pid, override, prop.get("ad"))
            _write_local_props(props)  # sobrevive a un F5 sin regenerar nada
            log.info("Ubicación de %s guardada (geo_overrides.json)", pid)
    return {"ok": True, "prop": prop, "message": web["notes"][0].lstrip("📍 ") + unread}


def _write_local_props(props: list[dict]) -> None:
    data = json.dumps(props, ensure_ascii=False, separators=(",", ":"))
    _write_atomic(
        build_data.LOCAL_OUT,
        f'window.SOLAR_DATASET = "local";\nwindow.SOLAR_PROPERTIES = {data};\n',
    )


def _flag_old_props() -> None:
    """Marca los datos locales que generó una versión anterior: el navegador los lee tal cual."""
    if not os.path.exists(build_data.LOCAL_OUT):
        return
    with _LOCK:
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
        # Que otra web no pueda cargar los datos privados como <script> y leerlos.
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        super().end_headers()

    def parse_request(self) -> bool:
        """Antes que nada, y en todos los métodos: solo se atiende al propio mapa."""
        if not super().parse_request():
            return False
        if self._own_host() and self._own_site():
            return True
        self._json(403, {"ok": False, "message": "Origen no permitido"})
        return False

    def _own_host(self) -> bool:
        """¿Preguntan por este servidor? Con DNS rebinding llega el nombre de la otra web."""
        port = self.server.server_port
        own = {f"localhost:{port}", f"127.0.0.1:{port}"}
        if port == 80:
            own |= {"localhost", "127.0.0.1"}
        hosts = self.headers.get_all("Host") or []
        return len(hosts) == 1 and hosts[0].strip().lower() in own

    def _own_site(self) -> bool:
        """¿Lo pide el propio mapa, o es alguien que abre la página en una pestaña?

        Sin ``Sec-Fetch-Site`` pasa: no es una web, o el navegador es antiguo.
        """
        if self.headers.get("Sec-Fetch-Site", "none") in ("same-origin", "none"):
            return True
        opened = (self.headers.get("Sec-Fetch-Mode"), self.headers.get("Sec-Fetch-Dest"))
        return opened == ("navigate", "document")

    def log_message(self, fmt, *args):  # menos ruido
        log.debug("%s " + fmt, self.address_string(), *args)

    def _json(self, code: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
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
        help="No lanzar el agente (Claude Code): solo la ficha de pruebas y la cascada.",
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
