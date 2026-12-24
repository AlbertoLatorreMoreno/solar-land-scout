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


def test_boton_verificar_ubicacion_usa_el_verificador(monkeypatch):
    from dataclasses import replace

    import server

    from solar_agent.models import ViabilityResult

    prop = {"id": "x1", "title": "Olivar", "lat": 37.0, "lon": -4.5, "size_m2": 50_000,
            "municipality": "Baena", "source": "manual", "score": 66.0, "verdict": "REVISAR",
            "candidate": ["N1"], "notes": []}  # fmt: skip
    monkeypatch.setattr(server, "_load_props", lambda: [prop])
    monkeypatch.setattr(server, "_props_path", lambda: build_data.PUBLIC_OUT)  # no persiste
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
    csv.write_text("id,descripcion\nx1,Olivar en Talegon.\n", encoding="utf-8")
    monkeypatch.setattr(server, "EXTRA_CSVS", [str(csv)])
    assert verify()["ok"]
    assert prop["provisional"] is not firm
    assert not any("Sin el texto del anuncio" in n for n in prop["notes"])
