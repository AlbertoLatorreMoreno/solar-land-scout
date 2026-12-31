"""Si el Catastro no contesta: ni «no existe» ni conclusiones; se usan las descargas locales."""

from __future__ import annotations

import pytest
import requests
from test_catastro_atom import _parcel as gml_parcel
from test_evidence import X, Y
from test_verification import _parcel, _row, ficha  # noqa: F401
from test_verifier import FakeClaude, claude_json

from solar_agent import evidence as ev
from solar_agent import verification as ver
from solar_agent.agents.tools import Toolbox
from solar_agent.geo import cache
from solar_agent.geo import catastro_atom as atom
from solar_agent.geo import catastro_local as local
from solar_agent.geo import geolocate as gl
from solar_agent.geo.ocr import control_letters
from solar_agent.scoring import evaluate_parcel
from solar_agent.textparse import refs_from_text

REF = "41016A00400056"


@pytest.fixture
def caido(monkeypatch):
    """Todas las consultas al servicio web fallan por el límite."""

    def http_get(url, params, cfg, **kw):
        raise requests.HTTPError("403")

    monkeypatch.setattr(gl, "http_get", http_get)
    monkeypatch.setattr(gl, "_limit_until", [0.0])


@pytest.fixture
def descargas(monkeypatch):
    zone, parcels = atom.parse_gml("<F>" + gml_parcel(REF, X, Y, X + 100, Y + 50) + "</F>")
    muni = atom.Municipality("41016", zone, parcels)
    monkeypatch.setattr(local, "municipality_parcels", lambda c, code: {"41016": muni}.get(code))
    monkeypatch.setattr(local, "find_municipality", lambda c, p, m: "41016")
    monkeypatch.setattr(
        local, "atom_municipalities", lambda c, p: {"41016": {"nombre": "BOLLULLOS"}}
    )
    return muni


@pytest.fixture
def sin_descargas(monkeypatch):
    monkeypatch.setattr(local, "municipality_parcels", lambda c, code: None)
    monkeypatch.setattr(local, "find_municipality", lambda c, p, m: None)


@pytest.mark.parametrize("lat, lon", [(36.72, -4.42), (37.9, -6.1), (37.5, -2.0)])
def test_coordenadas_ida_y_vuelta(lat, lon):
    for zone in (29, 30):
        got = atom.from_utm(*atom.to_utm(lat, lon, zone), zone)
        assert got == pytest.approx((lat, lon), abs=1e-7)


def test_valida_con_las_descargas(cfg, caido, descargas):
    v = ver.validate_location(REF, municipality="Bollullos", surface_m2=5_000, cfg=cfg)
    assert v["ok"] and v["cls"] == "RU" and v["surface_m2"] == 5_000
    assert atom.to_utm(v["lat"], v["lon"], descargas.zone) == pytest.approx((X + 50, Y + 25), abs=1)
    # Con la web caída, lo que no está en las descargas no «no existe»: no se sabe.
    v = ver.validate_location("41016A00400999", municipality="Bollullos", cfg=cfg)
    assert not v["ok"] and v["unavailable"] and v["checks"]["exists"] is None


def test_con_la_descarga_cat_no_se_pregunta_a_la_web(cfg, descargas, monkeypatch):
    monkeypatch.setattr(ver, "has_cat", lambda ref, c: ref == REF)
    for f in ("cadastral_ref_details", "cadastral_ref_to_coords"):
        monkeypatch.setattr(ver, f, lambda *a: pytest.fail("no hace falta la web"))
    assert ver.validate_location(REF, municipality="Bollullos", cfg=cfg)["ok"]
    options = ver._shortlist({"status": "ambigua", "ranking": [_row(REF, 0.5)]}, cfg, "Bollullos")
    assert options[0]["lat"] == pytest.approx(37.3, abs=1)


