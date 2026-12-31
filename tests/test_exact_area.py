"""Superficies que coinciden con el Catastro metro a metro."""

import pytest

from solar_agent.exact_area import by_chance, is_exact, same_areas
from solar_agent.geo.catastro_atom import CadParcel, Municipality
from solar_agent.textparse import areas_from_text

X, Y = 240_000.0, 4_130_000.0


def _town(*parcels):
    """Un municipio con una parcela cada 100 m: ``(ref, superficie, metros al este)``."""
    made = {}
    for ref, area, east in parcels:
        x = X + east
        box = (x - 10, Y - 10, x + 10, Y + 10)
        made[ref] = CadParcel(ref=ref, area_m2=area, x=x, y=Y, bbox=box, rings=[])
    return Municipality("41016", 30, made)


BIG, NEAR, FAR = "41016A00500025", "41016A00500029", "41016A00700001"


def test_la_unica_que_mide_lo_mismo():
    muni = _town((BIG, 59647.0, 0), (NEAR, 61000.0, 200), (FAR, 90000.0, 9000))
    assert same_areas(muni, 59647, []) == [BIG]
    assert same_areas(muni, 59648, []) == []
    assert same_areas(muni, None, []) == []


def test_no_basta_si_es_redonda_o_hay_dos_iguales():
    assert same_areas(_town((BIG, 59600.0, 0)), 59600, []) == []
    assert same_areas(_town((BIG, 59647.0, 0), (FAR, 59647.0, 9000)), 59647, []) == []
    assert is_exact(59647) and not is_exact(59600) and not is_exact(None)


def test_no_basta_si_por_azar_seria_normal():
    """En un pueblo con muchas fincas de ese tamaño, otra mide lo mismo por casualidad."""
    crowd = [(f"41016A006{i:05d}", 3000.0 + i, 100 * i) for i in range(1, 60)]
    muni = _town((BIG, 3217.0, 0), *crowd)
    assert by_chance(muni.parcels.values(), 3217) > 0.01
    assert same_areas(muni, 3217, []) == []


def test_lejos_del_punto_no_convence(monkeypatch):
    monkeypatch.setattr("solar_agent.exact_area.to_utm", lambda lat, lon, zone: (X + lat, Y))
    muni = _town((BIG, 59647.0, 0), (FAR, 90000.0, 9000))
    assert same_areas(muni, 59647, [], point=(4000, 0)) == [BIG]
    assert same_areas(muni, 59647, [], point=(6000, 0)) == []


def test_el_poligono_antiguo_vale_si_el_catastro_lo_conserva():
    muni = _town((BIG, 59647.0, 0), (NEAR, 61000.0, 200))
    assert same_areas(muni, 59647, [], polygons={5}) == [BIG]
    assert same_areas(muni, 59647, [], polygons={45}) == []
    cat = {NEAR: {"names": ["POLIGONO 45"]}}
    assert same_areas(muni, 59647, [], polygons={45}, cat=cat) == [BIG]


def test_las_partes_de_una_finca():
    muni = _town((BIG, 59647.0, 0), (NEAR, 31013.0, 300), (FAR, 31019.0, 9000))
    assert same_areas(muni, 90660, [59647, 31013]) == [BIG, NEAR]
    assert same_areas(muni, 150000, [59647, 31013]) == []  # no suman lo anunciado
    assert same_areas(muni, 90666, [59647, 31019]) == []  # a 9 km una de otra
    assert same_areas(muni, 90660, [59647]) == []
    assert same_areas(muni, 100000, [59647, 31013, 6913]) == []  # falta la tercera


def test_las_partes_con_el_poligono_no_necesitan_el_punto(monkeypatch):
    monkeypatch.setattr("solar_agent.exact_area.to_utm", lambda lat, lon, zone: (X + lat, Y))
    muni = _town((BIG, 59647.0, 0), (NEAR, 31013.0, 300))
    parts, far = [59647, 31013], (9000, 0)
    assert same_areas(muni, 90660, parts, point=far) == []
    assert same_areas(muni, 90660, parts, point=far, polygons={5}) == [BIG, NEAR]
    assert same_areas(muni, 90660, parts, polygons={7}) == []


def test_en_el_paraje_del_texto_da_igual_el_punto(monkeypatch):
    """El portal puso el punto a 9 km, pero lleva el paraje que nombra el anuncio."""
    monkeypatch.setattr("solar_agent.exact_area.to_utm", lambda lat, lon, zone: (X + lat, Y))
    muni = _town((BIG, 59647.0, 0), (NEAR, 61000.0, 200), (FAR, 90000.0, 9000))
    far = (9000, 0)
    assert same_areas(muni, 59647, [], point=far, named={BIG, NEAR}) == [BIG]
    assert same_areas(muni, 59647, [], point=far, named={NEAR}) == []
    assert same_areas(muni, 59647, [], point=far, named={BIG}, polygons={7}) == []


def test_en_un_paraje_con_muchas_de_ese_tamano_no_basta():
    crowd = [(f"41016A006{i:05d}", 3000.0 + i, 100 * i) for i in range(1, 60)]
    muni = _town((BIG, 3217.0, 0), *crowd)
    assert same_areas(muni, 3217, [], named={BIG, *(ref for ref, _, _ in crowd)}) == []
    assert same_areas(muni, 3217, [], named={BIG}) == [BIG]


def test_la_parte_que_es_casi_toda_la_finca():
    """De dos parcelas anunciadas, la pequeña no está; la grande es el 91 % de la finca."""
    muni = _town((BIG, 87163.0, 0), (NEAR, 31013.0, 300))
    assert same_areas(muni, 95783, [95783, 87163, 87200, 8620]) == [BIG]
    assert same_areas(muni, 120000, [120000, 87163, 32837]) == []  # solo el 73 %
    assert same_areas(muni, 95783, [95783, 87163, 87391]) == []  # ¿cuál de las dos?


def test_las_partes_se_buscan_en_su_poligono():
    """Otra igual a una de las partes no estorba si está en otro polígono."""
    parts = [59647, 31013]
    muni = _town((BIG, 59647.0, 0), (NEAR, 31013.0, 300), (FAR, 31013.0, 9000))
    assert same_areas(muni, 90660, parts) == []
    assert same_areas(muni, 90660, parts, polygons={5}) == [BIG, NEAR]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Parcela 1: 59.647 m²Parcela 2: 31.013 m²El suelo es rústico", [59647, 31013]),
        ("Parcela 15 de 59.647 m² y parcela 16 de 3,1013 ha", [59647, 31013]),
        ("Casa de 120 m² en 5.300 m2; 5.300 m2 de olivar", [5300]),
        ("", []),
    ],
)
def test_todas_las_superficies_del_texto(text, expected):
    assert areas_from_text(text) == expected
