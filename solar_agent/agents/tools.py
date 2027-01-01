"""Herramientas del verificador de ubicación, instrumentadas.

Las mismas funciones sirven a la cascada determinista (``rules+catastro``) y, a
través del servidor MCP local (:mod:`solar_agent.agents.mcp_server`), al agente
de Claude Code. Fuentes permitidas: **Catastro**, **topónimos** (OpenStreetMap)
y **fotos del anuncio**. La ortofoto solo la ven las miradas de
:mod:`solar_agent.agents.aerial`, en láminas que prepara el código.

Cada llamada queda registrada en ``Toolbox.calls`` con su latencia (y, si se
indica un fichero, también en disco, para que el pipeline y el benchmark
cuenten las llamadas que hizo el agente). Las respuestas de los servicios
públicos se cachean en disco (``geo/cache.py``): en una segunda ejecución todos
los sistemas ven exactamente las mismas respuestas.
"""

from __future__ import annotations

import io
import json
import logging
import re
import time
from pathlib import Path

from ..geo.catastro_local import has_cat, local_parcel, local_ref
from ..geo.geocode import nominatim_candidates
from ..geo.geolocate import (
    WFS_MAX_RADIUS_M,
    cadastral_ref_details,
    cadastral_ref_to_coords,
    normalize_ref,
    parcels_in_box,
    parcels_near,
    poligono_parcela_to_ref,
    service_failures,
    wrong_control,
)
from ..geo.plan_shape import load_image

log = logging.getLogger(__name__)

_RUSTIC = re.compile(r"^\d{5}[A-Z]\d{8}$")  # rústica: municipio + sector + polígono + parcela
_ACCENTS = str.maketrans("ÁÉÍÓÚÜÑáéíóúüñ", "AEIOUUNaeiouun")


def plain_upper(s: str) -> str:
    return (s or "").translate(_ACCENTS).upper().strip()


NO_ANSWER = (
    "el Catastro no contesta ahora (caída o límite de peticiones por hora); "
    "esto NO significa que la parcela no exista"
)