def test_las_herramientas_dicen_que_no_contesta(cfg, caido, sin_descargas):
    box = Toolbox(cfg)
    for out in (
        box.parcel(REF),
        box.polygon_parcel("Sevilla", "Bollullos", "4", "56"),
        box.nearby(37.3, -6.1),
    ):
        assert not out["found"] and "NO significa que la parcela no exista" in out["error"]
    assert all(c["error"] for c in box.calls)


def test_las_herramientas_usan_las_descargas(cfg, caido, descargas):
    box = Toolbox(cfg)
    assert box.parcel(REF)["municipio"] == "BOLLULLOS"
    got = box.polygon_parcel("Sevilla", "Bollullos", "4", "56")
    assert got == {"found": True, "ref_catastral": REF}


def test_una_propuesta_sin_comprobar_no_es_un_rechazo(cfg, fake_geo, caido, sin_descargas, ficha):  # noqa: F811
    ficha["res"] = {"status": "aceptada", "ranking": [_row(REF, 0.95)], "p_none": 0.0}
    r = ver.verify_result(evaluate_parcel(_parcel(), cfg), cfg)
    v = r.verification
    assert v["status"] != "rechazada" and v["error_kind"] == "catastro" and r.provisional
    assert v["ref_catastral"] == REF and "no contesta" in r.notes[-1]


def test_no_se_gasta_el_agente_si_no_puede_buscar(cfg, fake_geo, caido, sin_descargas, monkeypatch):
    monkeypatch.setattr(ver, "catastro_limited", lambda: True)
    monkeypatch.setattr(ver, "_by_evidence", lambda *a, **k: None)
    monkeypatch.setattr(ver, "_cascade", lambda *a: None)
    fake = FakeClaude(claude_json({"ref_catastral": None}))
    v = ver.verify_result(
        evaluate_parcel(_parcel(), cfg), cfg, use_agent=True, runner=fake
    ).verification
    assert v["status"] == "error" and v["error_kind"] == "catastro" and not fake.calls


def test_si_un_servicio_corta_los_demas_no_preguntan(cfg, monkeypatch):
    calls = []

    def http_get(url, params, cfg):
        calls.append(url)
        r = requests.Response()
        r.status_code, r._content = 403, b"Ha superado el limite de peticiones por hora"
        raise requests.HTTPError("403", response=r)

    monkeypatch.setattr(gl, "http_get", http_get)
    monkeypatch.setattr(gl, "_limit_until", [0.0])
    before = gl.service_failures()
    assert gl.cadastral_ref_to_coords(REF, cfg) is None and gl.catastro_limited()
    assert gl.cadastral_ref_details(REF, cfg) is None
    assert gl.poligono_parcela_to_ref("SEVILLA", "BOLLULLOS", "4", "56", cfg) is None
    assert gl.parcels_near(37.3, -6.1, cfg) == []
    assert len(calls) == 1 and gl.service_failures() == before + 4


# ── Un error del servicio no es un «no existe» ───────────────────────

_NS = 'xmlns="http://www.catastro.meh.es/"'
NO_DISPONIBLE = "EL SERVICIO NO ESTÁ DISPONIBLE EN ESTE MOMENTO"


def _xml(body: str, root: str = "consulta_dnp") -> str:
    return f"<{root} {_NS}>{body}</{root}>"


def _error(*des: str, root: str = "consulta_dnp", cod: int = 9) -> str:
    errs = "".join(f"<err><cod>{cod}</cod><des>{d}</des></err>" for d in des)
    return _xml(f"<control><cuerr>{len(des)}</cuerr></control><lerr>{errs}</lerr>", root)


