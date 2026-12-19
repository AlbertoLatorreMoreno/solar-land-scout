"""Tests del geolocalizador (parseo puro, sin red)."""

from solar_agent.config import load_config
from solar_agent.geo.geolocate import (
    geolocate_listing,
    parse_cadastral_refs,
    parse_latlon_hints,
    parse_poligono_parcela,
)
from solar_agent.models import Parcel


def test_parse_ref_catastral():
    txt = "Finca rústica. Referencia catastral 29012A02200223. Buen acceso."
    refs = parse_cadastral_refs(txt)
    assert "29012A02200223" in refs


def test_parse_ref_catastral_con_espacio():
    # RC partida en sus dos mitades (pc1 pc2), como suele pegarse.
    refs = parse_cadastral_refs("RC: 29012A0 2200223 en el registro")
    assert "29012A02200223" in refs


def test_parse_ref_20_se_normaliza_a_14():
    refs = parse_cadastral_refs("ref 29012A015000090000UI catastro")
    assert "29012A01500009" in refs  # truncada a la referencia de parcela (14)


def test_parse_poligono_parcela_ambos_ordenes():
    assert ("22", "223") in parse_poligono_parcela("Polígono 22, parcela 223")
    assert ("22", "223") in parse_poligono_parcela("Parcela 223 del polígono 22")
    assert parse_poligono_parcela("sin datos de catastro aquí") == []


def test_parse_latlon_hint_andalucia():
    hints = parse_latlon_hints("Coordenadas del mapa: 36.8694, -4.7440")
    assert any(abs(la - 36.8694) < 1e-4 and abs(lo + 4.7440) < 1e-4 for la, lo in hints)


def test_vision_desactivada_devuelve_vacio():
    cfg = load_config()
    cfg.setdefault("geolocate", {})["enable_vision"] = False
    from solar_agent.geo.geolocate import vision_extract_location

    assert vision_extract_location(["http://x/foto.jpg"], cfg) == {}


def test_vision_sin_imagenes_devuelve_vacio():
    cfg = load_config()
    from solar_agent.geo.geolocate import vision_extract_location

    assert vision_extract_location(None, cfg) == {}
    assert vision_extract_location([], cfg) == {}


def test_geolocate_fallback_sin_datos():
    # Sin descripción ni RC no hay red: devuelve las coords del anuncio + mensaje.
    cfg = load_config()
    p = Parcel(id="x", title="t", lat=36.72, lon=-4.42, municipality="Málaga")
    res = geolocate_listing(p, cfg)
    assert res["ok"] is False
    assert res["confidence"] == "none"
    assert res["lat"] == 36.72 and res["lon"] == -4.42
    assert "no se pudo localizar" in res["message"].lower()
