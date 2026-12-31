"""Tests del geolocalizador (parseo puro, sin red)."""

import pytest

from solar_agent.config import load_config
from solar_agent.geo.geolocate import (
    geolocate_listing,
    parse_cadastral_refs,
    parse_latlon_hints,
    parse_poligono_parcela,
    written_point,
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


def test_geolocate_fallback_sin_datos():
    # Sin descripción ni RC no hay red: devuelve las coords del anuncio + mensaje.
    cfg = load_config()
    p = Parcel(id="x", title="t", lat=36.72, lon=-4.42, municipality="Málaga")
    res = geolocate_listing(p, cfg)
    assert res["ok"] is False
    assert res["confidence"] == "none"
    assert res["lat"] == 36.72 and res["lon"] == -4.42
    assert "no se pudo localizar" in res["message"].lower()


@pytest.mark.parametrize(
    "text",
    [
        "Coordenadas 36.8694, -4.7440",
        "Coordenadas: 36,8694 -4,7440",
        "https://www.google.com/maps/@36.8694,-4.7440,15z",
        "Está en 36°52'09.8\"N 4°44'38.4\"W, junto al camino",
        "GPS 36.8694 N, 4.7440 O",
        "GPS N 36.8694 W 4.7440",
        "37 fanegas en 36.8694º, -4.7440º",
        "UTM ETRS89 huso 30: X 344.533, Y 4.081.781",
        "Coordenadas UTM X=344533,12 Y=4081781,40",
    ],
)
def test_written_coordinates(text):
    lat, lon = written_point(text)
    assert abs(lat - 36.8694) < 0.001 and abs(lon + 4.744) < 0.001


@pytest.mark.parametrize(
    "text",
    [
        "Superficie 37,125 y 4,500 metros",
        "Precio 344.533 euros, tel. 4.081.781",
        "Una en 36.8694, -4.7440 y otra en 37.1000, -4.2000",
        "Finca de 36.500 O 4.500 metros",
        "",
    ],
)
def test_no_written_coordinates(text):
    assert written_point(text) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Olivar. Transformador en 37.0000, -5.0000. 28.000 m2", None),
        (
            "A 3 km de la subestación 37.0000, -5.0000. Finca en 37.1234, -5.2345",
            (37.1234, -5.2345),
        ),
        ("Coordenadas: 37.1234, -5.2345, a 2 km del pueblo", (37.1234, -5.2345)),
    ],
)
def test_las_coordenadas_de_otra_cosa_no_son_las_de_la_finca(text, expected):
    assert written_point(text) == expected


def test_una_x_de_huelva_sin_huso_es_del_29():
    lat, lon = written_point("UTM X: 690.123 Y: 4.123.456")
    assert 37 < lat < 37.5 and -7 < lon < -6.5