_PC = f"<pc1>{REF[:7]}</pc1><pc2>{REF[7:]}</pc2>"
COORDS = _xml(
    f"<coordenadas><coord><pc>{_PC}</pc><geo><xcen>-6.1</xcen><ycen>37.3</ycen></geo>"
    "</coord></coordenadas>",
    "consulta_coordenadas",
)
FICHA = _xml(
    f"<bico><bi><rc>{_PC}</rc><dt><nm>BOLLULLOS</nm></dt><idbi><cn>RU</cn></idbi></bi></bico>"
)
CERCA = _xml(
    f"<coordenadas_distancias><coordd><lpcd><pcd><pc>{_PC}</pc><dis>3</dis></pcd></lpcd>"
    "</coordd></coordenadas_distancias>",
    "consulta_coordenadas_distancias",
)
# consulta → (cómo se pide, respuesta buena, qué devuelve sin respuesta)
CONSULTAS = {
    "coordenadas": (lambda c: gl.cadastral_ref_to_coords(REF, c), COORDS, None),
    "ficha": (lambda c: gl.cadastral_ref_details(REF, c), FICHA, None),
    "poligono": (
        lambda c: gl.poligono_parcela_to_ref("SEVILLA", "BOLLULLOS", "4", "56", c),
        FICHA,
        None,
    ),
    "cercanas": (lambda c: gl.parcels_near(37.3, -6.1, c), CERCA, []),
}


@pytest.fixture
def responde(monkeypatch):
    """El servicio web contesta, en orden, lo que se le ponga en la lista."""
    answers, calls = [], []

    def http_get(url, params, cfg, **kw):
        calls.append(params)
        r = requests.Response()
        r.status_code, r._content = 200, answers.pop(0).encode("utf-8")
        return r

    monkeypatch.setattr(gl, "http_get", http_get)
    monkeypatch.setattr(gl, "_limit_until", [0.0])
    return answers, calls


@pytest.mark.parametrize("consulta", CONSULTAS)
@pytest.mark.parametrize(
    "mala",
    [
        _error(NO_DISPONIBLE),
        _error(NO_DISPONIBLE, root="consulta_coordenadas"),
        _error("EL SERVICIO NO EXISTE"),
        _error("EL MUNICIPIO NO EXISTE"),
        _error("NO HAY NINGÚN SERVICIO DISPONIBLE"),
        _error("LA PARCELA NO EXISTE", NO_DISPONIBLE),
        _error(""),
        _xml("<control><cuerr>0</cuerr></control>"),
        "<html><body>Mantenimiento</body></html>",
    ],
    ids=[
        "no-disponible",
        "en-coordenadas",
        "servicio-no-existe",
        "municipio",
        "ningun-servicio",
        "dos-errores",
        "sin-texto",
        "vacia",
        "pagina",
    ],
)
def test_un_error_pasajero_no_se_guarda(cfg, responde, consulta, mala):
    ask, buena, nada = CONSULTAS[consulta]
    answers, calls = responde
    answers += [mala, buena]
    before = gl.service_failures()
    assert ask(cfg) == nada and gl.service_failures() == before + 1
    assert ask(cfg) and len(calls) == 2  # se vuelve a preguntar, y ahora contesta


@pytest.mark.parametrize("consulta", CONSULTAS)
@pytest.mark.parametrize(
    "des",
    [
        "NO EXISTE NINGÚN INMUEBLE CON LOS PARÁMETROS INDICADOS",
        "LA PARCELA NO EXISTE",
        "La referencia catastral indicada no existe",
        "No hay ninguna parcela con esos datos",
    ],
)
def test_lo_que_no_existe_se_guarda(cfg, responde, consulta, des):
    ask, _, nada = CONSULTAS[consulta]
    answers, calls = responde
    answers.append(_error(des))
    before = gl.service_failures()
    assert ask(cfg) == nada and ask(cfg) == nada
    assert len(calls) == 1 and gl.service_failures() == before


def test_el_codigo_16_es_que_no_hay_parcela_en_el_punto(cfg, responde, sin_descargas):
    answers, calls = responde
    answers.append(_error("X", root="consulta_coordenadas_distancias", cod=16))
    out = Toolbox(cfg).nearby(37.3, -6.1)
    assert out == {"found": False, "parcelas": []}  # sin «no contesta»
    assert gl.parcels_near(37.3, -6.1, cfg) == [] and len(calls) == 1


