"""Geolocalización de la parcela a partir del anuncio (Catastro OVC).

Los portales inmobiliarios no suelen publicar la coordenada exacta del
terreno: el anuncio se geocodifica al municipio/paraje (impreciso justo para los dos criterios que
más dependen del punto exacto — pendiente y distancia a red). Este módulo
intenta obtener la coordenada REAL de la parcela a partir del anuncio:

  1. Referencia catastral (14/20 car.) hallada en la descripción → Catastro CPMRC
  2. "Polígono X Parcela Y" + municipio                          → Catastro DNPPP → CPMRC
  3. Pista visual (RC o coordenadas) extraída de una foto/plano durante la
     adquisición, o vía OCR opcional de las imágenes.

Si no logra acercarse, devuelve las coordenadas aproximadas del anuncio con
``confidence="none"`` y un mensaje. Los servicios del Catastro son gratuitos y
no requieren clave.

Como módulo: ``geolocate_listing(...)``.
Como CLI:    ``python -m solar_agent.geo.geolocate --municipio Alora --desc-file ficha.txt``
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import unicodedata
import xml.etree.ElementTree as ET

from . import cache as _cache
from . import get_session, haversine_km, http_get

log = logging.getLogger(__name__)

# Servicios OVC del Catastro (REST sobre HTTP, sin clave). Sobrescribibles en
# config.yaml › apis. Devuelven XML en el namespace http://www.catastro.meh.es/
_DEF_CPMRC = (
    "http://ovc.catastro.meh.es/ovcservweb/OVCSWLocalizacionRC/OVCCoordenadas.asmx/Consulta_CPMRC"
)
_DEF_DNPPP = (
    "http://ovc.catastro.meh.es/ovcservweb/OVCSWLocalizacionRC/OVCCallejero.asmx/Consulta_DNPPP"
)

# Referencia catastral RÚSTICA: 5 díg (prov+muni) + sector(A-Z) + 8 díg = 14;
# la variante de 20 añade cargo(4)+control(2). Patrón estricto → pocos falsos
# positivos en texto libre.
_RC_RE = re.compile(r"\b(\d{5}[A-Z]\d{8}(?:[0-9A-Z]{6})?)\b")
# La misma RC partida en sus dos mitades de 7 (pc1 pc2), como suele pegarse.
_RC_SPLIT_RE = re.compile(r"\b(\d{5}[A-Z]\d)\s+(\d{7})\b")
# "Polígono 22 Parcela 223" en cualquiera de los dos órdenes.
_POLPAR_RE = re.compile(
    r"pol[ií]g(?:ono)?\.?\s*(?:n[ºo.]?\s*)?(\d{1,3})\D{0,25}?parc(?:ela)?\.?\s*(?:n[ºo.]?\s*)?(\d{1,5})",
    re.I,
)
_PARPOL_RE = re.compile(
    r"parc(?:ela)?\.?\s*(?:n[ºo.]?\s*)?(\d{1,5})\D{0,25}?pol[ií]g(?:ono)?\.?\s*(?:n[ºo.]?\s*)?(\d{1,3})",
    re.I,
)
# Pares de coordenadas decimales (p.ej. un mapa con "36.8694, -4.7440").
_LATLON_RE = re.compile(r"(-?\d{1,2}[.,]\d{3,7})\s*[,; ]\s*(-?\d{1,2}[.,]\d{3,7})")


# ── Utilidades de texto ──────────────────────────────────────────


def _deaccent_upper(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.upper().strip()


def parse_cadastral_refs(text: str) -> list[str]:
    """Extrae referencias catastrales (normalizadas a 14 car.) del texto."""
    if not text:
        return []
    up = text.upper()
    out: list[str] = []
    for m in _RC_RE.finditer(up):
        rc = m.group(1)[:14]  # CPMRC usa la referencia de parcela (14)
        if rc not in out:
            out.append(rc)
    for m in _RC_SPLIT_RE.finditer(up):  # "29012A0 2200223" → "29012A02200223"
        rc = (m.group(1) + m.group(2))[:14]
        if rc not in out:
            out.append(rc)
    return out


def parse_poligono_parcela(text: str) -> list[tuple[str, str]]:
    """Extrae pares (polígono, parcela) del texto, en ambos órdenes."""
    if not text:
        return []
    pairs: list[tuple[str, str]] = []
    for m in _POLPAR_RE.finditer(text):
        pairs.append((m.group(1), m.group(2)))
    for m in _PARPOL_RE.finditer(text):
        pairs.append((m.group(2), m.group(1)))  # (pol, par)
    # dedupe conservando orden
    seen, uniq = set(), []
    for p in pairs:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def parse_latlon_hints(text: str) -> list[tuple[float, float]]:
    """Pares lat/lon plausibles para el sur de España (sanity-check ligero)."""
    out = []
    for a, b in _LATLON_RE.findall(text or ""):
        try:
            x, y = float(a.replace(",", ".")), float(b.replace(",", "."))
        except ValueError:
            continue
        # Decide cuál es lat (≈36-38) y cuál lon (≈-7..-1) para Andalucía.
        for lat, lon in ((x, y), (y, x)):
            if 35.0 <= lat <= 39.0 and -8.0 <= lon <= 0.0:
                out.append((lat, lon))
                break
    return out


# ── Cliente Catastro ─────────────────────────────────────────────


def _localname(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _first_text(root: ET.Element, name: str) -> str | None:
    for el in root.iter():
        if _localname(el.tag) == name and el.text and el.text.strip():
            return el.text.strip()
    return None


def _catastro_error(root: ET.Element) -> str | None:
    """Devuelve la descripción de error del Catastro si la respuesta es de error."""
    # cuerr/cudnp = nº de errores; lerr/err/des = descripción.
    for cnt in ("cuerr",):
        v = _first_text(root, cnt)
        if v and v.isdigit() and int(v) > 0:
            return _first_text(root, "des") or "error desconocido"
    if root.iter():
        # DNPPP/algunos servicios señalan error sólo con <lerr><err><des>.
        if _localname(root.tag) != "consulta_coordenadas":
            des = _first_text(root, "des")
            # 'des' también aparece en respuestas válidas (descripción de uso
            # del suelo), así que sólo lo tratamos como error si hay <lerr>.
            for el in root.iter():
                if _localname(el.tag) == "lerr":
                    return des or "error desconocido"
    return None


def cadastral_ref_to_coords(rc14: str, cfg: dict) -> dict | None:
    """RC (≥14 car.) → {lat, lon, ref, address} vía CPMRC. None si inválida."""
    rc = re.sub(r"\s+", "", rc14 or "").upper()[:14]
    if len(rc) < 14:
        return None
    ckey = f"catastro:cpmrc:{rc}"
    cached = _cache.get_json(cfg, ckey, ttl_days=365)
    if cached is not None:
        return cached or None  # [] cachea el "no válido"
    url = cfg["apis"].get("catastro_cpmrc", _DEF_CPMRC)
    try:
        r = http_get(url, {"Provincia": "", "Municipio": "", "SRS": "EPSG:4326", "RC": rc}, cfg)
        root = ET.fromstring(r.content)
        if _catastro_error(root):
            _cache.put_json(cfg, ckey, [])
            return None
        xc, yc = _first_text(root, "xcen"), _first_text(root, "ycen")
        if not xc or not yc:
            _cache.put_json(cfg, ckey, [])
            return None
        res = {
            "lat": float(yc),
            "lon": float(xc),
            "ref": rc,
            "address": _first_text(root, "ldt") or "",
        }
        _cache.put_json(cfg, ckey, res)
        return res
    except Exception as e:  # noqa: BLE001
        log.debug("Catastro CPMRC falló (%s): %s", rc, e)
        return None


def poligono_parcela_to_ref(
    provincia: str, municipio: str, poligono: str, parcela: str, cfg: dict
) -> str | None:
    """(provincia, municipio, polígono, parcela) → referencia catastral (14)."""
    prov = _deaccent_upper(provincia)
    muni = _deaccent_upper(municipio)
    ckey = f"catastro:dnppp:{prov}:{muni}:{poligono}:{parcela}"
    cached = _cache.get_json(cfg, ckey, ttl_days=365)
    if cached is not None:
        return cached or None
    url = cfg["apis"].get("catastro_dnppp", _DEF_DNPPP)
    try:
        r = http_get(
            url,
            {"Provincia": prov, "Municipio": muni, "Poligono": poligono, "Parcela": parcela},
            cfg,
        )
        root = ET.fromstring(r.content)
        if _catastro_error(root):
            _cache.put_json(cfg, ckey, "")
            return None
        pc1, pc2 = _first_text(root, "pc1"), _first_text(root, "pc2")
        rc = (pc1 + pc2) if (pc1 and pc2) else ""
        _cache.put_json(cfg, ckey, rc)
        return rc or None
    except Exception as e:  # noqa: BLE001
        log.debug(
            "Catastro DNPPP falló (%s/%s pol %s par %s): %s", prov, muni, poligono, parcela, e
        )
        return None


# ── OCR opcional de imágenes (best-effort, sin dependencia obligatoria) ──


def ocr_images_text(images: list[str] | None, cfg: dict) -> str:
    """Extrae texto de las imágenes del anuncio (planos/mapas) si hay un OCR
    disponible. Desactivado salvo geolocate.enable_ocr y pytesseract instalado.
    Alternativa más potente y por defecto: ``vision_extract_location`` (Claude).
    """
    if not images or not cfg.get("geolocate", {}).get("enable_ocr", False):
        return ""
    try:
        import io

        import pytesseract  # type: ignore
        from PIL import Image  # type: ignore
    except Exception as e:  # noqa: BLE001
        log.debug("OCR no disponible (instala pytesseract+Pillow+Tesseract): %s", e)
        return ""
    if not _locate_tesseract(cfg, pytesseract):
        log.debug("Binario Tesseract no encontrado; OCR omitido.")
        return ""
    lang = _ocr_lang(cfg, pytesseract)
    chunks = []
    sess = get_session(cfg)
    for src in images[:8]:
        try:
            if src.startswith("http"):
                data = sess.get(src, timeout=cfg["apis"].get("request_timeout_s", 30)).content
                img = Image.open(io.BytesIO(data))
            else:
                img = Image.open(src)
            chunks.append(pytesseract.image_to_string(img, lang=lang))
        except Exception as e:  # noqa: BLE001
            log.debug("OCR falló en %s: %s", src, e)
    return "\n".join(chunks)


def _locate_tesseract(cfg: dict, pytesseract) -> bool:
    """Apunta pytesseract al binario de Tesseract. Usa geolocate.tesseract_cmd,
    el PATH, o las rutas típicas de Windows. Devuelve True si lo encuentra."""
    import os
    import shutil

    cmd = cfg.get("geolocate", {}).get("tesseract_cmd", "")
    if cmd and os.path.exists(cmd):
        pytesseract.pytesseract.tesseract_cmd = cmd
    elif not shutil.which("tesseract"):
        for p in (
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
        ):
            if os.path.exists(p):
                pytesseract.pytesseract.tesseract_cmd = p
                break
    try:
        pytesseract.get_tesseract_version()
        return True
    except Exception:  # noqa: BLE001
        return False


def _ocr_lang(cfg: dict, pytesseract) -> str:
    """Idioma(s) de OCR según lo instalado: prefiere spa+eng, cae a eng."""
    forced = cfg.get("geolocate", {}).get("tesseract_lang", "")
    if forced:
        return forced
    try:
        langs = set(pytesseract.get_languages())
    except Exception:  # noqa: BLE001
        return "eng"
    if {"spa", "eng"} <= langs:
        return "spa+eng"
    if "eng" in langs:
        return "eng"
    return next((x for x in langs if x != "osd"), "eng")


# ── Lectura por VISIÓN de la referencia catastral en fotos/planos ────

# Prompt corto a propósito: se paga como tokens de entrada en CADA llamada.
_VISION_SYSTEM = (
    "Extraes datos catastrales de imágenes de un anuncio de un terreno en España. "
    "Si en alguna imagen aparece ESCRITA de forma legible una referencia catastral "
    "(14-20 caracteres alfanuméricos, p.ej. 29012A02200223) o unas coordenadas "
    "(lat/lon en grados), devuélvelas. No inventes ni deduzcas del paisaje; si no "
    "hay nada escrito, devuelve nulos. Responde SOLO con JSON: "
    '{"found":bool,"ref_catastral":str|null,"lat":num|null,"lon":num|null}'
)

_VISION_IMG_TYPES = {
    "image/jpeg": "image/jpeg",
    "image/jpg": "image/jpeg",
    "image/png": "image/png",
    "image/gif": "image/gif",
    "image/webp": "image/webp",
}
_EXT_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


def _downscale(data: bytes, media: str, max_edge: int) -> tuple[bytes, str]:
    """Reduce la imagen a `max_edge` px de lado mayor para AHORRAR TOKENS (el
    coste de una imagen ≈ ancho×alto/750 tokens). Best-effort: si no está Pillow
    o falla, devuelve la original (la API la recorta a 1568 px de todas formas).
    """
    if max_edge <= 0:
        return data, media
    try:
        import io

        from PIL import Image  # type: ignore

        img = Image.open(io.BytesIO(data))
        w, h = img.size
        if max(w, h) <= max_edge:
            return data, media
        scale = max_edge / float(max(w, h))
        img = img.convert("RGB").resize((max(1, int(w * scale)), max(1, int(h * scale))))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=80, optimize=True)
        return buf.getvalue(), "image/jpeg"
    except Exception as e:  # noqa: BLE001
        log.debug("Sin reescalado (instala Pillow para abaratar visión): %s", e)
        return data, media


def _image_blocks(images: list[str], cfg: dict, max_images: int) -> list[dict]:
    """Descarga las imágenes, las REDUCE de tamaño y las prepara como bloques
    base64 para la API (minimizando tokens)."""
    sess = get_session(cfg)
    timeout = cfg["apis"].get("request_timeout_s", 30)
    max_edge = int(cfg.get("geolocate", {}).get("vision_max_edge_px", 1024))
    blocks: list[dict] = []
    for src in images[:max_images]:
        try:
            if src.startswith("http"):
                r = sess.get(src, timeout=timeout)
                r.raise_for_status()
                data = r.content
                ct = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                media = _VISION_IMG_TYPES.get(ct)
            else:
                from pathlib import Path

                data = Path(src).read_bytes()
                media = _EXT_TYPES.get(Path(src).suffix.lower())
            if media is None:  # adivina por extensión de la URL
                for ext, m in _EXT_TYPES.items():
                    if ext in src.lower():
                        media = m
                        break
            if media is None or not data:
                continue
            data, media = _downscale(data, media, max_edge)  # ahorro de tokens
            if len(data) > 4_500_000:
                continue  # demasiado grande (límite API ~5MB)
            blocks.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": media,
                        "data": base64.standard_b64encode(data).decode("ascii"),
                    },
                }
            )
        except Exception as e:  # noqa: BLE001
            log.debug("No se pudo preparar imagen %s: %s", src, e)
    return blocks


def vision_extract_location(images: list[str] | None, cfg: dict, municipio: str = "") -> dict:
    """Lee la referencia catastral (o coordenadas de un mapa) de las fotos/planos
    del anuncio usando Claude (visión). Devuelve {} o
    {"ref_catastral": ...} / {"coords_hint": (lat, lon)}.

    Degrada con elegancia: si geolocate.enable_vision es falso, no hay imágenes,
    falta el SDK ``anthropic`` o falta ANTHROPIC_API_KEY, devuelve {} sin romper.
    """
    gcfg = cfg.get("geolocate", {})
    if not images or not gcfg.get("enable_vision", True):
        return {}
    model = gcfg.get("vision_model", "claude-haiku-4-5")  # el más barato por defecto
    max_images = int(gcfg.get("vision_max_images", 3))
    max_edge = int(gcfg.get("vision_max_edge_px", 1024))
    sig = hashlib.md5("|".join(images[:max_images]).encode("utf-8")).hexdigest()
    ckey = f"vision:{model}:{max_edge}:{sig}"
    cached = _cache.get_json(cfg, ckey, ttl_days=365)
    if cached is not None:
        return cached or {}

    try:
        import anthropic  # import perezoso: dependencia opcional
    except Exception:  # noqa: BLE001
        log.info("Visión desactivada: falta el paquete 'anthropic' (pip install anthropic).")
        return {}
    blocks = _image_blocks(images, cfg, max_images)
    if not blocks:
        return {}
    try:
        client = anthropic.Anthropic()  # ANTHROPIC_API_KEY del entorno
    except Exception as e:  # noqa: BLE001
        log.info("Visión desactivada: no hay cliente Anthropic (¿falta ANTHROPIC_API_KEY?): %s", e)
        return {}

    instruction = {
        "type": "text",
        "text": (
            f"Municipio: {municipio or '?'}. Extrae la referencia catastral "
            "o coordenadas si están escritas en las imágenes. Solo JSON."
        ),
    }
    try:
        # Sin thinking y con salida mínima: el JSON ocupa <50 tokens. Esto evita
        # pagar tokens de razonamiento (lo más caro) en una tarea de extracción.
        resp = client.messages.create(
            model=model,
            max_tokens=200,
            system=_VISION_SYSTEM,
            messages=[{"role": "user", "content": blocks + [instruction]}],
        )
    except Exception as e:  # noqa: BLE001
        log.warning("Visión (Anthropic) no disponible: %s", e)
        return {}

    text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        _cache.put_json(cfg, ckey, {})
        return {}
    try:
        data = json.loads(m.group(0))
    except Exception:  # noqa: BLE001
        return {}
    out: dict = {}
    rc = data.get("ref_catastral")
    if rc:
        out["ref_catastral"] = re.sub(r"\s+", "", str(rc)).upper()[:20]
    lat, lon = data.get("lat"), data.get("lon")
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
        out["coords_hint"] = (float(lat), float(lon))
    _cache.put_json(cfg, ckey, out)
    if out:
        log.info(
            "Visión extrajo %s de las fotos/planos del anuncio.",
            "referencia catastral" if "ref_catastral" in out else "coordenadas",
        )
    return out


# ── API principal ────────────────────────────────────────────────


def geolocate_listing(
    parcel,
    cfg: dict,
    *,
    description: str = "",
    ref_catastral: str = "",
    images: list[str] | None = None,
    coords_hint: tuple[float, float] | None = None,
) -> dict:
    """Estima la coordenada real de la parcela a partir del anuncio.

    Devuelve dict con: ok, lat, lon, source, confidence
    ('exact'|'hint'|'none'), ref_catastral, address, moved_km, message.
    Si no logra localizarla, ``ok=False`` y se conservan las coords del anuncio.
    """
    gcfg = cfg.get("geolocate", {})
    provincia = gcfg.get("province", "MALAGA")
    municipio = getattr(parcel, "municipality", "") or ""
    base_lat = getattr(parcel, "lat", None)
    base_lon = getattr(parcel, "lon", None)

    def _ok(lat, lon, source, ref="", address="", confidence="exact"):
        moved = haversine_km(base_lat, base_lon, lat, lon) if base_lat is not None else None
        return {
            "ok": True,
            "lat": lat,
            "lon": lon,
            "source": source,
            "confidence": confidence,
            "ref_catastral": ref,
            "address": address,
            "moved_km": round(moved, 2) if moved is not None else None,
            "message": f"Localizada vía {source}" + (f" (RC {ref})" if ref else ""),
        }

    def _try_text(t: str, src_rc: str, src_pp: str):
        """Intenta RC y luego polígono/parcela sobre un texto. None si nada."""
        for rc in parse_cadastral_refs(t):
            res = cadastral_ref_to_coords(rc, cfg)
            if res:
                return _ok(res["lat"], res["lon"], src_rc, ref=res["ref"], address=res["address"])
        for pol, par in parse_poligono_parcela(t):
            rc = poligono_parcela_to_ref(provincia, municipio, pol, par, cfg)
            if rc:
                res = cadastral_ref_to_coords(rc, cfg)
                if res:
                    return _ok(
                        res["lat"], res["lon"], src_pp, ref=res["ref"], address=res["address"]
                    )
        return None

    # Orden de COSTE creciente: campo/descr (gratis) → OCR local (gratis) →
    # visión de pago (solo si lo anterior falla). Cada paso corta en cuanto acierta.

    # 0) Referencia catastral explícita del CSV — gratis, 0 tokens.
    if ref_catastral:
        res = cadastral_ref_to_coords(ref_catastral, cfg)
        if res:
            return _ok(
                res["lat"],
                res["lon"],
                "Catastro (referencia catastral)",
                ref=res["ref"],
                address=res["address"],
            )

    # 1) Texto de la descripción — gratis, 0 tokens.
    hit = _try_text(description, "Catastro (referencia catastral)", "Catastro (polígono/parcela)")
    if hit:
        return hit

    # 2) OCR LOCAL de fotos/planos — GRATIS (0 tokens). Solo si enable_ocr.
    ocr_text = ocr_images_text(images, cfg)
    if ocr_text:
        hit = _try_text(
            ocr_text, "Catastro (RC por OCR de una foto)", "Catastro (polígono/parcela por OCR)"
        )
        if hit:
            return hit

    # 3) VISIÓN (de pago, barata) — último recurso para leer la RC de una foto.
    #    El resultado se cachea, así que no se repite la llamada.
    vis = vision_extract_location(images, cfg, municipio=municipio)
    vis_rc = vis.get("ref_catastral")
    if vis_rc:
        res = cadastral_ref_to_coords(vis_rc, cfg)
        if res:
            return _ok(
                res["lat"],
                res["lon"],
                "Catastro (RC leída por visión en una foto/plano)",
                ref=res["ref"],
                address=res["address"],
            )
    vis_hint = vis.get("coords_hint")

    # 4) Pista de coordenadas (visión sobre un mapa, parámetro, o texto/OCR).
    hints = [coords_hint] if coords_hint else []
    hints += [vis_hint] if vis_hint else []
    hints += parse_latlon_hints(" ".join(filter(None, [description, ocr_text])))
    for lat, lon in hints:
        # Sanity: cerca del punto aproximado del anuncio (evita basura).
        if base_lat is None or haversine_km(base_lat, base_lon, lat, lon) <= 60:
            src = (
                "mapa leído por visión en una foto"
                if vis_hint and (lat, lon) == vis_hint
                else "pista visual del anuncio"
            )
            return _ok(lat, lon, src, confidence="hint")

    # 5) Sin suerte: conservar las coordenadas aproximadas del anuncio
    #    (sea cual sea la fuente: portal, subasta del BOE, CSV manual…).
    from ..models import from_source_label, source_label

    src_name = source_label(getattr(parcel, "source", ""))
    src_from = from_source_label(getattr(parcel, "source", ""))
    return {
        "ok": False,
        "lat": base_lat,
        "lon": base_lon,
        "source": f"{src_name} (aproximada)",
        "confidence": "none",
        "ref_catastral": "",
        "address": "",
        "moved_km": 0.0,
        "message": (
            "No se pudo localizar la parcela exacta (sin referencia "
            "catastral ni polígono/parcela utilizables); se "
            f"mantienen las coordenadas aproximadas {src_from}."
        ),
    }


# ── CLI ──────────────────────────────────────────────────────────


def _main(argv=None) -> int:
    import argparse
    import sys

    from ..config import load_config

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    ap = argparse.ArgumentParser(
        description="Estima las coordenadas reales de un terreno de un anuncio "
        "(Catastro). Si no puede, devuelve las aproximadas del anuncio."
    )
    ap.add_argument("--municipio", default="", help="Municipio (para polígono/parcela)")
    ap.add_argument("--lat", type=float, help="Latitud aproximada del anuncio")
    ap.add_argument("--lon", type=float, help="Longitud aproximada del anuncio")
    ap.add_argument("--ref", default="", help="Referencia catastral (si la conoces)")
    ap.add_argument("--desc", default="", help="Texto de la descripción del anuncio")
    ap.add_argument("--desc-file", help="Fichero con la descripción del anuncio")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(message)s"
    )

    cfg = load_config()
    desc = args.desc
    if args.desc_file:
        from pathlib import Path

        desc += "\n" + Path(args.desc_file).read_text(encoding="utf-8", errors="ignore")

    from ..models import Parcel

    p = Parcel(id="cli", title="anuncio", lat=args.lat, lon=args.lon, municipality=args.municipio)
    res = geolocate_listing(p, cfg, description=desc, ref_catastral=args.ref)
    print("\n— Geolocalización —")
    print(f"  ok           : {res['ok']}")
    print(f"  confidence   : {res['confidence']}")
    print(f"  coordenadas  : {res['lat']}, {res['lon']}")
    print(f"  fuente       : {res['source']}")
    if res.get("ref_catastral"):
        print(f"  ref catastral: {res['ref_catastral']}")
    if res.get("address"):
        print(f"  dirección    : {res['address']}")
    if res.get("moved_km") is not None:
        print(f"  desplazada   : {res['moved_km']} km respecto a la posición del anuncio")
    print(f"  mensaje      : {res['message']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
