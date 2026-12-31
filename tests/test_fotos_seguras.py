"""Un anuncio no puede hacer que se abra lo que quiera: fotos y planos (auditoría S1 y S2)."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from requests import RequestException

from solar_agent.agents import tools as tools_mod
from solar_agent.geo import plan_shape as ps

PNG = b"\x89PNG\r\n\x1a\nfoto inventada"
FOTO = "https://fotos.ejemplo.invalid/1.jpg"
PLANO = "https://fotos.ejemplo.invalid/plano.png"
REAL_GETADDRINFO = socket.getaddrinfo


@pytest.fixture(autouse=True)
def limpio(monkeypatch):
    """Sin descargas recordadas ni conexiones de otro test, y sin fotos en el entorno."""
    monkeypatch.setattr(ps, "_ASKED", type(ps._ASKED)())
    monkeypatch.setattr(ps, "_PHOTOS", None, raising=False)
    monkeypatch.delenv("SOLAR_FOTOS", raising=False)
    monkeypatch.delenv("SOLAR_PLANOS", raising=False)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)


@pytest.fixture(autouse=True)
def solo_este_equipo(monkeypatch):
    """Ninguna conexión sale de aquí, ni siquiera si lo que se prueba la intenta."""
    real = socket.socket.connect

    def connect(sock, address):
        if address[0] not in ("127.0.0.1", "::1"):
            raise OSError(f"sin red en los tests: {address[0]}")
        if address[0] == "::1" or address[1] == 9:  # no hay nadie, y Windows tarda 2 s en decirlo
            raise ConnectionRefusedError(address)
        return real(sock, address)

    monkeypatch.setattr(socket.socket, "connect", connect)


@pytest.fixture
def servidor():
    """Servidores locales: ``servidor(redirige_a)`` devuelve su dirección y lo que le piden."""
    running = []

    def start(location: str = ""):
        asked = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append(self.path)
                self.send_response(302 if location else 200)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", "0" if location else str(len(PNG)))
                self.end_headers()
                if not location:
                    self.wfile.write(PNG)

            def log_message(self, *args):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True).start()
        running.append(srv)
        return f"127.0.0.1:{srv.server_port}", asked

    yield start
    for srv in running:
        srv.shutdown()
        srv.server_close()


# ── Direcciones ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "scheme, host",
    [("http", "127.0.0.1"), ("http", "localhost"), ("https", "127.0.0.1")],
)
def test_no_se_pide_nada_a_este_equipo(cfg, servidor, scheme, host):
    address, asked = servidor()
    with pytest.raises(ValueError, match="red local"):
        ps.load_image(f"{scheme}://{address.replace('127.0.0.1', host)}/x.png", cfg)
    assert asked == []


def test_tampoco_tras_una_redireccion(cfg, servidor, monkeypatch):
    casa, asked_at_home = servidor()
    portal, asked_at_portal = servidor(f"http://{casa}/secreto.png")
    # El primer servidor hace de portal público; al que redirige, no.
    seen = []
    monkeypatch.setattr(ps, "_is_public", lambda ip: not seen.append(ip) and len(seen) == 1, False)
    with pytest.raises(ValueError, match="red local"):
        ps.load_image(f"http://{portal}/foto.png", cfg)
    assert asked_at_portal == ["/foto.png"] and asked_at_home == []


def test_una_foto_de_un_servidor_publico_se_baja(cfg, servidor, monkeypatch):
    final, _ = servidor()
    portal, _ = servidor(f"http://{final}/foto.png")
    monkeypatch.setattr(ps, "_is_public", lambda ip: True, False)
    assert ps.load_image(f"http://{portal}/x", cfg) == (PNG, "png")


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1", "127.8.8.8", "0.0.0.0", "10.0.0.1", "172.16.5.4", "192.168.1.1",
        "169.254.169.254", "100.64.0.1", "224.0.0.251", "::1", "::", "fe80::1", "fe80::1%12",
        "fd00::1", "::ffff:127.0.0.1", "::ffff:192.168.1.1", "::127.0.0.1", "fec0::1",
        "64:ff9b::192.168.1.1", "64:ff9b::7f00:1", "2002:c0a8:101::1",
    ],
)  # fmt: skip
def test_direcciones_que_no_son_de_internet(ip):
    assert not ps._is_public(ip)


@pytest.mark.parametrize(
    "ip",
    ["93.184.216.34", "2606:4700::1111", "::ffff:93.184.216.34", "64:ff9b::93.184.216.34"],
)
def test_direcciones_de_internet(ip):
    assert ps._is_public(ip)


# ── Rutas locales ────────────────────────────────────────────────────


@pytest.fixture
def proyecto(cfg, tmp_path, monkeypatch):
    """Una carpeta de proyecto (con su caché) y, al lado, una foto que no es suya."""
    root = tmp_path / "proyecto"
    (root / "_privado").mkdir(parents=True)
    (root / "_privado" / "foto.png").write_bytes(PNG)
    (tmp_path / "ajena.png").write_bytes(PNG)
    cfg["apis"]["cache_dir"] = str(root / ".cache")
    monkeypatch.chdir(root)
    return root


def test_una_ruta_del_proyecto_vale(cfg, proyecto):
    assert ps.load_image(str(proyecto / "_privado" / "foto.png"), cfg) == (PNG, "png")
    assert ps.load_image("_privado/foto.png", cfg) == (PNG, "png")


@pytest.mark.parametrize("src", ["{fuera}", "../ajena.png", "_privado/../../ajena.png"])
def test_una_ruta_de_fuera_no(cfg, proyecto, tmp_path, src):
    with pytest.raises(ValueError, match="carpetas de datos"):
        ps.load_image(src.format(fuera=tmp_path / "ajena.png"), cfg)


@pytest.mark.parametrize(
    "src",
    [
        "//equipo/recurso/x.png",
        pytest.param(
            r"\\equipo\recurso\x.png",
            marks=pytest.mark.skipif(os.name != "nt", reason="fuera de Windows es un nombre más"),
        ),
    ],
)
def test_una_ruta_de_red_ni_se_mira(cfg, proyecto, monkeypatch, src):
    def touched(*args, **kwargs):
        raise AssertionError("se ha tocado la ruta")

    monkeypatch.setattr(ps.Path, "resolve", touched)
    monkeypatch.setattr(ps.Path, "read_bytes", touched)
    with pytest.raises(ValueError, match="carpetas de datos"):
        ps.load_image(src, cfg)


def test_desde_la_carpeta_del_usuario_no_se_abre_todo(cfg, proyecto, monkeypatch):
    """Con la caché en la carpeta personal, «el proyecto» serían todos sus ficheros."""
    monkeypatch.setattr(ps.Path, "home", lambda: proyecto)
    with pytest.raises(ValueError, match="carpetas de datos"):
        ps.load_image("_privado/foto.png", cfg)


# ── La herramienta del agente: lista cerrada ─────────────────────────


@pytest.fixture
def abiertas(monkeypatch):
    """Lo que ``fotos_anuncio`` intenta abrir."""
    opened = []

    def load(src, cfg):
        opened.append(src)
        return PNG, "png"

    monkeypatch.setattr(tools_mod, "load_image", load)
    return opened


def _fotos(cfg, **args) -> list:
    pytest.importorskip("mcp")
    from mcp import Client

    from solar_agent.agents.mcp_server import build_server

    async def go():
        async with Client(build_server(tools_mod.Toolbox(cfg))) as client:
            return (await client.call_tool("fotos_anuncio", args)).content

    return asyncio.run(go())


def _listing_env(monkeypatch):
    monkeypatch.setenv("SOLAR_FOTOS", json.dumps([FOTO]))
    monkeypatch.setenv("SOLAR_PLANOS", json.dumps([PLANO]))


def test_sin_argumentos_se_ven_los_planos_del_anuncio(cfg, monkeypatch, abiertas):
    _listing_env(monkeypatch)
    assert [c.type for c in _fotos(cfg)] == ["image"]
    assert abiertas == [PLANO]


@pytest.mark.parametrize(
    "src",
    [
        "https://atacante.invalid/?dato=secreto",
        FOTO + "?dato=secreto",
        FOTO.upper(),
        FOTO + " ",
        FOTO[:-4],
        "http://127.0.0.1:8000/x.png",
        "C:/Users/alguien/foto.png",
    ],
)
def test_una_direccion_que_no_viene_en_el_anuncio_no_se_abre(cfg, monkeypatch, abiertas, src):
    _listing_env(monkeypatch)
    content = _fotos(cfg, fuentes=[src])
    assert abiertas == [] and "propio anuncio" in content[0].text


def test_una_del_anuncio_se_puede_pedir_suelta(cfg, monkeypatch, abiertas):
    _listing_env(monkeypatch)
    content = _fotos(cfg, fuentes=["https://atacante.invalid/x.png", FOTO])
    assert abiertas == [FOTO]
    assert [c.type for c in content] == ["text", "image"]


def test_sin_anuncio_no_hay_lista_y_no_se_abre_nada(cfg, abiertas):
    _fotos(cfg, fuentes=[FOTO])
    _fotos(cfg)
    assert abiertas == []


def _ad(folder, **fields) -> str:
    path = folder / "anuncio.json"
    path.write_text(json.dumps({"descripcion": "Finca inventada.", **fields}), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize("fotos", [[FOTO], f"{FOTO}; "])
def test_a_mano_la_lista_sale_del_json_del_anuncio(cfg, proyecto, abiertas, fotos):
    ad = _ad(proyecto / "_privado", fotos=fotos)
    assert [c.type for c in _fotos(cfg, anuncio=ad)] == ["image"]
    _fotos(cfg, anuncio=ad, fuentes=["https://atacante.invalid/x.png"])
    assert abiertas == [FOTO]


def test_a_mano_los_planos_van_primero(cfg, proyecto, abiertas):
    _fotos(cfg, anuncio=_ad(proyecto, fotos=[FOTO], planos=[PLANO]))
    assert abiertas == [PLANO]


def test_un_anuncio_de_fuera_del_proyecto_no_se_lee(cfg, proyecto, tmp_path, abiertas):
    content = _fotos(cfg, anuncio=_ad(tmp_path, fotos=[FOTO]))
    assert abiertas == [] and "carpetas de datos" in content[0].text


@pytest.mark.parametrize("texto", ["esto no es JSON", "[1, 2]", '{"fotos": 3}'])
def test_un_anuncio_ilegible_no_es_un_anuncio_sin_fotos(cfg, proyecto, abiertas, texto):
    (proyecto / "malo.json").write_text(texto, encoding="utf-8")
    content = _fotos(cfg, anuncio="malo.json")
    assert abiertas == [] and "No se puede leer" in content[0].text


def test_en_automatico_no_se_cambia_de_anuncio(cfg, proyecto, monkeypatch, abiertas):
    _listing_env(monkeypatch)
    other = _ad(proyecto, fotos=["https://otro.invalid/1.jpg"])
    _fotos(cfg, anuncio=other)
    _fotos(cfg, anuncio=other, fuentes=["https://otro.invalid/1.jpg"])
    assert abiertas == [PLANO]


# ── La carpeta del proyecto no la decide la caché ────────────────────


@pytest.fixture
def cache_fuera(cfg, proyecto, tmp_path):
    """El proyecto de siempre, con la caché puesta en otra parte del disco."""
    cfg["apis"]["cache_dir"] = str(tmp_path / "otro_sitio" / "cache")
    return proyecto


def test_con_la_cache_fuera_las_fotos_del_proyecto_se_abren(cfg, cache_fuera):
    assert ps.load_image("_privado/foto.png", cfg) == (PNG, "png")
    assert ps.load_image(str(cache_fuera / "_privado" / "foto.png"), cfg) == (PNG, "png")


def test_con_la_cache_fuera_el_comando_lee_el_anuncio(cfg, cache_fuera, abiertas):
    _ad(cache_fuera, fotos=[FOTO])
    _fotos(cfg, anuncio="anuncio.json")
    assert abiertas == [FOTO]


def test_sin_configuracion_de_apis_las_rutas_del_proyecto_valen(proyecto):
    assert ps.load_image("_privado/foto.png", {}) == (PNG, "png")


def test_el_filtro_de_color_funciona_sin_configuracion(proyecto):
    """Si no puede abrir un plano lo deja pasar: así colaban todos los que no tienen color."""
    image = pytest.importorskip("PIL.Image")
    image.new("RGB", (60, 60), "white").save(proyecto / "_privado" / "croquis.png")
    assert ps.with_color(["_privado/croquis.png"], {}) == []


def test_el_codigo_descargado_tambien_es_el_proyecto(cfg, cache_fuera, tmp_path, monkeypatch):
    """El servidor del agente arranca en una carpeta temporal y puede tener la caché fuera."""
    repo = tmp_path / "repo"
    (repo / "bench_data").mkdir(parents=True)
    (repo / "bench_data" / "foto.png").write_bytes(PNG)
    monkeypatch.setattr(ps, "PACKAGE_DIR", repo / "solar_agent", False)
    src = str(repo / "bench_data" / "foto.png")
    with pytest.raises(ValueError, match="carpetas de datos"):
        ps.load_image(src, cfg)  # sin pyproject.toml no es una copia del repositorio
    (repo / "pyproject.toml").write_text("", encoding="utf-8")
    assert ps.load_image(src, cfg) == (PNG, "png")


@pytest.mark.parametrize("cache", ["Documentos/cache", ".cache/solar"])
def test_una_cache_en_las_carpetas_del_usuario_no_las_abre(
    cfg, proyecto, tmp_path, monkeypatch, cache
):
    home = tmp_path / "usuario"
    folder = home / cache.split("/")[0]
    folder.mkdir(parents=True)
    (folder / "foto.png").write_bytes(PNG)
    monkeypatch.setattr(ps.Path, "home", lambda: home)
    cfg["apis"]["cache_dir"] = str(home / cache)
    with pytest.raises(ValueError, match="carpetas de datos"):
        ps.load_image(str(folder / "foto.png"), cfg)


def test_una_carpeta_de_trabajo_con_su_cache_vale_desde_el_servidor(
    cfg, proyecto, tmp_path, monkeypatch
):
    """Con la caché de siempre (``.cache``), aunque la carpeta cuelgue de la personal."""
    home = tmp_path / "usuario"
    work = home / "terrenos"
    work.mkdir(parents=True)
    (work / "foto.png").write_bytes(PNG)
    monkeypatch.setattr(ps.Path, "home", lambda: home)
    cfg["apis"]["cache_dir"] = str(work / ".cache")  # la pasa el pipeline, ya resuelta
    assert ps.load_image(str(work / "foto.png"), cfg) == (PNG, "png")


def _link(link, target) -> None:
    """Un enlace de carpeta; en Windows, una unión, que no pide permisos."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def test_entrando_por_un_enlace_la_foto_sigue_siendo_del_proyecto(
    cfg, proyecto, tmp_path, monkeypatch
):
    link = tmp_path / "enlace"
    _link(link, proyecto)
    work = tmp_path / "temporal"  # donde arranca el servidor, con la caché ya resuelta
    work.mkdir()
    monkeypatch.chdir(work)
    assert ps.load_image(str(link / "_privado" / "foto.png"), cfg) == (PNG, "png")


