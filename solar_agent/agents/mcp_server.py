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

Las herramientas solo consultan el Catastro, topónimos de OpenStreetMap y las
fotos del anuncio; no hay ortofoto ni búsqueda web.
"""

from __future__ import annotations

import json
import os
import sys

from ..config import load_config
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
    def fotos_anuncio(fuentes: list[str] | None = None) -> list:
        """Muestra las fotos y planos del anuncio (reducidos). Sin argumentos, las del
        anuncio que se está verificando; también acepta URLs o rutas de imágenes. Útil si
        alguna foto enseña un plano, una referencia catastral o un cartel."""
        srcs = fuentes or json.loads(os.environ.get("SOLAR_FOTOS") or "[]")
        plans = [] if fuentes else json.loads(os.environ.get("SOLAR_PLANOS") or "[]")
        if not srcs and not plans:
            return ["El anuncio no tiene fotos."]
        images = box.photos(srcs, plans)
        if not images:
            return ["No se pudo descargar ninguna foto del anuncio."]
        return [Image(data=data, format=fmt) for data, fmt in images]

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
