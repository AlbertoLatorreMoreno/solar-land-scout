"""Servidor MCP local con las herramientas del verificador de ubicación.

Claude Code lo arranca por stdio (``solar-mcp`` o
``python -m solar_agent.agents.mcp_server``). Lo usan los dos modos:

* **automático**: el pipeline lanza ``claude -p`` por candidato con
  ``--mcp-config`` y ``--strict-mcp-config`` (solo este servidor) y
  ``--allowedTools`` limitado a estas herramientas;
* **manual**: el comando ``/verificar-ubicacion`` de Claude Code, con el
  servidor declarado en el ``.mcp.json`` del repositorio.

Variables de entorno (las pone el pipeline; todas opcionales):

``SOLAR_AGENT_CONFIG``  config.yaml alternativo
``SOLAR_CACHE_DIR``     carpeta de la caché de respuestas (la del benchmark, p. ej.)
``SOLAR_CAT_DIR``       carpeta con las descargas CAT del Catastro
``SOLAR_TOOL_LOG``      fichero JSONL donde se registra cada llamada
``SOLAR_FOTOS``         lista JSON de fotos del anuncio (URLs o rutas)
``SOLAR_PLANOS``        lista JSON de sus planos: se enseñan en lugar de las fotos

``fotos_anuncio`` solo abre lo que trae el propio anuncio: en el modo automático, lo de
esas dos variables; en el manual, los campos ``fotos`` y ``planos`` de su ``.json``.

Las herramientas solo consultan el Catastro, topónimos de OpenStreetMap y las
fotos del anuncio; no hay ortofoto ni búsqueda web. Las láminas de
:mod:`solar_agent.agents.aerial` llegan ya hechas, en ``SOLAR_PLANOS``.
"""

from __future__ import annotations

import json
import os
import re
import sys

from ..config import load_config
from ..geo.plan_shape import data_file
from .tools import Toolbox

SERVER_NAME = "solar"

# Nombre de cada herramienta en Claude Code: mcp__<servidor>__<herramienta>.
TOOLS = [
    "catastro_parcela",
    "catastro_poligono_parcela",
    "catastro_parcelas_cercanas",
    "catastro_parcelas_por_superficie",
    "buscar_toponimo",
    "nombres_oficiales",
    "fotos_anuncio",
    "validar_ubicacion",
    "repuntuar",
]


def tool_ids(names: list[str] | None = None) -> list[str]:
    return [f"mcp__{SERVER_NAME}__{n}" for n in (names or TOOLS)]


def toolbox_from_env() -> Toolbox:
    cfg = load_config()
    if os.environ.get("SOLAR_CACHE_DIR"):
        cfg["apis"]["cache_dir"] = os.environ["SOLAR_CACHE_DIR"]
    if "SOLAR_CAT_DIR" in os.environ:
        cfg["apis"]["catastro_cat_dir"] = os.environ["SOLAR_CAT_DIR"]
    return Toolbox(cfg, log_path=os.environ.get("SOLAR_TOOL_LOG") or None)


def listing_sources(anuncio: str | None, cfg: dict) -> tuple[list[str], list[str]]:
    """``(fotos, planos)`` del anuncio: la lista cerrada de lo que se puede abrir.

    En el modo automático las pone el pipeline y ``anuncio`` no cuenta. En el manual salen
    de su ``.json``, que tiene que estar en las carpetas de datos del proyecto.
    """
    if "SOLAR_FOTOS" in os.environ or "SOLAR_PLANOS" in os.environ:
        names = ("SOLAR_FOTOS", "SOLAR_PLANOS")
        photos, plans = (json.loads(os.environ.get(n) or "[]") for n in names)
        return photos, plans
    if not anuncio:  # no saber qué anuncio es no es que no tenga fotos
        raise ValueError("falta en «anuncio» la ruta de su .json; sin ella no se sabe cuáles son")
    path = data_file(anuncio, cfg)
    if path.suffix.lower() != ".json":
        raise ValueError("el anuncio tiene que ser un .json")
    ad = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(ad, dict):
        raise ValueError("el .json no es un anuncio")
    found = []
    for name in ("fotos", "planos"):
        value = ad.get(name) or []
        if isinstance(value, str):  # como en el CSV: separadas por ";"
            value = [u.strip() for u in re.split(r"[;|]", value) if u.strip()]
        if not isinstance(value, list) or not all(isinstance(u, str) for u in value):
            raise ValueError(f"«{name}» tiene que ser una lista de direcciones")
        found.append(value)
    return found[0], found[1]


