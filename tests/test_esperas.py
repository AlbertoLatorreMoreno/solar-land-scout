"""Lo que se espera entre reintentos de una petición tiene un tope de 30 s.

Se habla con un servidor de mentira en esta máquina, para que los reintentos sean los de
urllib3 de verdad. Nada duerme: las esperas se apuntan en una lista.
"""

from __future__ import annotations

import logging
import threading
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests
from urllib3.util import retry

from solar_agent import geo


class Servidor:
    """Contesta lo que diga ``guion``, por orden; el último paso se repite.

    Cada paso es ``(estado, Retry-After o None)``; ``None`` a secas corta la conexión.
    """

    def __init__(self):
        self.guion: list = [(200, None)]
        self.pedidas = 0
        servidor = self

        class Atiende(BaseHTTPRequestHandler):
            def do_GET(self):
                paso = servidor.guion[min(servidor.pedidas, len(servidor.guion) - 1)]
                servidor.pedidas += 1
                if paso is None:
                    self.close_connection = True
                    return
                estado, espera = paso
                self.send_response(estado)
                if espera is not None:
                    self.send_header("Retry-After", espera)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_POST = do_GET

            def log_message(self, *args):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Atiende)
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}/servicio"

    def pedir(self, cfg, *guion) -> requests.Response:
        self.guion, self.pedidas = list(guion), 0
        return geo.http_get(self.url, {}, cfg, timeout=10)


@pytest.fixture
def servidor():
    s = Servidor()
    hilo = threading.Thread(target=s.http.serve_forever, args=(0.01,), daemon=True)
    hilo.start()
    yield s
    s.http.shutdown()
    s.http.server_close()


@pytest.fixture
def esperas(monkeypatch):
    lista: list[float] = []
    monkeypatch.setattr(retry.time, "sleep", lista.append)
    return lista


@pytest.fixture(autouse=True)
def sesion_nueva(cfg, monkeypatch):
    monkeypatch.setattr(geo, "_SESSION", None)
    monkeypatch.setattr(geo, "_SLOW_HOSTS", set(), raising=False)
    geo.get_session(cfg).trust_env = False  # sin el proxy de la máquina


def _avisos(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == "solar_agent.geo" and r.levelno >= logging.WARNING
    ]


def _fallo(servidor, cfg, *guion) -> int:
    with pytest.raises(requests.HTTPError) as e:
        servidor.pedir(cfg, *guion)
    return e.value.response.status_code


@pytest.mark.parametrize("estado", [413, 429, 500, 502, 503])
def test_una_espera_de_horas_ni_se_hace_ni_se_reintenta(cfg, servidor, esperas, caplog, estado):
    assert _fallo(servidor, cfg, (estado, "3600")) == estado
    assert esperas == []
    assert servidor.pedidas == 1
    [aviso] = _avisos(caplog)
    assert "127.0.0.1" in aviso and "3600" in aviso


def test_tampoco_con_una_fecha_en_vez_de_segundos(cfg, servidor, esperas, caplog):
    fecha = formatdate(4_000_000_000, usegmt=True)
    assert _fallo(servidor, cfg, (503, fecha)) == 503
    assert esperas == [] and servidor.pedidas == 1
    assert fecha in _avisos(caplog)[0]


def test_el_tope_es_de_la_suma_de_las_esperas(cfg, servidor, esperas, caplog):
    assert _fallo(servidor, cfg, (503, "12")) == 503
    assert esperas == [12, 12]  # la tercera ya no cabe
    assert servidor.pedidas == 3
    assert "12" in _avisos(caplog)[0]


def test_hasta_30_segundos_se_reintenta_como_siempre(cfg, servidor, esperas, caplog):
    assert _fallo(servidor, cfg, (503, "10")) == 503
    assert esperas == [10, 10, 10]
    assert servidor.pedidas == 4
    assert _avisos(caplog) == []


def test_sin_retry_after_no_cambia_nada(cfg, servidor, esperas, caplog):
    assert _fallo(servidor, cfg, (503, None)) == 503
    assert esperas == [2.0, 4.0]
    assert servidor.pedidas == 4
    assert _avisos(caplog) == []


def test_una_espera_corta_acaba_en_la_respuesta_buena(cfg, servidor, esperas):
    assert servidor.pedir(cfg, (429, "5"), (200, None)).status_code == 200
    assert esperas == [5]


def test_cada_peticion_tiene_su_tope(cfg, servidor, esperas):
    for _ in range(2):
        assert servidor.pedir(cfg, (503, "30"), (200, None)).status_code == 200
    assert esperas == [30, 30]


def test_las_esperas_propias_tambien_cuentan(cfg, servidor, esperas):
    """Tras 29 s ya no cabe la espera de 2 s que sigue a una conexión cortada."""
    with pytest.raises(requests.ConnectionError):
        servidor.pedir(cfg, (503, "29"), None)
    assert esperas == [29]
    assert servidor.pedidas == 2


def test_un_aviso_por_servidor(cfg, servidor, esperas, caplog):
    for _ in range(3):
        _fallo(servidor, cfg, (503, "3600"))
    assert len(_avisos(caplog)) == 1