# ── Con un proxy ─────────────────────────────────────────────────────


@pytest.fixture
def literales(monkeypatch):
    """Resolver una IP escrita tal cual, o ``localhost``, no sale a ninguna parte."""

    def getaddrinfo(host, *args, **kwargs):
        if host != "localhost":
            ipaddress.ip_address(host)  # un nombre de internet no se resuelve aquí
        return REAL_GETADDRINFO(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_un_proxy_que_corta_la_red_la_sigue_cortando(cfg, servidor, monkeypatch, scheme):
    """Así deja sin red ``medir.py``."""
    portal, asked = servidor()
    monkeypatch.setattr(ps, "_is_public", lambda ip: True)
    monkeypatch.setenv(f"{scheme.upper()}_PROXY", "http://127.0.0.1:9")
    monkeypatch.setattr("time.sleep", lambda s: None)  # sin esperar entre reintentos
    with pytest.raises(RequestException):
        ps.load_image(f"{scheme}://{portal}/foto.png", cfg)
    assert asked == []


def test_con_un_proxy_las_fotos_publicas_salen_por_el(cfg, servidor, monkeypatch, literales):
    proxy, asked = servidor()
    monkeypatch.setenv("HTTP_PROXY", f"http://{proxy}")
    assert ps.load_image("http://93.184.216.34/foto.png", cfg) == (PNG, "png")
    assert asked == ["http://93.184.216.34/foto.png"]


@pytest.mark.parametrize("host", ["192.168.1.1", "127.0.0.1:8000", "[::1]", "localhost"])
def test_con_un_proxy_tampoco_se_piden_las_de_casa(cfg, servidor, monkeypatch, literales, host):
    proxy, asked = servidor()
    monkeypatch.setenv("HTTP_PROXY", f"http://{proxy}")
    with pytest.raises(ValueError, match="red local"):
        ps.load_image(f"http://{host}/x.png", cfg)
    assert asked == []


def test_con_un_proxy_tampoco_tras_una_redireccion(cfg, servidor, monkeypatch, literales):
    proxy, asked = servidor("http://192.168.1.1/secreto.png")
    monkeypatch.setenv("HTTP_PROXY", f"http://{proxy}")
    with pytest.raises(ValueError, match="red local"):
        ps.load_image("http://93.184.216.34/foto.png", cfg)
    assert asked == ["http://93.184.216.34/foto.png"]


def test_con_un_proxy_un_nombre_que_no_se_puede_comprobar_no_se_pide(cfg, servidor, monkeypatch):
    proxy, asked = servidor()
    monkeypatch.setenv("HTTP_PROXY", f"http://{proxy}")

    def unknown(*args, **kwargs):
        raise OSError("no se resuelve")

    monkeypatch.setattr(socket, "getaddrinfo", unknown)
    with pytest.raises(RequestException, match="comprobar"):
        ps.load_image("http://fotos.ejemplo.invalid/x.png", cfg)
    assert asked == []


# ── A mano y sin decir qué anuncio ───────────────────────────────────


@pytest.mark.parametrize("args", [{}, {"anuncio": ""}, {"fuentes": [FOTO]}])
def test_sin_la_ruta_del_anuncio_no_se_dice_que_no_tiene_fotos(cfg, abiertas, args):
    text = _fotos(cfg, **args)[0].text
    assert abiertas == [] and "falta" in text and ".json" in text
    assert "no tiene fotos" not in text
