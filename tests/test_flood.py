"""Zonas inundables oficiales: lectura de la respuesta del IGN, sin red."""

from __future__ import annotations

import pytest

from solar_agent.geo import flood

NO_DATA = -3.4028230607370965e38
NAMES = {
    "FluvialT010_IM": NO_DATA,
    "FluvialT100_IM": NO_DATA,
    "FluvialT500_IM": NO_DATA,
    "MarinaT100_IM": NO_DATA,
    "MarinaT500_IM": NO_DATA,
    "SNCZI_MDT_IM": NO_DATA,
}


def answer(**values) -> str:
    """Respuesta del servicio; con ``None``, la lámina no aparece."""
    out = []
    for name, value in {**NAMES, **{f"{k}_IM": v for k, v in values.items()}}.items():
        if value is not None:
            out += [f"Results for FeatureType 'https://ejemplo.test/wms?:{name}':", "-" * 44]
            out += [f"GRAY_INDEX = {value}", "-" * 44]
    return "\n".join(out)


def read(**values) -> dict:
    return flood.classify(flood.parse_feature_info(answer(**values)))


def test_un_numero_positivo_es_el_calado_y_manda_el_periodo_mas_frecuente():
    r = read(FluvialT010=0.4, FluvialT100=1.62, FluvialT500=2.5)
    assert r == {"years": 10, "depth_m": 0.4, "sea": False, "studied": True}


def test_agua_solo_en_quinientos_anos():
    r = read(FluvialT010=999.0, FluvialT100=999.0, FluvialT500=0.3)
    assert (r["years"], r["depth_m"], r["studied"]) == (500, 0.3, True)


def test_el_mar_tambien_cuenta():
    r = read(MarinaT100=0.8, MarinaT500=1.1)
    assert (r["years"], r["sea"]) == (100, True)


def test_999_es_estudiado_y_seco_no_mil_metros_de_agua():
    r = read(FluvialT010=999.0, FluvialT100=999.0, FluvialT500=999.0)
    assert r == {"years": None, "depth_m": None, "sea": False, "studied": True}


def test_con_el_terreno_del_estudio_y_sin_agua_esta_estudiado():
    assert read(FluvialT500=-9999.0, SNCZI_MDT=47.9)["studied"]


@pytest.mark.parametrize("nada", [0.0, -9999.0, NO_DATA])
def test_sin_dato_no_es_seco(nada):
    r = read(FluvialT010=nada, FluvialT100=nada, FluvialT500=nada, SNCZI_MDT=nada)
    assert r == {"years": None, "depth_m": None, "sea": False, "studied": False}


def test_tierra_adentro_el_servicio_no_nombra_las_laminas_del_mar():
    raw = flood.parse_feature_info(answer(MarinaT100=None, MarinaT500=None, SNCZI_MDT=710.7))
    assert raw["sea100"] == raw["sea500"] == flood.NO_DATA
    assert flood.classify(raw)["studied"]


def test_la_consulta_pide_el_pixel_central_en_longitud_latitud():
    p = flood.build_params(37.0, -5.0)
    x0, y0, x1, y1 = map(float, p["BBOX"].split(","))
    assert p["CRS"] == "CRS:84" and x0 < -5.0 < x1 and y0 < 37.0 < y1
    assert (x0 + x1) / 2 == pytest.approx(-5.0) and (y0 + y1) / 2 == pytest.approx(37.0)
    assert p["I"] == p["J"] == (p["WIDTH"] - 1) // 2
    assert p["QUERY_LAYERS"].count("NZ.Flood") == 5


class _Resp:
    def __init__(self, text):
        self.text = text


def test_se_guarda_en_cache_y_no_se_vuelve_a_pedir(cfg, monkeypatch):
    calls = []
    monkeypatch.setattr(
        flood, "http_get", lambda *a, **k: calls.append(1) or _Resp(answer(FluvialT100=1.2))
    )
    first, second = flood.get_flood(37.0, -5.0, cfg), flood.get_flood(37.0, -5.0, cfg)
    assert first == second and len(calls) == 1
    assert first["ok"] and first["years"] == 100 and "MITECO" in first["source"]


def test_una_configuracion_propia_anterior_sin_la_direccion_usa_la_oficial(cfg, monkeypatch):
    official, urls = cfg["apis"].pop("flood_wms"), []
    monkeypatch.setattr(flood, "http_get", lambda url, *a: urls.append(url) or _Resp(answer()))
    assert flood.get_flood(37.0, -5.0, cfg)["ok"]
    assert urls == [official]


@pytest.mark.parametrize("text", ["<html>Acceso denegado</html>", answer(FluvialT100=None)])
def test_una_respuesta_rara_es_un_fallo_no_un_sin_estudiar(cfg, monkeypatch, text):
    calls = []
    monkeypatch.setattr(flood, "http_get", lambda *a, **k: calls.append(1) or _Resp(text))
    assert not flood.get_flood(37.0, -5.0, cfg)["ok"]
    assert "inesperada" in flood.get_flood(37.0, -5.0, cfg)["error"]
    assert len(calls) == 2  # y no se queda en la caché
