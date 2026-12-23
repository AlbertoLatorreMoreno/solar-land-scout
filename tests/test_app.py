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
