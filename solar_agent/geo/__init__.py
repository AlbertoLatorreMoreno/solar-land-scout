"""Infraestructura geoespacial compartida: sesión HTTP robusta, helper de
Overpass y utilidades de distancia."""

from __future__ import annotations

import logging
import math
import time
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.exceptions import MaxRetryError, ResponseError

try:  # urllib3 >= 1.26
    from urllib3.util.retry import Retry
except Exception:  # pragma: no cover
    from requests.packages.urllib3.util.retry import Retry  # type: ignore

log = logging.getLogger(__name__)

# Servidores espejo públicos de Overpass (se rotan ante fallos). Se pueden
# sustituir con `apis.overpass_mirrors` en config.yaml.
OVERPASS_MIRRORS = [
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]

_SESSION: requests.Session | None = None
# Fallos recientes por espejo: los que fallan pasan al final de la cola durante
# el resto de la ejecución (evita esperar al mismo timeout en cada parcela).
_MIRROR_FAILS: dict[str, int] = {}
# Espejos que ya han respondido bien en esta ejecución: van siempre primero,
# aunque fallen alguna vez (un 504 suelto no debe mandarlos detrás de los rotos).
_MIRROR_OK: set[str] = set()
# Espejos que han agotado el timeout (cuelgan): se apartan durante el resto de
# la ejecución para no esperar ``overpass_timeout_s`` en cada consulta.
_MIRROR_DEAD: set[str] = set()

# Tope de lo que se espera, sumado, entre los reintentos de una misma petición.
_MAX_WAIT_S = 30
# Servidores de los que ya se ha avisado que pasaban el tope.
_SLOW_HOSTS: set[str] = set()


class OverpassError(RuntimeError):
    """Overpass devolvió un error (también los que llegan con HTTP 200)."""


class _CappedRetry(Retry):
    """``Retry`` con tope de espera: urllib3 obedece cualquier ``Retry-After`` (hasta 6 h).

    La espera que no cabe en lo que queda ni se hace ni se reintenta: la petición acaba
    como si se hubieran agotado los reintentos.
    """

    waited = 0.0

    def increment(
        self, method=None, url=None, response=None, error=None, _pool=None, _stacktrace=None
    ):
        following = super().increment(method, url, response, error, _pool, _stacktrace)
        asked = following.get_retry_after(response) if response else None
        wait = asked or following.get_backoff_time()  # lo que va a dormir ``sleep``
        if self.waited + wait <= _MAX_WAIT_S:
            following.waited = self.waited + wait
            return following
        host = urlsplit(url or "").hostname or getattr(_pool, "host", "")
        if host not in _SLOW_HOSTS:
            _SLOW_HOSTS.add(host)
            log.warning(
                "%s: entre reintentos no se esperan más de %d s en total y el siguiente pedía "
                "%s: la petición se da por fallada.",
                host,
                _MAX_WAIT_S,
                f"Retry-After: {response.headers['Retry-After']}" if asked else f"{wait:.0f} s",
            )
        raise MaxRetryError(_pool, url, error or ResponseError("espera por encima del tope"))


def get_session(cfg: dict) -> requests.Session:
    """Devuelve una sesión HTTP compartida con reintentos a nivel de
    transporte (errores 5xx, conexiones cortadas...)."""
    global _SESSION
    if _SESSION is not None:
        return _SESSION
    s = requests.Session()
    # Solo se reintentan los GET a nivel de transporte. Los POST son las
    # consultas Overpass, que ya rotan de espejo a nivel superior: reintentarlas
    # aquí duplicaba cada timeout (25 s → 50 s por intento).
    retry = _CappedRetry(
        total=3,
        connect=3,
        read=1,
        backoff_factor=1.0,
        status_forcelist=(500, 502, 503),
        allowed_methods=("GET", "HEAD"),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=8, pool_maxsize=8)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    s.headers.update({"User-Agent": cfg["apis"].get("user_agent", "solar-land-agent/2.0")})
    _SESSION = s
    return s


def http_get(
    url: str, params: dict, cfg: dict, timeout: float | tuple[float, float] | None = None
) -> requests.Response:
    timeout = timeout or cfg["apis"].get("request_timeout_s", 30)
    r = get_session(cfg).get(url, params=params, timeout=timeout)
    r.raise_for_status()
    return r


def _mirror_order(cfg: dict) -> list[str]:
    """Espejos de Overpass en orden de preferencia para esta consulta.

    Primero los que ya han funcionado en esta ejecución; después, los que menos
    han fallado; a igualdad, el orden configurado.
    """
    apis = cfg["apis"]
    mirrors = list(apis.get("overpass_mirrors") or OVERPASS_MIRRORS)
    base = apis.get("overpass_base")
    if base:
        mirrors = [base] + [m for m in mirrors if m != base]
    # Los que cuelgan quedan fuera, salvo que no quede ninguno.
    mirrors = [m for m in mirrors if m not in _MIRROR_DEAD] or mirrors
    # sorted() es estable: sin historial se respeta el orden configurado.
    return sorted(mirrors, key=lambda m: (m not in _MIRROR_OK, _MIRROR_FAILS.get(m, 0)))


def _parse_overpass(r: requests.Response, url: str) -> dict:
    """Valida la respuesta de Overpass y la devuelve como dict.

    Algunos espejos rotos responden HTTP 200 con una página HTML de error
    («runtime error: open64 … osm3s_osm_base») en vez de JSON: se trata como
    fallo para pasar al siguiente espejo.
    """
    if r.status_code in (429, 504):
        raise OverpassError(f"HTTP {r.status_code} en {url}")
    r.raise_for_status()
    try:
        data = r.json()
    except ValueError as e:
        snippet = " ".join(r.text.split())[:120]
        raise OverpassError(f"respuesta no JSON de {url}: {snippet}") from e
    remark = str(data.get("remark", ""))
    if "runtime error" in remark.lower():
        raise OverpassError(f"error de Overpass en {url}: {remark[:120]}")
    return data


def overpass_query(query: str, cfg: dict, retries: int | None = None) -> dict:
    """Ejecuta una consulta Overpass con rotación de espejos.

    Prueba cada espejo como mucho una vez (``retries`` por defecto = nº de
    espejos), con un timeout propio (``overpass_timeout_s``). Un espejo que
    falla baja en la cola para el resto de la ejecución; los rotos que
    responden con una página de error fallan al instante.
    """
    apis = cfg["apis"]
    timeout = apis.get("overpass_timeout_s", apis.get("request_timeout_s", 25))
    mirrors = _mirror_order(cfg)
    retries = retries or len(mirrors)
    last_err: Exception | None = None
    for attempt in range(retries):
        url = mirrors[attempt % len(mirrors)]
        try:
            r = get_session(cfg).post(url, data={"data": query}, timeout=timeout)
            data = _parse_overpass(r, url)
            _MIRROR_FAILS[url] = 0
            _MIRROR_OK.add(url)
            return data
        except Exception as e:  # noqa: BLE001
            last_err = e
            _MIRROR_FAILS[url] = _MIRROR_FAILS.get(url, 0) + 1
            if isinstance(e, requests.Timeout):
                _MIRROR_DEAD.add(url)
            log.debug("Overpass intento %d falló (%s): %s", attempt + 1, url, e)
            if attempt < retries - 1:  # no dormir tras el último intento
                time.sleep(min(1.0 * (attempt + 1), 3.0))
    raise last_err if last_err else OverpassError("Overpass falló")


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distancia en km entre dos puntos (lat/lon en grados)."""
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))
