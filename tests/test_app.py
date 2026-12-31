"""Configuración, CLI y datos de la webapp (sin red)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from solar_agent import cli
from solar_agent.config import CONFIG_ENV_VAR, DEFAULT_CONFIG, load_config

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "webapp"))
import build_data  # noqa: E402


def test_config_por_defecto_es_coherente():
    cfg = load_config()
    assert DEFAULT_CONFIG.exists()
    assert sum(cfg["weights"].values()) == pytest.approx(1.0)
    v = cfg["verdict"]
    assert v["review_min_score"] < v["viable_min_score"]
    # Nada de API de pago: la visión con Claude por API se quitó en la 2.2.0.
    assert not any(k.startswith("vision") or k == "enable_vision" for k in cfg["geolocate"])


def test_config_alternativa_por_variable_de_entorno(tmp_path, monkeypatch):
    alt = tmp_path / "alt.yaml"
    alt.write_text("weights: {surface: 1.0}\n", encoding="utf-8")
    monkeypatch.setenv(CONFIG_ENV_VAR, str(alt))
    assert load_config() == {"weights": {"surface": 1.0}}


def test_cli_por_defecto_usa_csv_y_carpeta_output():
    args = cli.build_arg_parser().parse_args(["--csv", "x.csv"])
    assert args.source == "manual"
    assert args.out_dir == "output"


def test_cli_sin_csv_explica_como_empezar(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main([])
    assert "examples/sample_parcels.csv" in str(exc.value)


def test_cli_evalua_csv_y_guarda_resultados(tmp_path, fake_geo, monkeypatch):
    monkeypatch.chdir(tmp_path)  # la caché y la salida quedan en tmp
    out = tmp_path / "out"
    cli.main(
        [
            "--csv",
            str(ROOT / "examples" / "sample_parcels.csv"),
            "--out-dir",
            str(out),
            "--pause",
            "0",
        ]
    )
    results = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert len(results) == 5
    assert (out / "results.csv").exists()
    assert (out / "dashboard.html").exists()
    assert {r["verdict"] for r in results} <= {"VIABLE", "REVISAR", "DESCARTAR"}


def _result(pid="p1", **parcel):
    p = dict(id=pid, title="T", lat=37.0, lon=-4.5, url="", source="demo", coord_precision="exacta")
    p.update(parcel)
    return {
        "parcel": p,
        "overall_score": 80.0,
        "verdict": "VIABLE",
        "potential_mw": 5.0,
        "notes": [],
        "criteria": [
            {
                "name": "Conexión a red",
                "score": 90,
                "value": 1.2,
                "meta": {"substation_name": "SE"},
            },
            {"name": "Pendiente", "score": 100, "value": 2.0},
        ],
    }


def test_to_property_y_precision():
    prop = build_data.to_property(_result())
    assert prop["grid_km"] == 1.2 and prop["grid_sub"] == "SE"
    assert build_data.precision_of(prop, prop["source"], None)[0] == "exacta"
    url_prop = {"url": "https://www.fotocasa.es/x", "source": "manual"}
    assert build_data.source_of(url_prop) == "fotocasa"


def test_build_data_escribe_demo_y_local_por_separado(tmp_path, monkeypatch):
    results = tmp_path / "r.json"
    results.write_text(json.dumps([_result("a"), _result("b")]), encoding="utf-8")
    public, local = tmp_path / "properties.js", tmp_path / "properties.local.js"
    monkeypatch.setattr(build_data, "PUBLIC_OUT", str(public))
    monkeypatch.setattr(build_data, "LOCAL_OUT", str(local))
    monkeypatch.setattr(build_data, "DEMO_RESULTS", str(results))
    monkeypatch.setattr(build_data, "DATA", str(tmp_path))

    build_data.main([])  # demo → properties.js
    assert public.read_text(encoding="utf-8").startswith('window.SOLAR_DATASET = "demo";')

    other = tmp_path / "mios.json"
    other.write_text(json.dumps([_result("c")]), encoding="utf-8")
    build_data.main(["--results", str(other)])  # datos propios → properties.local.js
    text = local.read_text(encoding="utf-8")
    assert text.startswith('window.SOLAR_DATASET = "local";')
    assert '"id":"c"' in text


def test_la_demo_publicada_solo_contiene_parcelas_ficticias():
    """Guardarraíl: la demo versionada nunca debe llevar anuncios reales."""
    path = ROOT / "webapp" / "data" / "properties.js"
    text = path.read_text(encoding="utf-8")
    props = json.loads(text.split("window.SOLAR_PROPERTIES = ", 1)[1].strip().rstrip(";"))
    assert props, "la demo está vacía"
    for p in props:
        assert p["source"] == "demo", p["id"]
        assert p["id"].startswith("demo-"), p["id"]
        assert not p.get("url"), p["id"]


def test_build_data_sin_resultados_falla_en_vez_de_publicar_vacio(tmp_path, monkeypatch):
    monkeypatch.setattr(build_data, "PUBLIC_OUT", str(tmp_path / "properties.js"))
    with pytest.raises(SystemExit, match="No hay resultados"):
        build_data.build_properties([str(tmp_path / "no_existe.json")], build_data.PUBLIC_OUT)
    assert not (tmp_path / "properties.js").exists()


@pytest.mark.parametrize(
    ("ctype", "origin", "ok"),
    [
        ("application/json", "http://localhost:8123", True),
        ("application/json", None, True),
        ("application/json; charset=utf-8", "http://127.0.0.1:8123", True),
        ("text/plain", "http://localhost:8123", False),  # petición «simple» CSRF
        ("application/json", "https://evil.example", False),
    ],
)
def test_servidor_solo_acepta_json_de_su_origen(ctype, origin, ok):
    from types import SimpleNamespace

    import server

    h = server.Handler.__new__(server.Handler)
    h.headers = {"Content-Type": ctype, "Host": "localhost:8123"}
    if origin:
        h.headers["Origin"] = origin
    h.server = SimpleNamespace(server_port=8123)
    assert h._same_origin_json() is ok


def test_boton_verificar_ubicacion_usa_el_verificador(monkeypatch, tmp_path):
    from dataclasses import replace

    import server

    from solar_agent.models import ViabilityResult

    prop = {"id": "x1", "title": "Olivar", "lat": 37.0, "lon": -4.5, "size_m2": 50_000,
            "municipality": "Baena", "source": "manual", "score": 66.0, "verdict": "REVISAR",
            "candidate": ["N1"], "notes": []}  # fmt: skip
    monkeypatch.setattr(server, "_load_props", lambda: [prop])
    monkeypatch.setattr(server, "_props_path", lambda: build_data.PUBLIC_OUT)  # no persiste
    ads = _csv(tmp_path, "a.csv", "id,lat,lon,descripcion\nx1,37.0,-4.5,Olivar inventado.\n")
    monkeypatch.setattr(server, "EXTRA_CSVS", [ads])  # sin el texto no se lanza el agente
    seen = {}

    def fake_verify(result, cfg, *, use_agent, runner, chosen_ref, twins):
        seen.update(use_agent=use_agent, provisional=result.provisional)
        if chosen_ref:
            seen["ref"] = chosen_ref
        if prop["municipality"] != "Baena":
            result.verification = {"status": "no_encontrada", "method": "agente"}
            result.notes.append("📍 Parcela real no localizada: sin pistas.")
            return result
        p = replace(result.parcel, lat=37.6, lon=-4.3, coord_precision="exacta")
        return ViabilityResult(
            parcel=p, overall_score=81.0, verdict="VIABLE", candidate=result.candidate,
            notes=["📍 Ubicación verificada por agente (RC 14021A00500012)."],
            verification={"status": "verificada", "method": "agente"},
        )  # fmt: skip

    monkeypatch.setattr(server, "verify_result", fake_verify)
    monkeypatch.setitem(server.AGENT, "on", True)
    out = server.geolocate_property("x1")
    assert out["ok"] and seen == {"use_agent": True, "provisional": True}
    assert (prop["lat"], prop["verdict"], prop["precision"]) == (37.6, "VIABLE", "verificada")
    assert out["message"].startswith("Ubicación verificada")

    prop["municipality"] = "Cabra"
    out = server.geolocate_property("x1")
    assert not out["ok"] and out["verification"]["status"] == "no_encontrada"

    # Elegida a mano en el mapa: se aplica esa y no se gasta el agente.
    prop["municipality"] = "Baena"
    assert server.geolocate_property("x1", ref="14021A00500012")["ok"]
    assert seen["ref"] == "14021A00500012" and seen["use_agent"] is False


def test_la_web_recibe_las_candidatas_de_una_ubicacion_ambigua():
    cands = [{"ref": "14021A00500012", "p": 0.4, "lat": 37.6, "lon": -4.3}]
    v = build_data._verification({"status": "ambigua", "candidates": cands, "previous": {}})
    assert v == {"status": "ambigua", "candidates": cands}
    label = build_data.precision_of(
        {"verification": {"status": "verificada", "method": "a mano"}}, "", None
    )
    assert label == ("verificada", "Verificada (parcela real del Catastro, elegida a mano)")


def _real_verification(monkeypatch, official_m2: float, **prop):
    """El botón de la web con el verificador de verdad y una parcela de ``official_m2``."""
    import server
    from test_extract import FakeCatastro

    from solar_agent import verification

    fake = FakeCatastro()
    monkeypatch.setattr(verification, "has_cat", lambda rc, c: False)
    monkeypatch.setattr(
        verification,
        "cadastral_ref_details",
        lambda rc, c: {**fake.details(rc, c), "surface_m2": official_m2},
    )
    monkeypatch.setattr(verification, "cadastral_ref_to_coords", fake.coords)
    prop = {"id": "x1", "title": "Olivar", "lat": 37.0, "lon": -4.5, "municipality": "Baena",
            "source": "manual", "price_eur": 60_000, "notes": [], **prop}  # fmt: skip
    monkeypatch.setattr(server, "_load_props", lambda: [prop])
    monkeypatch.setattr(server, "_props_path", lambda: build_data.PUBLIC_OUT)  # no persiste
    monkeypatch.setattr(server, "EXTRA_CSVS", [])
    return prop, lambda: server.geolocate_property("x1", ref=FakeCatastro.REF)


def test_el_mapa_usa_la_superficie_oficial(monkeypatch, fake_geo):
    prop, verify = _real_verification(monkeypatch, 6_000.0, size_m2=100_000, size_ha=10.0, mw=5.0)
    assert verify()["ok"]
    assert (prop["size_m2"], prop["size_ha"], prop["mw"], prop["price_m2"]) == (6_000, 0.6, 0.3, 10)
    assert (prop["verdict"], prop["provisional"]) == ("DESCARTAR", True)
    for key in ("size_m2", "size_ha", "price_m2", "mw"):
        assert key in build_data.OVERRIDE_KEYS


@pytest.mark.parametrize("announced", [100_000, None])
def test_verificar_otra_vez_no_toma_la_oficial_por_la_del_anuncio(monkeypatch, fake_geo, announced):
    prop, verify = _real_verification(monkeypatch, 6_000.0, size_m2=announced)
    assert verify()["ok"]
    first = (prop["verdict"], prop["provisional"], prop["verification"].get("listing_surface_m2"))
    assert verify()["ok"]
    assert (prop["verdict"], prop["provisional"]) == first[:2] and prop["provisional"]
    assert prop["verification"].get("listing_surface_m2") == announced == first[2]


def test_verificar_otra_vez_sin_csv_recuerda_la_cifra_del_texto(monkeypatch, fake_geo):
    prop, verify = _real_verification(monkeypatch, 6_000.0, size_m2=None)
    prop["verification"] = {"status": "verificada", "surface_checked": True,
                            "listing_text_m2": 100_000}  # fmt: skip
    assert verify()["ok"]
    assert (prop["verdict"], prop["provisional"]) == ("DESCARTAR", True)
    assert prop["verification"]["listing_text_m2"] == 100_000


_OLD = {"score": 99.7, "verdict": "VIABLE", "provisional": False, "ref_catastral": "REF-A",
        "verification": {"status": "verificada", "method": "a mano"},
        "notes": ["📍 Ubicación verificada."]}  # fmt: skip


def test_una_verificacion_guardada_sin_superficie_no_es_firme():
    prop = {"id": "x1", "size_m2": 100_000, "notes": [], "provisional": True}
    assert build_data.apply_overrides([prop], {"x1": _OLD}) == 1
    assert (prop["verdict"], prop["provisional"]) == ("VIABLE", True)
    assert "Vuelve a verificarla" in prop["notes"][1]
    assert _OLD["notes"] == ["📍 Ubicación verificada."]  # no se toca lo guardado


def test_unos_resultados_antiguos_ya_verificados_no_son_firmes():
    old = {**_result(), "provisional": False, "verification": {"status": "verificada"}}
    prop = build_data.to_property(old)
    assert prop["provisional"] and any("Vuelve a verificarla" in n for n in prop["notes"])
    new = {**old, "verification": {"status": "verificada", "surface_checked": True}}
    assert not build_data.to_property(new)["provisional"]


@pytest.mark.parametrize(("ref", "warned"), [("REF-A", False), ("REF-B", True)])
def test_lo_guardado_sin_superficie_no_pisa_una_verificacion_nueva(ref, warned):
    prop = {"id": "x1", "score": 40.0, "verdict": "DESCARTAR", "provisional": False,
            "size_m2": 6_000, "ref_catastral": ref, "notes": ["📍 Nueva."],
            "verification": {"status": "verificada", "surface_checked": True}}  # fmt: skip
    build_data.apply_overrides([prop], {"x1": _OLD})
    assert (prop["score"], prop["verdict"], prop["ref_catastral"]) == (40.0, "DESCARTAR", ref)
    assert prop["provisional"] is warned
    assert any("REF-A" in n for n in prop["notes"]) is warned


def test_el_precio_por_metro_guardado_usa_el_precio_de_ahora():
    override = {"size_m2": 6_000, "price_m2": 10.0, "verification": {"status": "verificada"}}
    prop = {"id": "x1", "price_eur": 30_000, "size_m2": 100_000, "price_m2": 0.3, "notes": []}
    build_data.apply_overrides([prop], {"x1": override})
    assert (prop["size_m2"], prop["price_m2"]) == (6_000, 5.0)


# Lo que guardaba el botón de la 2.1.0: sin «verification» ni superficie oficial.
_OLD_21 = {"lat": 37.1, "lon": -4.4, "level": "catastro", "score": 86.1, "verdict": "VIABLE",
           "criteria": [{"name": "Superficie", "reason": "1.2 ha"}], "moved_km": 1.0,
           "note": "📍 Coordenadas afinadas."}  # fmt: skip


@pytest.mark.parametrize("provisional", [False, True])
def test_lo_guardado_por_la_2_1_no_pisa_una_verificacion_nueva(provisional):
    new = {"id": "x1", "score": 84.8, "verdict": "DESCARTAR", "provisional": provisional,
           "size_m2": 9_000, "criteria": [{"name": "Superficie", "reason": "0.9 ha"}],
           "notes": ["📍 Nueva."],
           "verification": {"status": "verificada", "surface_checked": True}}  # fmt: skip
    prop = dict(new)
    build_data.apply_overrides([prop], {"x1": _OLD_21})
    assert prop == new


def test_lo_guardado_por_la_2_1_no_es_firme():
    prop = {"id": "x1", "size_m2": 12_000, "notes": [], "provisional": False}
    assert build_data.apply_overrides([prop], {"x1": _OLD_21}) == 1
    assert prop["verdict"] == "VIABLE" and prop["provisional"]
    assert any("Vuelve a verificarla" in n for n in prop["notes"])


def test_el_aviso_de_verificarla_de_nuevo_no_se_repite():
    old = {**_result(), "provisional": False, "verification": {"status": "verificada"}}
    prop = build_data.to_property(old)
    build_data.apply_overrides([prop], {prop["id"]: _OLD_21})
    assert prop["provisional"]
    assert sum("Vuelve a verificarla" in n for n in prop["notes"]) == 1


def test_al_arrancar_se_marcan_los_datos_locales_antiguos(monkeypatch, tmp_path):
    import server

    monkeypatch.setattr(build_data, "LOCAL_OUT", str(tmp_path / "local.js"))
    server._flag_old_props()  # sin datos locales no hace nada
    assert not (tmp_path / "local.js").exists()
    old = [
        {"id": "a", "provisional": False, "verification": {"status": "verificada"}},
        {"id": "b", "provisional": False, "refined": "catastro"},
        {"id": "c", "provisional": False,
         "verification": {"status": "verificada", "surface_checked": True}},
        {"id": "d", "provisional": False, "coord_precision": "exacta"},
    ]  # fmt: skip
    server._write_local_props(old)
    server._flag_old_props()
    assert [p["provisional"] for p in server._load_props()] == [True, True, False, False]
    assert "Vuelve a verificarla" in server._load_props()[0]["notes"][0]


@pytest.mark.parametrize(
    ("announced", "official", "verdict"),
    [
        (6_000, 6_000.0, "DESCARTAR"),  # el texto, que la web no tiene, podría dar 20 ha
        (None, 120_000.0, "VIABLE"),
        (None, 6_000.0, "REVISAR"),
    ],
)
def test_sin_el_texto_del_anuncio_el_boton_no_da_nada_en_firme(
    monkeypatch, fake_geo, announced, official, verdict
):
    prop, verify = _real_verification(monkeypatch, official, size_m2=announced)
    assert verify()["ok"]
    assert (prop["verdict"], prop["provisional"]) == (verdict, True)
    assert any("Sin el texto del anuncio" in n for n in prop["notes"])
    assert not any("en el anuncio no se ha" in n for n in prop["notes"])  # no se sabe


@pytest.mark.parametrize(
    ("announced", "official", "firm"),
    [(6_000, 6_000.0, True), (120_000, 120_000.0, True), (None, 120_000.0, False)],
)
def test_con_el_texto_del_anuncio_el_boton_si_puede_dar_firmeza(
    monkeypatch, fake_geo, tmp_path, announced, official, firm
):
    import server

    prop, verify = _real_verification(monkeypatch, official, size_m2=announced)
    csv = tmp_path / "mis.csv"
    csv.write_text("id,lat,lon,descripcion\nx1,37.0,-4.5,Olivar en Talegon.\n", encoding="utf-8")
    monkeypatch.setattr(server, "EXTRA_CSVS", [str(csv)])
    assert verify()["ok"]
    assert prop["provisional"] is not firm
    assert not any("Sin el texto del anuncio" in n for n in prop["notes"])


# ── Servidor del mapa: quién puede pedir, y que no se pierda nada ─────


@pytest.fixture
def mapa(monkeypatch, tmp_path):
    """El servidor de verdad, en un puerto libre, con datos locales inventados."""
    import threading
    from http.client import HTTPConnection
    from types import SimpleNamespace

    import server

    data = tmp_path / "data"
    data.mkdir()
    (data / "properties.local.js").write_text("privado", encoding="utf-8")
    (tmp_path / "index.html").write_text("el mapa", encoding="utf-8")
    monkeypatch.setattr(server, "HERE", str(tmp_path))
    monkeypatch.setattr(build_data, "LOCAL_OUT", str(data / "properties.local.js"))
    asked = []
    monkeypatch.setattr(
        server, "geolocate_property", lambda pid, ref="": asked.append(pid) or {"ok": True}
    )
    srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def ask(method="GET", path="/data/properties.local.js", host="localhost:{port}", **headers):
        conn = HTTPConnection("127.0.0.1", srv.server_port, timeout=10)
        conn.putrequest(method, path, skip_host=True)
        for h in [host] if isinstance(host, str) else host or []:
            conn.putheader("Host", h.format(port=srv.server_port))
        body = b'{"id": "x1"}' if method == "POST" else None
        if body:
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(len(body)))
        for k, v in headers.items():
            conn.putheader(k.replace("_", "-"), v)
        conn.endheaders(body)
        r = conn.getresponse()
        out = SimpleNamespace(status=r.status, headers=r.headers, text=r.read().decode())
        conn.close()
        return out

    yield SimpleNamespace(ask=ask, asked=asked)
    srv.shutdown()
    srv.server_close()


@pytest.mark.parametrize(
    "host",
    ["evil.example:{port}", "evil.example", "localhost", "127.0.0.1:1", "localhost.evil.example",
     "localhost:{port}.evil.example", "", None, ["localhost:{port}", "evil.example"]],
)  # fmt: skip
def test_un_host_ajeno_no_entra(mapa, host):
    for method, path in [("GET", "/"), ("GET", "/api/health"), ("HEAD", "/"), ("OPTIONS", "/"),
                         ("GET", "/data/properties.local.js"), ("POST", "/api/geolocate"),
                         ("POST", "/otra")]:  # fmt: skip
        r = mapa.ask(method, path, host)
        assert r.status == 403, (method, path)
        assert "privado" not in r.text
        assert r.headers["Cross-Origin-Resource-Policy"] == "same-origin"
    assert mapa.asked == []


@pytest.mark.parametrize("host", ["localhost:{port}", "127.0.0.1:{port}", "LocalHost:{port}"])
def test_el_host_propio_si_entra(mapa, host):
    assert mapa.ask(host=host).text == "privado"
    assert mapa.ask("HEAD", host=host).status == 200
    assert mapa.ask("POST", "/api/geolocate", host).status == 200
    assert mapa.asked == ["x1"]


def test_sin_puerto_solo_vale_en_el_80():
    from email.message import Message
    from types import SimpleNamespace

    import server

    h = server.Handler.__new__(server.Handler)
    h.headers = Message()
    h.headers["Host"] = "localhost"
    h.server = SimpleNamespace(server_port=80)
    assert h._own_host()
    h.server.server_port = 8123
    assert not h._own_host()


@pytest.mark.parametrize(
    ("site", "mode", "dest", "status"),
    [
        ("same-origin", "no-cors", "script", 200),  # el propio mapa
        ("same-origin", "cors", "empty", 200),
        ("none", "navigate", "document", 200),  # escrito en la barra
        ("cross-site", "navigate", "document", 200),  # un enlace desde otra web
        ("cross-site", "no-cors", "script", 403),
        ("same-site", "no-cors", "script", 403),  # otro puerto de localhost
        ("cross-site", "navigate", "iframe", 403),
        ("cross-site", "cors", "empty", 403),
        ("cross-site", None, None, 403),
    ],
)
def test_otra_web_no_lee_los_datos(mapa, site, mode, dest, status):
    sent = {"Sec_Fetch_Site": site, "Sec_Fetch_Mode": mode, "Sec_Fetch_Dest": dest}
    sent = {k: v for k, v in sent.items() if v}
    for method in ("GET", "HEAD"):
        r = mapa.ask(method, **sent)
        assert r.status == status
        assert r.headers["Cross-Origin-Resource-Policy"] == "same-origin"
    if status == 403:
        assert mapa.ask("POST", "/api/geolocate", **sent).status == 403 and mapa.asked == []


def test_todas_las_respuestas_se_cierran_a_otros_origenes(mapa):
    for method, path in [("GET", "/"), ("GET", "/no-existe"), ("GET", "/api/health"),
                         ("GET", "/data/properties.local.js"), ("PUT", "/")]:  # fmt: skip
        r = mapa.ask(method, path)
        assert r.headers["Cross-Origin-Resource-Policy"] == "same-origin", (method, path)


def _prop(pid="x1", **more):
    return {"id": pid, "title": f"Olivar {pid}", "lat": 37.0, "lon": -4.5, "size_m2": 50_000,
            "municipality": "Baena", "source": "manual", "score": 66.0, "verdict": "REVISAR",
            "notes": [], **more}  # fmt: skip


@pytest.fixture
def local(monkeypatch, tmp_path):
    """Datos locales en una carpeta temporal y el agente disponible (sin lanzarlo nunca)."""
    import server

    data = tmp_path / "datos"
    data.mkdir()
    monkeypatch.setattr(build_data, "LOCAL_OUT", str(data / "properties.local.js"))
    monkeypatch.setattr(server, "OVERRIDES", str(data / "geo_overrides.json"))
    monkeypatch.setattr(server, "EXTRA_CSVS", [])
    monkeypatch.setitem(server.AGENT, "on", True)
    return server


def _files() -> list[str]:
    return sorted(f.name for f in Path(build_data.LOCAL_OUT).parent.iterdir())


def _verified(result):
    from dataclasses import replace

    from solar_agent.models import ViabilityResult

    return ViabilityResult(
        parcel=replace(result.parcel, lat=37.6), overall_score=81.0, verdict="VIABLE",
        notes=["📍 Ubicación verificada."],
        verification={"status": "verificada", "surface_checked": True},
    )  # fmt: skip


def test_dos_verificaciones_a_la_vez_conservan_las_dos(local, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    ids = [f"p{i}" for i in range(6)]
    local._write_local_props([_prop(i) for i in ids])
    together = Barrier(len(ids), timeout=20)  # todas han leído los datos antes de que acabe una

    def fake_verify(result, cfg, **kw):
        together.wait()
        return _verified(result)

    monkeypatch.setattr(local, "verify_result", fake_verify)
    with ThreadPoolExecutor(len(ids)) as pool:
        assert all(out["ok"] for out in pool.map(local.geolocate_property, ids))
    assert {p["id"]: p["lat"] for p in local._load_props()} == dict.fromkeys(ids, 37.6)
    assert set(local._load_overrides()) == set(ids)
    assert _files() == ["geo_overrides.json", "properties.local.js"]  # ni un temporal


def test_si_los_datos_cambian_mientras_se_verifica_no_se_pisan(local, monkeypatch):
    local._write_local_props([_prop("manual-1")])
    now = [_prop("manual-1", price_eur=9), _prop("nueva")]

    def fake_verify(result, cfg, **kw):
        local._write_local_props(now)  # build_data, a mitad de la verificación
        return _verified(result)

    monkeypatch.setattr(local, "verify_result", fake_verify)
    assert local.geolocate_property("manual-1")["ok"]
    props = local._load_props()
    assert [p["id"] for p in props] == ["manual-1", "nueva"]
    assert (props[0]["price_eur"], props[0]["lat"]) == (9, 37.6)

    now = [_prop("manual-1", title="Otra finca")]  # ya no es el mismo anuncio
    Path(local.OVERRIDES).unlink()
    local._write_local_props([_prop("manual-1")])
    out = local.geolocate_property("manual-1")
    assert not out["ok"] and "han cambiado" in out["message"]
    assert local._load_props()[0]["lat"] == 37.0 and local._load_overrides() == {}


def test_una_escritura_a_medias_no_estropea_lo_guardado(local, monkeypatch):
    local._write_local_props([_prop()])

    def boom(*a, **kw):
        raise OSError("disco lleno")

    monkeypatch.setattr(local.os, "replace", boom)
    with pytest.raises(OSError, match="disco lleno"):
        local._write_local_props([])
    assert [p["id"] for p in local._load_props()] == ["x1"]
    assert _files() == ["properties.local.js"]


def test_se_escribe_aunque_alguien_este_leyendo_el_fichero(local):
    import threading

    local._write_local_props([_prop()])
    f = open(build_data.LOCAL_OUT, encoding="utf-8")  # noqa: SIM115  (Windows no deja renombrar)
    threading.Timer(0.3, f.close).start()
    local._write_local_props([_prop("x2")])
    assert [p["id"] for p in local._load_props()] == ["x2"]


def test_lo_verificado_con_una_version_anterior_se_lee_como_provisional(local):
    old = _prop(provisional=False, verification={"status": "verificada"})
    local._write_local_props([old, _prop("x2", provisional=False)])
    assert [p["provisional"] for p in local._load_props()] == [True, False]


def _press(server, monkeypatch, prop, status="no_encontrada"):
    """Pulsa el botón y devuelve la respuesta y lo que recibió el verificador."""
    seen = {}

    def fake_verify(result, cfg, **kw):
        seen.update(kw, parcel=result.parcel)
        if status == "verificada":
            return _verified(result)
        result.verification = {"status": status}
        result.notes.append("📍 Parcela real no localizada.")
        return result

    monkeypatch.setattr(server, "verify_result", fake_verify)
    server._write_local_props([prop])
    return server.geolocate_property(prop["id"]), seen


def _csv(tmp_path, name, text, encoding="utf-8"):
    path = tmp_path / name
    path.write_text(text, encoding=encoding)
    return str(path)


def test_un_csv_de_excel_en_espanol_llega_entero_al_verificador(local, monkeypatch, tmp_path):
    text = (
        "id;title;lat;lon;punto;descripcion;fotos;planos\n"
        'x1;Olivar x1;37,25;-4,75;exacto;Olivar inventado.;"a.jpg;b.jpg";c.png\n'
    )
    monkeypatch.setattr(local, "EXTRA_CSVS", [_csv(tmp_path, "a.csv", text)])
    _, seen = _press(local, monkeypatch, _prop())
    p = seen["parcel"]
    assert (p.description, p.images, p.plans) == (
        "Olivar inventado.",
        ["a.jpg", "b.jpg"],
        ["c.png"],
    )
    assert (p.lat, p.lon, p.point_kind) == (37.25, -4.75, "exacto")
    assert seen["use_agent"] is True


_COLS = "title,lat,lon,url,descripcion\n"


@pytest.mark.parametrize("pid", ["manual-1", "manual-1@results_mayo", "manual-1@con@arroba"])
def test_las_filas_sin_identificador_se_buscan_tambien_por_titulo(
    local, monkeypatch, tmp_path, pid
):
    csvs = [_csv(tmp_path, "a.csv", _COLS + "Otra finca,37,-4,,La otra.\n"),
            _csv(tmp_path, "b.csv", _COLS + "Olivar,37,-4,,La buena.\n")]  # fmt: skip
    monkeypatch.setattr(local, "EXTRA_CSVS", csvs)
    _, seen = _press(local, monkeypatch, _prop(pid, title="Olivar"))
    assert seen["parcel"].description == "La buena." and seen["use_agent"]
    out, seen = _press(local, monkeypatch, _prop(pid, title="Ninguna de las dos"))
    assert seen["parcel"].description == "" and not seen["use_agent"]
    assert "no está en los CSV" in out["message"]


def test_dos_filas_sin_identificador_con_el_mismo_titulo_no_se_confunden(
    local, monkeypatch, tmp_path
):
    first = _csv(tmp_path, "a.csv", _COLS + "Olivar,37,-4,,Una.\n")
    other = _csv(tmp_path, "b.csv", _COLS + "Olivar,38,-5,,Otra distinta.\n")
    monkeypatch.setattr(local, "EXTRA_CSVS", [first, other])
    out, seen = _press(local, monkeypatch, _prop("manual-1", title="Olivar"))
    assert seen["parcel"].description == "" and not seen["use_agent"]
    assert "varios anuncios" in out["message"]
    monkeypatch.setattr(local, "EXTRA_CSVS", [first, first])  # el mismo, dos veces
    _, seen = _press(local, monkeypatch, _prop("manual-1", title="Olivar"))
    assert seen["parcel"].description == "Una."


def test_un_identificador_con_arroba_es_el_suyo(local, monkeypatch, tmp_path):
    text = "id,title,lat,lon,descripcion\na,Olivar,37,-4,Otra.\na@b,Retocado,37,-4,La suya.\n"
    monkeypatch.setattr(local, "EXTRA_CSVS", [_csv(tmp_path, "a.csv", text)])
    _, seen = _press(local, monkeypatch, _prop("a@b", title="Olivar"))
    assert seen["parcel"].description == "La suya."


def test_un_anuncio_no_es_su_propio_repetido(local, monkeypatch, tmp_path):
    cols = "title,lat,lon,municipality,size_m2,descripcion\n"
    csvs = [_csv(tmp_path, "a.csv", cols + "Olivar,37,-4,Baena,51234,La buena.\n"),
            _csv(tmp_path, "b.csv", cols + "Finca rural,37,-4,Baena,51234,Otra.\n")]  # fmt: skip
    monkeypatch.setattr(local, "EXTRA_CSVS", csvs)
    for pid in ("manual-1", "manual-1@results_mayo"):
        _, seen = _press(local, monkeypatch, _prop(pid, title="Olivar", size_m2=51_234))
        assert [t.title for t in seen["twins"]] == ["Finca rural"]


@pytest.mark.parametrize("bad", ["no_existe", "latin1", "sin_coordenadas", "campo_enorme"])
@pytest.mark.parametrize("status", ["verificada", "no_encontrada"])
def test_un_csv_ilegible_se_dice_y_no_tumba_el_boton(local, monkeypatch, tmp_path, bad, status):
    path = str(tmp_path / "malo.csv")
    if bad == "latin1":
        _csv(tmp_path, "malo.csv", _COLS + "Peñón,37,-4,,x\n", "latin-1")
    elif bad == "sin_coordenadas":
        _csv(tmp_path, "malo.csv", "id,descripcion\nx1,Olivar\n")
    elif bad == "campo_enorme":
        _csv(tmp_path, "malo.csv", _COLS + f"x,37,-4,,{'y' * 140_000}\n")
    good = _csv(tmp_path, "b.csv", "id,lat,lon,descripcion\nx1,37,-4,Olivar inventado.\n")
    monkeypatch.setattr(local, "EXTRA_CSVS", [path, good])
    out, seen = _press(local, monkeypatch, _prop(), status)
    assert out["ok"] is (status == "verificada")
    assert "malo.csv" in out["message"]
    assert seen["parcel"].description == "Olivar inventado."


def test_sin_descripcion_no_se_lanza_el_agente_y_se_dice(local, monkeypatch, tmp_path):
    out, seen = _press(local, monkeypatch, _prop())  # sin --csv
    assert seen["use_agent"] is False  # pero lo gratuito se ha hecho
    assert not out["ok"] and out["verification"] == {"status": "no_encontrada"}
    for said in ("--csv", "«descripcion»", "agente", "Parcela real no localizada"):
        assert said in out["message"]

    empty = _csv(tmp_path, "a.csv", "id,lat,lon,descripcion\nx1,37,-4,  \n")
    monkeypatch.setattr(local, "EXTRA_CSVS", [empty])
    out, seen = _press(local, monkeypatch, _prop())
    assert seen["use_agent"] is False and "vacía" in out["message"]

    monkeypatch.setitem(local.AGENT, "on", False)  # si está desactivado, no se habla de él
    out, _ = _press(local, monkeypatch, _prop())
    assert "vacía" in out["message"] and "agente" not in out["message"]


@pytest.mark.parametrize("municipality", ["Baena", "Cabra"])  # en Cabra, el Catastro la rechaza
def test_verificar_una_sin_analizar_no_dice_que_tenia_un_cero(monkeypatch, fake_geo, municipality):
    prop, verify = _real_verification(
        monkeypatch, 120_000.0, score=None, verdict="SIN ANALIZAR", size_m2=120_000,
        municipality=municipality,
    )  # fmt: skip
    out = verify()
    assert out["ok"] is (municipality == "Baena"), out["message"]
    said = json.dumps(out, ensure_ascii=False)
    assert "0.0/100" not in said and "previous" not in said
    if out["ok"]:
        assert "antes no estaba analizada" in out["message"] and prop["score"] > 0


# ── Identificadores repetidos y ejemplo del localizador ──────────────


def _write(path, *results):
    path.write_text(json.dumps(list(results)), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize(
    "other",
    [
        {"title": "Secano"},
        {"title": "Olivar", "lat": 36.7},  # sin título todas se llaman «Terreno manual»
        {"title": "Olivar", "size_m2": 20_000},
        {"title": "Olivar", "url": "https://x.es/2"},
    ],
)
def test_dos_csv_sin_identificador_no_se_pisan(tmp_path, other):
    a = _write(tmp_path / "a.json", _result("manual-1", title="Olivar", url="https://x.es/1"))
    if "url" not in other:
        a = _write(tmp_path / "a.json", _result("manual-1", title="Olivar"))
    b = _write(tmp_path / "b.json", _result("manual-1", **other))
    out = build_data.load_results([a, b])
    assert [r["parcel"]["id"] for r in out] == ["manual-1", "manual-1@b"]
    assert len(build_data.load_results([a, b, a, b])) == 2  # lo repetido sigue sin contar dos veces


def test_el_mismo_anuncio_con_otro_titulo_no_se_duplica(tmp_path):
    a = _write(tmp_path / "a.json", _result("77", title="Olivar", url="https://x.es/77"))
    b = _write(tmp_path / "b.json", _result("77", title="Olivar rebajado", url="https://x.es/77"))
    assert len(build_data.load_results([a, b])) == 1


def _override(monkeypatch, tmp_path, prop, saved=None):
    """Guarda una ubicación para ``prop`` como el servidor y devuelve lo guardado."""
    import server

    path = tmp_path / "ov.json"
    path.write_text(json.dumps(saved or {}), encoding="utf-8")
    monkeypatch.setattr(server, "OVERRIDES", str(path))
    data = {"lat": 36.0, "size_m2": 6_000, "verification": {"status": "verificada"}}
    server._save_override(prop["id"], data, prop["ad"])
    return json.loads(path.read_text(encoding="utf-8"))


def test_una_ubicacion_guardada_no_pasa_a_otro_anuncio(monkeypatch, tmp_path):
    mine = build_data.to_property(_result("manual-1", title="Terreno manual", size_m2=9_000))
    other = build_data.to_property(_result("manual-1", title="Terreno manual", size_m2=8_000))
    saved = _override(monkeypatch, tmp_path, mine)
    assert build_data.apply_overrides([other], saved) == 0 and other["lat"] == 37.0
    # El sufijo cambia según los ficheros que se junten: sigue siendo la misma.
    renamed = {**mine, "id": "manual-1@b"}
    assert build_data.apply_overrides([renamed], saved) == 1 and renamed["lat"] == 36.0
    # Verificar la otra no pisa la primera, y verificar la misma otra vez no la duplica.
    both = _override(monkeypatch, tmp_path, other, saved)
    assert len(both) == 2 and both["manual-1"]["ad"] == mine["ad"]
    assert len(_override(monkeypatch, tmp_path, renamed, both)) == 2


@pytest.mark.parametrize(("pid", "applied"), [("manual-1", 0), ("x1", 1)])
def test_lo_guardado_antes_no_dice_de_que_anuncio_es(pid, applied):
    prop = build_data.to_property(_result(pid))
    old = {"lat": 36.0, "size_m2": 6_000, "verification": {"status": "verificada"}}
    assert build_data.apply_overrides([prop], {pid: old}) == applied


def test_la_web_recibe_todas_las_parcelas_de_la_finca():
    v = {"status": "verificada", "parcels": ["14021A00500012", "14021A00500013"]}
    assert build_data._verification(v)["parcels"] == v["parcels"]


def test_el_panel_html_ensena_lo_que_no_se_pudo_analizar(tmp_path, cfg):
    from solar_agent.dashboard import write_dashboard
    from solar_agent.models import Parcel, ViabilityResult

    bad = ViabilityResult.not_analyzed(Parcel("p", "Olivar", 37.0, -4.5), RuntimeError("caída"))
    path = tmp_path / "d.html"
    write_dashboard([bad], cfg, str(path))
    text = path.read_text(encoding="utf-8")
    assert '"SIN ANALIZAR": 1' in text and "'SIN ANALIZAR':'#64748b'" in text


def test_el_ejemplo_del_localizador_es_lo_que_decide_el_motor():
    """Si esto falla, el motor ha cambiado: python webapp/build_locator_demo.py y revisar la web."""
    import build_locator_demo as demo

    data = demo.build()
    assert [c["accepted"] for c in data["cases"]] == [True, True, False, False]
    assert all(ref.startswith("99999A") for ref in data["parcels"])  # provincia 99: no existe
    assert demo.OUT.read_text(encoding="utf-8") == demo.render(data)


def test_la_web_publicada_lleva_todo_lo_que_carga():
    import re

    html = (ROOT / "webapp" / "index.html").read_text(encoding="utf-8")
    pages = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
    copied = " ".join(line for line in pages.splitlines() if " cp " in line)
    assets = re.findall(r'(?:src|href)="((?:css|js|data)/[^"]+)"', html)
    assets += re.findall(r'content="https://[^"]+/(img/[^"]+)"', html)
    for path in assets:
        if path.endswith("properties.local.js"):
            continue
        assert (ROOT / "webapp" / path).exists(), path
        assert f"webapp/{path}" in copied or f"webapp/{path.split('/')[0]} " in copied, path