@pytest.mark.parametrize("consulta", ["coordenadas", "ficha", "poligono"])
def test_el_codigo_16_solo_vale_al_preguntar_por_un_punto(cfg, responde, consulta):
    ask, buena, _ = CONSULTAS[consulta]
    answers, _ = responde
    answers += [_error("X", cod=16), buena]
    before = gl.service_failures()
    assert ask(cfg) is None and gl.service_failures() == before + 1
    assert ask(cfg)


@pytest.mark.parametrize(
    "consulta, key, viejo",
    [
        ("coordenadas", f"catastro:cpmrc:{REF}", []),
        ("ficha", f"catastro:dnprc:v3:{REF}", {}),
        ("poligono", "catastro:dnppp:SEVILLA:BOLLULLOS:4:56", ""),
        ("cercanas", "catastro:rccoor_dist:37.30000:-6.10000", []),
    ],
)
def test_lo_vacio_que_dejo_la_version_anterior_se_vuelve_a_preguntar(
    cfg, responde, consulta, key, viejo
):
    ask, buena, _ = CONSULTAS[consulta]
    cache.put_json(cfg, key, viejo)
    responde[0].append(buena)
    assert ask(cfg)


def test_si_falla_la_segunda_consulta_no_se_guarda_media_ficha(cfg, responde):
    lista = _xml(
        f"<lrcdnp><rcdnp><rc>{_PC}<car>0000</car><cc1>A</cc1><cc2>B</cc2></rc></rcdnp></lrcdnp>"
    )
    answers, calls = responde
    answers += [lista, _error(NO_DISPONIBLE), lista, FICHA]
    before = gl.service_failures()
    assert gl.cadastral_ref_details(REF, cfg) is None and gl.service_failures() == before + 1
    assert gl.cadastral_ref_details(REF, cfg)["cls"] == "RU" and len(calls) == 4


def test_un_error_pasajero_no_rechaza_la_propuesta(cfg, responde, sin_descargas):
    responde[0].append(_error(NO_DISPONIBLE))
    v = ver.validate_location(REF, municipality="Bollullos", cfg=cfg)
    assert v["unavailable"] and v["checks"]["exists"] is None
    assert "no existe" not in " ".join(v["reasons"])


def test_los_fallos_de_los_hilos_cuentan(cfg, caido):
    before = gl.service_failures()
    got = ev.fetch_details([REF, "41016A00100006"], cfg)
    assert list(got.values()) == [None, None] and gl.service_failures() == before + 2


@pytest.mark.parametrize(
    "mala",
    [
        '<?xml version="1.0"?><ExceptionReport><Exception/></ExceptionReport>',
        "<html><body>Mantenimiento</body></html>",
    ],
    ids=["excepcion", "pagina"],
)
def test_el_wfs_que_no_contesta_cuenta(cfg, responde, mala):
    answers, calls = responde
    answers += [mala, "<FeatureCollection/>"]
    before = gl.service_failures()
    assert gl.parcels_in_box(37.3, -6.1, 500, cfg) is None
    assert gl.service_failures() == before + 1
    assert gl.parcels_in_box(37.3, -6.1, 500, cfg) == [] and len(calls) == 2


def test_sin_respuesta_no_se_dice_que_el_anuncio_no_trae_nada(cfg, caido):
    res = gl.geolocate_listing(_parcel(), cfg, ref_catastral=REF)
    assert not res["ok"] and "el Catastro no contesta" in res["message"]


# ── Referencias de 20 caracteres ─────────────────────────────────────


def _con_control(rc: str, bien: bool = True, cargo: str = "0000") -> str:
    letters = control_letters(rc + cargo)
    return rc + cargo + (letters if bien else "AA" if letters != "AA" else "BB")


BIEN, MAL = _con_control(REF), _con_control(REF, bien=False)
URBANA = "1234567AB1234C"  # inventada