def build_server(box: Toolbox | None = None):
    """Registra las herramientas en un ``MCPServer`` (SDK MCP 2.x)."""
    from mcp.server import MCPServer
    from mcp.server.mcpserver import Image

    box = box or toolbox_from_env()
    server = MCPServer(SERVER_NAME)

    @server.tool()
    def catastro_parcela(ref_catastral: str) -> dict:
        """Ficha de una parcela del Catastro por su referencia catastral (bastan los 14
        primeros caracteres): clase (rústica/urbana), municipio, superficie en m²,
        polígono, parcela, paraje, cultivos y coordenadas. found=false si no existe."""
        return box.parcel(ref_catastral)

    @server.tool()
    def catastro_poligono_parcela(
        provincia: str, municipio: str, poligono: str, parcela: str
    ) -> dict:
        """Referencia catastral de una parcela rústica a partir de provincia, municipio,
        número de polígono y número de parcela."""
        return box.polygon_parcel(provincia, municipio, poligono, parcela)

    @server.tool()
    def catastro_parcelas_cercanas(lat: float, lon: float) -> dict:
        """Parcelas catastrales junto a unas coordenadas WGS84, con referencia y distancia.
        El radio es corto (decenas de metros): sirve para pasar de un punto preciso a su
        parcela, no para barrer una zona."""
        return box.nearby(lat, lon)

    @server.tool()
    def catastro_parcelas_por_superficie(
        lat: float, lon: float, superficie_m2: float, radio_m: float = 500
    ) -> dict:
        """Parcelas rústicas del Catastro cuya superficie oficial se parece (±25 %) a la del
        anuncio, en un cuadrado de lado 2·radio_m (50-1000 m; por defecto 500) alrededor de
        unas coordenadas, p. ej. las de un paraje hallado con buscar_toponimo. Devuelve pocas
        candidatas ordenadas por parecido de superficie y distancia. Tarda unos 10 s."""
        return box.parcels_by_area(lat, lon, superficie_m2, radio_m)

    @server.tool()
    def buscar_toponimo(nombre: str, municipio: str, provincia: str) -> dict:
        """Candidatos de OpenStreetMap para un paraje, cortijo, arroyo, camino u otro
        topónimo dentro de un municipio: nombre completo, tipo y coordenadas."""
        return box.toponym(nombre, municipio, provincia)

    @server.tool()
    def nombres_oficiales(municipio: str, provincia: str, buscar: str) -> dict:
        """Nombres que el Catastro usa en un municipio parecidos a ``buscar`` (una o varias
        palabras): parajes, caminos y carreteras, y arroyos o canales, con el número de
        parcelas de cada uno. Tolera erratas y abreviaturas."""
        return box.official_names(municipio, provincia, buscar)

    @server.tool(structured_output=False)
    def fotos_anuncio(fuentes: list[str] | None = None, anuncio: str | None = None) -> list:
        """Muestra las fotos y planos del anuncio (reducidos). Útil si alguna foto enseña un
        plano, una referencia catastral o un cartel. Si el pipeline ya ha dado las del
        anuncio que se verifica, llámala sin argumentos; si no, ``anuncio`` es la ruta de su
        .json (campos ``fotos`` y ``planos``), dentro del proyecto. ``fuentes`` elige algunas
        de ellas, escritas tal cual: no se abre nada que no venga en el anuncio."""
        try:
            photos, plans = listing_sources(anuncio, box.cfg)
        except (OSError, ValueError) as e:
            return [f"No se puede leer el anuncio: {e}"]
        note = []
        if fuentes:
            listed = {*photos, *plans}
            photos, plans = [s for s in fuentes if s in listed], []
            if len(photos) < len(fuentes):
                note = ["Solo se abren las fotos y planos del propio anuncio, tal cual vienen."]
                if not photos:
                    return note
        if not photos and not plans:
            return ["El anuncio no tiene fotos."]
        images = box.photos(photos, plans)
        if not images:
            return [*note, "No se pudo descargar ninguna foto del anuncio."]
        return [*note, *(Image(data=data, format=fmt) for data, fmt in images)]

    @server.tool()
    def validar_ubicacion(
        ref_catastral: str, municipio: str, superficie_m2: float | None = None
    ) -> dict:
        """Comprobación determinista que se aplicará a tu respuesta: la referencia existe,
        el municipio es coherente y la superficie del Catastro está a ±25 % de la del
        anuncio. Úsala antes de responder."""
        return box.validate(ref_catastral, municipio, superficie_m2)

    @server.tool()
    def repuntuar(lat: float, lon: float, superficie_m2: float | None = None) -> dict:
        """Puntúa con el motor determinista del proyecto en unas coordenadas (pendiente,
        red eléctrica, Red Natura, inundabilidad, acceso, irradiación). Lento: consulta
        varias APIs públicas."""
        return box.rescore(lat, lon, superficie_m2)

    return server


def main() -> None:
    try:
        build_server().run()  # transporte stdio por defecto
    except ImportError:
        sys.exit("Falta el SDK MCP: pip install -e '.[agente]' (Python 3.11 o superior).")


if __name__ == "__main__":
    main()