class Toolbox:
    """Fachada sobre los servicios públicos, con registro de cada llamada."""

    def __init__(self, cfg: dict, log_path: str | Path | None = None):
        self.cfg = cfg
        self.calls: list[dict] = []
        self.log_path = Path(log_path) if log_path else None

    def _record(self, tool: str, args: dict, fn):
        t0, failures = time.perf_counter(), service_failures()
        try:
            out = fn()
            ok = bool(out) and not (isinstance(out, dict) and out.get("found") is False)
            err = ""
            told = isinstance(out, dict) and out.get("error")
            if not ok and not told and service_failures() > failures:
                err = NO_ANSWER
                out = {"found": False, "error": err}
        except Exception as e:  # noqa: BLE001
            out, ok, err = {"found": False, "error": str(e)[:200]}, False, str(e)[:200]
        call = {
            "tool": tool,
            "args": args,
            "ok": ok,
            "latency_s": round(time.perf_counter() - t0, 3),
            **({"error": err} if err else {}),
        }
        self.calls.append(call)
        if self.log_path:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(call, ensure_ascii=False, default=str) + "\n")
        return out

    # ── Catastro ────────────────────────────────────────────────────

    def parcel(self, ref_catastral: str) -> dict:
        """Ficha y coordenadas de una parcela por su referencia catastral."""

        def run():
            rc = normalize_ref(ref_catastral)
            if wrong_control(ref_catastral):
                why = "las letras de control no cuadran: la referencia está mal copiada"
                return {"found": False, "ref_catastral": rc, "reason": why}
            before = service_failures()
            det = local_parcel(rc, self.cfg) if has_cat(rc, self.cfg) else None
            det = det or cadastral_ref_details(rc, self.cfg)
            if not det and service_failures() > before:
                det = local_parcel(rc, self.cfg)
            if not det:
                return {"found": False, "ref_catastral": rc, "reason": "referencia inexistente"}
            xy = det if "lat" in det else cadastral_ref_to_coords(rc, self.cfg) or {}
            return {
                "found": True,
                "ref_catastral": det["ref"],
                "clase": {"RU": "rústica", "UR": "urbana"}.get(det["cls"], det["cls"]),
                "municipio": det["municipality"],
                "provincia": det["province"],
                "uso": det["use"],
                "superficie_m2": det["surface_m2"],
                "poligono": det["poligono"],
                "parcela": det["parcela"],
                "paraje": det["paraje"],
                "cultivos": det["crops"],
                "lat": xy.get("lat"),
                "lon": xy.get("lon"),
            }

        return self._record("catastro_parcela", {"ref_catastral": ref_catastral}, run)

    def polygon_parcel(self, provincia: str, municipio: str, poligono: str, parcela: str) -> dict:
        """Referencia catastral de «polígono X, parcela Y» de un municipio."""
        args = {
            "provincia": provincia,
            "municipio": municipio,
            "poligono": poligono,
            "parcela": parcela,
        }

        def run():
            before = service_failures()
            rc = poligono_parcela_to_ref(
                plain_upper(provincia),
                plain_upper(municipio),
                str(poligono),
                str(parcela),
                self.cfg,
            )
            if not rc and service_failures() > before:
                rc = local_ref(self.cfg, provincia, municipio, poligono, parcela)
            if not rc:
                return {"found": False, "reason": "no existe esa parcela en ese municipio"}
            return {"found": True, "ref_catastral": normalize_ref(rc)}

        return self._record("catastro_poligono_parcela", args, run)

    def nearby(self, lat: float, lon: float) -> dict:
        """Parcelas catastrales junto a un punto (radio corto: decenas de metros)."""

        def run():
            items = parcels_near(float(lat), float(lon), self.cfg)
            return {"found": bool(items), "parcelas": items[:10]}

        return self._record("catastro_parcelas_cercanas", {"lat": lat, "lon": lon}, run)

    def parcels_by_area(
        self,
        lat: float,
        lon: float,
        superficie_m2: float,
        radio_m: float = 500,
        tolerancia: float = 0.25,
        max_candidatas: int = 8,
    ) -> dict:
        """Parcelas rústicas de superficie parecida a la del anuncio cerca de un punto.

        Sobre el WFS INSPIRE del Catastro: de las cientos de parcelas de la zona
        devuelve solo las pocas cuya superficie oficial está a ±``tolerancia``
        de ``superficie_m2``, ordenadas por parecido de superficie y distancia.
        """
        radio = max(50.0, min(float(radio_m), WFS_MAX_RADIUS_M))
        args = {"lat": lat, "lon": lon, "m2": superficie_m2, "radio_m": radio}

        def run():
            target = float(superficie_m2 or 0)
            if target <= 0:
                return {"found": False, "reason": "falta la superficie del anuncio"}
            items = parcels_in_box(float(lat), float(lon), radio, self.cfg)
            if items is None:
                return {"found": False, "error": "el servicio INSPIRE del Catastro no responde"}
            rustic = [i for i in items if _RUSTIC.match(i["ref"])]
            matches = []
            for i in rustic:
                diff = (i["area_m2"] - target) / target
                if abs(diff) <= tolerancia:
                    matches.append({**i, "diferencia_superficie_pct": round(100 * diff, 1)})
            matches.sort(key=lambda m: (abs(m["diferencia_superficie_pct"]), m["distance_m"]))
            return {
                "found": bool(matches),
                "radio_m": radio,
                "parcelas_en_la_zona": len(items),
                "rusticas": len(rustic),
                "con_superficie_parecida": len(matches),
                "candidatas": [
                    {
                        "ref_catastral": m["ref"],
                        "superficie_m2": m["area_m2"],
                        "diferencia_superficie_pct": m["diferencia_superficie_pct"],
                        "distancia_m": m["distance_m"],
                        "lat": round(m["lat"], 6),
                        "lon": round(m["lon"], 6),
                    }
                    for m in matches[:max_candidatas]
                ],
            }

        return self._record("catastro_parcelas_por_superficie", args, run)

    # ── Topónimos ───────────────────────────────────────────────────

    def toponym(self, nombre: str, municipio: str, provincia: str) -> dict:
        """Candidatos para un paraje o topónimo dentro de un municipio (OSM)."""
        args = {"nombre": nombre, "municipio": municipio, "provincia": provincia}

        def run():
            q = ", ".join(x for x in (nombre, municipio, provincia, "España") if x)
            items = nominatim_candidates(self.cfg, q)
            if not items:
                return {"found": False, "reason": "topónimo no encontrado en OpenStreetMap"}
            return {"found": True, "candidatos": items}

        return self._record("buscar_toponimo", args, run)

    def official_names(self, municipio: str, provincia: str, buscar: str) -> dict:
        """Nombres del Catastro en el municipio (parajes, caminos, arroyos) parecidos a uno."""
        from .clues import municipality_names, similar_names

        def run():
            names = municipality_names(self.cfg, municipio, provincia)
            if not names:
                return {"found": False, "reason": "sin nombres oficiales de ese municipio"}
            hits = similar_names(names, buscar, limit=15)
            return {"found": bool(hits), "nombres": hits}

        args = {"municipio": municipio, "provincia": provincia, "buscar": buscar}
        return self._record("nombres_oficiales", args, run)

    # ── Fotos del anuncio ───────────────────────────────────────────

    def photos(self, sources: list[str], plans: list[str] = ()) -> list[tuple[bytes, str]]:
        """Descarga (o lee) los planos y fotos del anuncio y los reduce de tamaño.

        Los planos van primero y a más tamaño: los portales los ponen al final de
        la galería y llevan números de parcela pequeños. Si hay alguno no se
        enseñan fotos, que son paisajes y gastan contexto.

        Devuelve ``[(bytes, formato)]``; el servidor MCP las convierte en
        imágenes que el agente ve. Se limitan en número y en lado mayor para no
        gastar contexto.
        """
        vcfg = self.cfg.get("verifier", {})
        n = int(vcfg.get("max_photos", 4))
        edge = int(vcfg.get("photo_max_edge_px", 1024))
        shown = [(src, edge) for src in sources[:n]]
        if plans:
            big = int(vcfg.get("plan_max_edge_px", 1600))
            shown = [(src, big) for src in plans[: int(vcfg.get("max_plans", 3))]]
        out: list[tuple[bytes, str]] = []

        def run():
            for src, size in shown:
                try:
                    data, fmt = load_image(src, self.cfg)
                    out.append(_downscale(data, fmt, size))
                except Exception as e:  # noqa: BLE001
                    log.debug("Foto %s no disponible: %s", src, e)
            return {"found": bool(out), "fotos": len(out)}

        self._record("fotos_anuncio", {"fotos": len(sources), "planos": len(plans)}, run)
        return out

    # ── Validación y repuntuación (deterministas) ───────────────────

    def validate(self, ref_catastral: str, municipio: str, superficie_m2: float | None) -> dict:
        """La misma validación que aplica el pipeline a la respuesta del agente."""
        from ..verification import validate_location

        args = {"ref_catastral": ref_catastral, "municipio": municipio, "m2": superficie_m2}
        return self._record(
            "validar_ubicacion",
            args,
            lambda: validate_location(
                ref_catastral, municipality=municipio, surface_m2=superficie_m2, cfg=self.cfg
            ),
        )

    def rescore(self, lat: float, lon: float, superficie_m2: float | None) -> dict:
        """Puntúa con el motor determinista en unas coordenadas (como exactas)."""
        from ..models import PRECISION_EXACT, Parcel
        from ..scoring import evaluate_parcel

        def run():
            p = Parcel(
                id="repuntuar",
                title="punto propuesto",
                lat=float(lat),
                lon=float(lon),
                size_m2=superficie_m2,
                coord_precision=PRECISION_EXACT,
            )
            r = evaluate_parcel(p, self.cfg)
            return {
                "found": True,
                "veredicto": r.verdict,
                "puntuacion": r.overall_score,
                "criterios": {c.name: {"puntos": c.score, "detalle": c.detail} for c in r.criteria},
                "avisos": r.notes,
            }

        args = {"lat": lat, "lon": lon, "m2": superficie_m2}
        return self._record("repuntuar", args, run)


def _downscale(data: bytes, fmt: str, max_edge: int) -> tuple[bytes, str]:
    """Reduce la imagen a ``max_edge`` px de lado mayor (si hay Pillow)."""
    try:
        from PIL import Image  # type: ignore
    except ImportError:
        return data, fmt
    try:
        img = Image.open(io.BytesIO(data))
        if max(img.size) <= max_edge:
            return data, fmt
        img.thumbnail((max_edge, max_edge))
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=80, optimize=True)
        return buf.getvalue(), "jpeg"
    except Exception as e:  # noqa: BLE001
        log.debug("Sin reescalado: %s", e)
        return data, fmt