@pytest.mark.parametrize(
    "escrita",
    ["{0}", "{1} {2} {3}", "{1} {2}{3}", "{4} {5} {2} {3}"],
    ids=["junta", "separada", "cargo-aparte", "partida"],
)
@pytest.mark.parametrize("leer", [gl.parse_cadastral_refs, refs_from_text])
def test_la_referencia_de_20_se_comprueba(leer, escrita, caplog):
    def texto(rc):
        return "Ref. " + escrita.format(rc, rc[:14], rc[14:18], rc[18:], rc[:7], rc[7:14])

    assert leer(texto(BIEN)) == [REF] and not caplog.records
    assert leer(texto(MAL)) == []
    assert len(caplog.records) == 1 and "letras de control" in caplog.text


@pytest.mark.parametrize(
    "rc, escrita",
    [
        (REF, "{0}-{1}-{2}-{3}-{4}-{5}"),
        (REF, "{0} {1} {2} {3} {4}{5}"),
        (REF, "{0}.{1}.{2}.{3}.{4}.{5}"),
        (REF, "{0}{1}{2} {3}{4}{5}"),
        (REF, "{0}{1}{2}{3}{4} {5}"),
        (URBANA, "{0}{1}{2}{3}{4}{5}"),
        (URBANA, "{0} {1}{2}{3} {4} {5}"),
        (URBANA, "{0}-{1}{2}{3}-{4}-{5}"),
        (URBANA, "{0}{1}{2}{3}{4} {5}"),
    ],
)
def test_con_separadores_y_urbana_tambien_se_comprueba(rc, escrita, caplog):
    cuts = (0, 5, 6, 9, 14, 18, 20) if rc == REF else (0, 7, 9, 13, 14, 18, 20)

    def texto(ref):
        parts = [ref[a:b] for a, b in zip(cuts, cuts[1:], strict=False)]
        return f"Referencia: {escrita.format(*parts)}, junto al camino".lower()

    cargo = "0000" if rc == REF else "0001"
    assert refs_from_text(texto(_con_control(rc, cargo=cargo))) == [rc] and not caplog.records
    assert refs_from_text(texto(_con_control(rc, bien=False, cargo=cargo))) == []
    assert "letras de control" in caplog.text


@pytest.mark.parametrize("leer", [gl.parse_cadastral_refs, refs_from_text])
def test_si_se_repite_manda_la_que_cuadra(leer):
    assert leer(f"{MAL} y {REF}") == [] == leer(f"{REF} y {MAL}")
    assert leer(f"{MAL} y {BIEN}") == [REF] == leer(f"{BIEN} y {MAL}")
    otra = REF[:-1] + "7"
    assert leer(f"{MAL} y {otra}") == [otra]


@pytest.mark.parametrize("cola", ["2500 de secano", "3500 ha", "0000 m2", "450 m", ". De secano"])
@pytest.mark.parametrize("leer", [gl.parse_cadastral_refs, refs_from_text])
def test_lo_que_sigue_a_una_de_14_no_son_letras_de_control(leer, cola):
    assert leer(f"Ref. {REF} {cola}") == [REF]


def test_una_referencia_mal_copiada_no_es_una_cita_para_la_ficha():
    assert ev.read_clues(f"Finca con referencia {BIEN}").refs == [REF]
    assert ev.read_clues(f"Finca con referencia {MAL}").refs == []


def test_si_la_mal_copiada_va_en_el_texto_se_dice(cfg, responde):
    res = gl.geolocate_listing(_parcel(), cfg, description=f"Referencia {MAL}")
    assert not res["ok"] and not responde[1] and "letras de control" in res["message"]


def test_la_referencia_mal_copiada_no_situa_la_parcela(cfg, responde, caplog):
    answers, calls = responde
    res = gl.geolocate_listing(_parcel(), cfg, ref_catastral=MAL)
    assert not res["ok"] and not res["ref_catastral"] and not calls
    assert "letras de control" in res["message"] and "letras de control" in caplog.text
    answers.append(COORDS)
    assert gl.geolocate_listing(_parcel(), cfg, ref_catastral=BIEN)["ref_catastral"] == REF
