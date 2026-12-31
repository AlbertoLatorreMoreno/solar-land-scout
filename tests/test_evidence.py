"""Ficha de pruebas y decisión con margen (todo simulado: sin red)."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections import Counter

import pytest
from test_catastro_atom import _parcel

from solar_agent import evidence as ev
from solar_agent.bench import evidence_eval as ee
from solar_agent.bench.dataset import Case
from solar_agent.bench.report import write_report
from solar_agent.bench.runner import run_benchmark
from solar_agent.geo import catastro_atom as atom
from solar_agent.geo.geolocate import _names_and_buildings
from solar_agent.textparse import (
    neighbours_from_text,
    parts_from_text,
    polygon_parcel_from_text,
    polygons_from_text,
    surface_m2_from_text,
)

X, Y = atom.to_utm(37.0, -5.0, 30)
GOLD = "41016A00400056"
TEXT = (
    "RUSTICA: OLIVAR AL SITIO DE LOS POZUELOS. SUPERFICIE: 50 AREAS. LINDA: "
    "NORTE, FINCA DE [PERSONA] ESTE, CAMINO DE LOS POZUELOS."
)
WEIGHTS = {
    "prior": {"municipio": 0.8, "explicita": 0.92, "implicita": 0.5},
    "m": {
        "superficie": {
            "igual": 0.4,
            "<=2%": 0.1,
            "<=10%": 0.2,
            "<=25%": 0.1,
            "<=50%": 0.1,
            ">50%": 0.1,
        },
        "nombre": {"todo": 0.6, "parte": 0.1, "nada": 0.2, "sin_nombre": 0.1},
        "linde": {"si": 0.9, "no": 0.1},
        "cultivo": {"si": 0.6, "no": 0.3, "sin_dato": 0.1},
    },
    "u": {},
}


def _muni(twin: bool = False) -> atom.Municipality:
    """La parcela (50 áreas, junto a un camino) y 40 vecinas de otro tamaño."""
    parts = [
        _parcel(GOLD, X, Y, X + 100, Y + 50),
        _parcel("41016A00409006", X + 100, Y - 50, X + 110, Y + 50),
    ]
    if twin:  # gemela: misma superficie y también junto al camino
        parts.append(_parcel("41016A00400099", X + 110, Y, X + 210, Y + 50))
    for i in range(40):
        x0, y0 = X - 400 + 60 * (i % 8), Y + 200 + 60 * (i // 8)
        parts.append(_parcel(f"41016A004{100 + i:05d}", x0, y0, x0 + 50, y0 + 30))
    zone, parcels = atom.parse_gml("<F>" + "".join(parts) + "</F>")
    return atom.Municipality("41016", zone, parcels)


def _details(ref, cfg=None):
    pozuelos = ref in (GOLD, "41016A00400099")
    return {
        "paraje": "LOS POZUELOS" if pozuelos else "EL CHAPARRAL",
        "names": ["LOS POZUELOS" if pozuelos else "EL CHAPARRAL"],
        "crops": ["OLIVOS SECANO" if pozuelos else "LABOR SECANO"],
        "buildings": [],
    }


@pytest.fixture
def mundo(monkeypatch):
    state = {"muni": _muni(), "anchors": [{"nombre": "Los Pozuelos", "lat": 37.0, "lon": -5.0}]}
    monkeypatch.setattr(ev, "resolve_municipality", lambda cfg, p, m: ("41016" if m else None, m))
    monkeypatch.setattr(ev, "municipality_parcels", lambda cfg, code: state["muni"])
    monkeypatch.setattr(ev, "nga_search", lambda cfg, name, m: state["anchors"])
    monkeypatch.setattr(ev, "nominatim_candidates", lambda cfg, q, limit=5: [])
    monkeypatch.setattr(ev, "cadastral_ref_details", _details)
    return state


def _locate(text, cfg, **kw):
    return ev.locate(text, "BOLLULLOS", "Sevilla", cfg, weights=WEIGHTS, **kw)


# ── Lectores de texto ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ES LA PARCELA NÚMERO DOS DEL POLÍGONO DIECISIETE DEL CATASTRO", [("17", "2", True)]),
        ("PARCELA OCHENTA Y OCHO DEL POLÍGONO DIEZ", [("10", "88", True)]),
        ("parcela número 243 del polígono 8", [("8", "243", True)]),
        ("PARCELA 16 DEL PÓLÍGONO 12", [("12", "16", True)]),
        ("Polígono 20, parcela 113", [("20", "113", True)]),
        ("SITUADA EN DEHESA 20 PARCELA 531 DE MARMOLEJO", [("20", "531", False)]),
        ("compuesta por la parcela nº 13 del plano de parcelación", []),
        ("también llamada polígono C, compuesta por la parcela 104", []),
        ("polígono 22 parcela 54hoya honda", [("22", "54", True)]),  # sin el espacio
        ("polígono 3 parcela 500metros", []),
        ("polígono 3, parcela 5ha", []),
        ("", []),
    ],
)
def test_poligono_y_parcela_en_letra_y_con_erratas(text, expected):
    assert polygon_parcel_from_text(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("polígono 2, parcelas 94, 150 y 151 de Fondón", ["2/94", "2/150", "2/151"]),
        ("parcelas 56 y 59 del polígono 11 de Álora", ["11/56", "11/59"]),
        ("Polígono 7 · Parcelas 53, 54 y 147", ["7/53", "7/54", "7/147"]),
        ("polígono 7parcelas 53,54 y 147", ["7/53", "7/54", "7/147"]),
        ("PARCELAS NÚMEROS 3, 4 Y 5 DEL POLÍGONO DOCE", ["12/3", "12/4", "12/5"]),
        ("Parcela 5 y 24 del Polígono 23", ["23/5", "23/24"]),
        ("(Parcelas 6 del Polígono 47)", ["47/6"]),
        # Cada parcela, con su polígono.
        ("parcela 5 del polígono 8 y parcela 3 del polígono 9", ["8/5", "9/3"]),
        ("polígono 8 parcela 5 y polígono 9 parcela 3", ["8/5", "9/3"]),
        (
            "parcelas 5 y 6 del polígono 1, parcelas 7 y 8 del polígono 2",
            ["1/5", "1/6", "2/7", "2/8"],
        ),
        # La lista acaba donde empieza una medida.
        ("polígono 3, parcelas 5 y 6, 2 km del pueblo", ["3/5", "3/6"]),
        ("polígono 3, parcelas 5, 6 y 1.510 m2", ["3/5", "3/6"]),
        ("polígono 3, parcelas 5, 6, 4,5 ha", ["3/5", "3/6"]),
        ("polígono 3, parcelas 5 y 6000 m²", ["3/5"]),
        ("polígono 3, parcelas 5 y 6 a 2 km", ["3/5", "3/6"]),
        # Un tramo no se sabe leer, y una linde no es la finca.
        ("polígono 3, parcelas 94 a 97", []),
        ("parcelas 94/95 del polígono 3", []),
        ("Linda: norte, camino; sur, parcelas 12 y 13 del polígono 4", []),
        ("Oeste, parcelas 12 y 13 del polígono 4", []),
        ("parcelas colindantes: polígono 2, parcelas 94 y 95", ["2/94", "2/95"]),
    ],
)
def test_varias_parcelas_citadas_juntas(text, expected):
    got = polygon_parcel_from_text(text)
    assert [f"{pol}/{par}" for pol, par, _ in got] == expected
    assert all(explicit for *_, explicit in got)


def test_superficie_con_decimetros_y_sin_confundir_distancias():
    t = "DIECINUEVE MIL SETECIENTOS OCHENTA Y SIETE METROS CON SETENTA DECIMETROS CUADRADOS"
    assert surface_m2_from_text(t) == 19787
    assert surface_m2_from_text("linda a 50 metros con un camino") is None


@pytest.mark.parametrize(
    ("text", "m2"),
    [
        ("trece mil ochocientos cuarenta ycinco metros cuadrados", None),  # antes: 5
        ("0.750 hectáreas", 7_500),  # antes: 750 ha
        ("2 hectáreas. 75 áreas. 50 centiáreas", 27_550),  # antes: 20.000
        ("polígono 12-450 m2", None),  # el 450 no va suelto
    ],
)
def test_la_superficie_no_se_lee_a_mitad_de_un_numero(text, m2):
    assert surface_m2_from_text(text) == m2


@pytest.mark.parametrize(
    ("text", "m2"),
    [
        ("superficie de 43.914, 6 m² de carácter rústico", 43_914.6),
        ("Superficie: 35,000 m² con pozo de agua", 35_000),
        ("extensión de 177,862m².Sumérgete", 177_862),
        ("finca de 3,375 ha", 33_750),  # en hectáreas, la coma sí es decimal
        ("nave de 120,50 m²", 120.5),
        ("CUATRO HERCTAREAS, SETENTA Y CUATRO AREAS, SESENTA CENTIAREAS", 47_460),
        ("DOS MIL DIECINUEVE METROS, TRECE DEC ÍMETROS CUADRADOS", 2019),
        (
            "DOSCIENTAS UNA HECTÁREAS, DE LAS CUALES CORRESPONDEN AL TÉRMINO DE LA CARLOTA, "
            "CUATRO HECTAREAS Y VEINTICINCO ÁREAS",
            42_500,
        ),
        ("12 500 m2", 12_500),
        ("polígono 4 parcela 12 500 m2", 500),
        ("un millón doscientos mil metros cuadrados", 1_200_000),
        ("1,2 millones de m²", 1_200_000),
        ("25 mil m2", 25_000),
        ("dos hectáreas y media", 25_000),
        ("dos y media hectáreas", 25_000),
        ("hectárea y media de olivar", 15_000),
        ("media hectárea", 5_000),
        ("2 has y 3500 m2", 23_500),
        ("2 ha y 300 m2 construidos", 20_000),
        ("45.678 m2 (4,56 ha)", 45_678),
        ("4 ha (39.512 m2) con casa de 120 m2", 39_512),
        ("1-36-71 Ha", 13_671),
        ("1'36 ha", 13_600),
        ("1´36 ha", 13_600),
        ("25.000 mts cuadrados", 25_000),
    ],
)
def test_superficies_escritas_como_en_los_portales(text, m2):
    assert surface_m2_from_text(text) == pytest.approx(m2)


def test_la_superficie_del_anuncio_manda_sobre_la_del_texto():
    text = "Olivar con caseta de 80 m²"
    assert ev.read_clues(text, area_m2=23_000).area_m2 == 23_000
    assert ev.read_clues(text).area_m2 == 80


def test_ficha_del_catastro_con_vias_y_construcciones():
    xml = (
        "<r><rcdnp><rc><pc1>a</pc1><car>0000</car></rc><npa>LAS PUENTEZUELAS</npa></rcdnp>"
        "<rcdnp><rc><car>0001</car></rc><nv>QUILIN</nv><npa>LAS PUENTEZUELAS</npa></rcdnp></r>"
    )
    assert _names_and_buildings(ET.fromstring(xml)) == (
        ["LAS PUENTEZUELAS", "QUILIN"],
        ["INMUEBLE"],
    )
    one = ET.fromstring("<r><npa>SOLANA</npa><lcons><lcd>SANIDAD</lcd></lcons></r>")
    assert _names_and_buildings(one) == (["SOLANA"], ["SANIDAD"])


# ── Niveles ──────────────────────────────────────────────────────────


def test_niveles_de_superficie_y_distancia():
    assert ev.area_level(5000, 5050) == "<=2%" and ev.area_level(20975, 20975) == "igual"
    assert ev.area_level(9000, 5000) == ">50%"
    assert ev.area_level(5000, None) is None
    assert ev.distance_level(250) == "<=250" and ev.distance_level(9000) == ">2000"
    assert ev.distance_level(None) is None


def test_la_superficie_al_metro():
    assert ev.same_to_the_metre(59647.0, 59647) and not ev.same_to_the_metre(59648.0, 59647)
    assert not ev.same_to_the_metre(30000.0, 30000)  # redonda: no se ha copiado del Catastro
    assert not ev.same_to_the_metre(None, None)
    assert ev._same_ratio(500) == 1.0 and 70 < ev._same_ratio(59647) < 80


def test_nivel_del_nombre():
    words = ev.read_clues("PAGO DEL ZORILLO Y CAMINO VIEJO DE ROTA", "ROTA DEL MAR").words
    assert ev.name_level(["ZORRILLO EL"], words) == "todo"  # tolera una errata
    assert ev.name_level(["CAMINO DE ROTA"], words) == "nada"  # ROTA es aquí el municipio
    assert ev.name_level(["CAMINO"], words) == "parte"  # genérico: no identifica
    assert ev.name_level(["ZORRILLO ALTO", "QUILIN"], words) == "todo"
    assert ev.name_level(["CERRO GORDO ZORRILLO"], words) == "parte"
    assert ev.name_level(["NC"], words) == "sin_nombre"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Pol 23, parc 12", [("23", "12", True)]),
        ("Pol. 23, par. 12", [("23", "12", True)]),
        ("Polígono: 5 / Parcela: 7", [("5", "7", True)]),
        ("Poligono n 5 Parcela n 7", [("5", "7", True)]),
        ("Parcela catastral número 118 del polígono 4", [("4", "118", True)]),
        ("Polígono 5, parcela 7 y 8.", [("5", "7", True), ("5", "8", True)]),
        ("Polígono 5, parcela 7 y 36 olivos", [("5", "7", True)]),
        ("Polígono 2, 47. Bonita finca", [("2", "47", False)]),
        ("Diseminado 27. Polígono 8., 6. Conoce", [("8", "6", False)]),
        ("Polígono 17 Ejido, 31. Buena finca", [("17", "31", False)]),
        ("Polígono 2, 47 ha de olivar", []),
        ("Finca de recreo. Polígono 2, 47.", []),
        ("El pol 3 de atletismo", []),
    ],
)
def test_citas_como_las_escriben_los_portales(text, expected):
    assert polygon_parcel_from_text(text) == expected


SPLIT = (
    "RUSTICA. HAZA DE DOS HECTAREAS: 1,0040 HA SE DESTINAN A LABOR DE "
    "SECANO, 0,6 HECTAREAS DE FRUTALES Y EL RESTO A OLIVAR DE SECANO."
)


def test_reparto_por_cultivos():
    assert parts_from_text(SPLIT) == [
        (10040.0, "labor de secano"),
        (6000.0, "frutales"),
        (None, "olivar de secano"),
    ]
    assert parts_from_text("El resto es de viña")[0] == (None, "vina")
    split = ev.crop_split(SPLIT, 20000)
    assert split == pytest.approx({"labor": 0.502, "frutal": 0.3, "olivar": 0.198})
    assert ev.crop_split(SPLIT, 15000) == {}  # las partes pasan del total
    # Sin «el resto», tienen que sumar la finca entera.
    assert ev.crop_split("2 ha de viña y 1 ha de olivar", 40000) == {}
    assert ev.crop_split("2 ha de viña y 1 ha de olivar", 30000).keys() == {"vina", "olivar"}
    assert ev.crop_split("4 ha de olivar, resto de la finca matriz", 50000) == {}
    assert ev.crop_split(SPLIT, None) == {}
    assert ev.crop_split(f"{SPLIT} LINDA CON 3 HA DE VIÑA.", 20000) == split


def _crops(labor, fruit, olive):
    areas = {"LABOR REGADÍO": labor, "FRUTALES REGADÍO": fruit, "OLIVOS REGADÍO": olive}
    return {"names": ["LA VEGA"], "crops": list(areas), "buildings": [], "crop_areas": areas}


def test_la_unica_con_el_mismo_reparto_de_cultivos(cfg, mundo, monkeypatch):
    mine, other, far = "41016A00400001", "41016A00400002", "41016A00400003"
    parts = [_parcel(r, X, Y + 300 * i, X + 200, Y + 300 * i + 100)
             for i, r in enumerate((mine, other))]  # fmt: skip
    parts.append(_parcel(far, X, Y + 900, X + 200, Y + 1100))  # el doble de grande
    zone, parcels = atom.parse_gml("<F>" + "".join(parts) + "</F>")
    mundo["muni"] = atom.Municipality("41016", zone, parcels)
    cat = {
        mine: _crops(9540, 5700, 3760),  # el Catastro mide algo menos, en la misma proporción
        other: _crops(5000, 5000, 10000),
        far: _crops(20080, 12000, 7920),
    }
    monkeypatch.setattr(ev, "cat_municipality", lambda cfg, code: cat)
    res = _locate(SPLIT, cfg, area_m2=20000)
    assert res["status"] == "aceptada" and res["group"] == [mine]
    assert res["group_from"] == "cultivos"
    # Si las superficies al metro señalan otras, no se elige.
    with monkeypatch.context() as m:
        m.setattr(ev, "same_areas", lambda *a, **k: [other, far])
        assert _locate(SPLIT, cfg, area_m2=20000)["status"] == "ambigua"
    # Con otra igual ya no se sabe cuál es; y con dos cultivos coinciden muchas por azar.
    cat[other] = cat[mine]
    assert "group" not in _locate(SPLIT, cfg, area_m2=20000)
    cat[other] = _crops(5000, 5000, 10000)
    two = "1,2 HA DE LABOR Y 0,8 HA DE OLIVAR"
    cat[mine] = _crops(12000, 0, 8000)
    assert ev.crop_split(two, 20000) and "group" not in _locate(two, cfg, area_m2=20000)


def test_el_reparto_no_vale_lejos_del_punto(monkeypatch):
    zone, parcels = atom.parse_gml(f"<F>{_parcel(GOLD, X, Y, X + 200, Y + 100)}</F>")
    muni, cat = atom.Municipality("41016", zone, parcels), {GOLD: _crops(10040, 6000, 3960)}
    clues = ev.read_clues(SPLIT, area_m2=20000)
    assert ev.same_split(muni, cat, clues) == [GOLD]
    assert ev.same_split(muni, {}, clues) == ev.same_split(muni, None, clues) == []
    clues.signals = ev.signals.Signals(point=(37.2, -5.0), point_kind="exacto")
    assert ev.same_split(muni, cat, clues) == []


def _ringed(*mine) -> atom.Municipality:
    """Las parcelas ``mine`` (número, x0, x1) en fila, con la 21, 22, 23 y 24 alrededor."""
    end = max(x1 for _, _, x1 in mine)
    parts = [_parcel(f"41016A004{n:05d}", X + x0, Y, X + x1, Y + 50) for n, x0, x1 in mine]
    parts += [
        _parcel("41016A00400021", X, Y + 50, X + end, Y + 90),
        _parcel("41016A00400022", X, Y - 40, X + end, Y),
        _parcel("41016A00400023", X - 30, Y, X, Y + 50),
        _parcel("41016A00400024", X + end, Y, X + end + 30, Y + 50),
    ]
    zone, parcels = atom.parse_gml("<F>" + "".join(parts) + "</F>")
    return atom.Municipality("41016", zone, parcels)


RING = (
    "Linda: norte, parcela 21 del polígono 4; sur, parcela 22 del polígono 4; "
    "este, parcela 24 del polígono 4; oeste, parcela 23 del polígono 4."
)


def test_la_finca_que_rodean_las_vecinas_citadas(cfg, mundo):
    mundo["muni"] = _ringed((7, 0, 100))
    res = _locate("Tierra calma. " + RING, cfg, area_m2=5100)
    assert res["status"] == "aceptada" and res["group"] == ["41016A00400007"]
    assert res["group_from"] == "linderos"
    # Con otra superficie, o con dos vecinas, no basta.
    assert "group" not in _locate("Tierra calma. " + RING, cfg, area_m2=9000)
    two = "Linda: norte, parcela 21 del polígono 4; sur, parcela 22 del polígono 4."
    assert "group" not in _locate("Tierra calma. " + two, cfg, area_m2=5100)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Poligono 37. OLIVAR DE SECANO EN VENTA", {37}),
        ("Diseminado Poligono 45. Vendo olivar", {45}),
        ("poligono, 7. Vendemos tres fincas", {7}),
        ("Polígono 3, 4 y 5.", {3, 4, 5}),
        ("Junto al polígono 5", set()),
        ("A 5 minutos del polígono 2", set()),
        ("polígono 3 industrial", set()),
        ("poligono 9 parce3la 138 Camino s/n", {9}),
        ("Polígono 5, parcela 7", set()),  # ya se busca por la parcela
        ("Terreno en el polígono industrial 3", set()),
        ("Polígono, km 23", set()),
        ("Linda con fincas del polígono 8.", set()),
    ],
)
def test_el_poligono_sin_la_parcela(text, expected):
    assert polygons_from_text(text) == expected


def test_una_referencia_que_no_existe_tampoco_deja_aceptar_otra(cfg, mundo):
    land = "Olivar al sitio de Los Pozuelos, linda con camino. Ref. catastral 41016A00900777."
    assert _locate(land, cfg, area_m2=5000)["status"] == "ambigua"


def test_el_punto_solo_no_senala_una_casa():
    assert not ev._measured({"punto": "dentro", "clase": "urbana"})
    assert ev._measured({"superficie": ">50%", "punto": "dentro", "forma": ">=0.90"})


def test_el_punto_no_suple_a_una_superficie_distinta():
    assert not ev._measured({"superficie": "<=25%", "punto": "dentro", "paraje": "dentro"})
    assert ev._measured({"superficie": "<=10%"}) and ev._measured({"punto": "dentro"})
    assert not ev._measured({"paraje": "dentro"})


def _identical(zone: str) -> str:
    """Estado de una finca cuya superficie coincide al metro, según lo lejos que esté."""
    top = ev.Candidate("41016A00400056", 59647.0, None)
    top.levels = {"superficie": "igual", "zona": zone, "identica": "si"}
    d = ev.Dossier("ok", [top], zone=5000, features=["superficie", "zona"], text_area=59647.0)
    d.zone_counts = {
        "superficie": Counter({"igual": 1, ">50%": 4999}),
        "zona": Counter({zone: 50, ">5000": 4950}),
    }
    d.rest = [([">50%", ">5000"], 4999)]
    return ev.decide(d)["status"]


def test_la_superficie_identica_solo_basta_cerca_del_punto():
    assert _identical("<=1000") == "aceptada"
    assert _identical("<=2500") == "ambigua"


def test_el_banco_de_pruebas_lee_las_mismas_pistas():
    from solar_agent.bench.evidence_eval import lot_clues

    clues = lot_clues({"text": "Polígono 37. Finca de olivar.", "municipality": "Utrera"})
    assert clues.signals.polygons == {37}


def test_el_poligono_solo_distingue_entre_gemelas(cfg, mundo, monkeypatch):
    monkeypatch.setattr(ev, "cadastral_ref_details", lambda ref, cfg=None: _details(GOLD))
    twin = _parcel("41016A00900056", X + 110, Y, X + 210, Y + 50)
    far = "".join(
        _parcel(f"41016A009{i + 100:05d}", X + 60 * i, Y + 900, X + 60 * i + 50, Y + 930)
        for i in range(40)
    )
    parts = atom.parse_gml(f"<F>{twin}{far}</F>")[1]
    mundo["muni"] = atom.Municipality("41016", 30, {**_muni().parcels, **parts})
    land = "Olivar al sitio de Los Pozuelos, linda con camino."
    assert _locate(land, cfg, area_m2=5000)["status"] == "ambigua"
    for number, ref in ((4, GOLD), (9, "41016A00900056")):
        top = _locate(f"Polígono {number}. " + land, cfg, area_m2=5000)["ranking"][0]
        assert top["ref"] == ref and top["levels"]["poligono"] == "si"


def test_si_cita_una_parcela_que_no_existe_no_se_acepta_otra(cfg, mundo):
    land = "Olivar al sitio de Los Pozuelos, linda con camino."
    assert _locate(land, cfg, area_m2=5000)["ranking"][0]["ref"] == GOLD
    assert _locate(land, cfg, area_m2=5000)["status"] == "aceptada"
    res = _locate(land + " Polígono 9, parcela 77.", cfg, area_m2=5000)
    assert res["status"] == "ambigua" and res["ranking"][0]["ref"] == GOLD


def test_las_vecinas_pueden_rodear_dos_parcelas(cfg, mundo):
    mundo["muni"] = _ringed((7, 0, 60), (8, 60, 100))
    res = _locate("Tierra calma. " + RING, cfg, area_m2=5000)
    assert res["group"] == ["41016A00400007", "41016A00400008"]


def test_una_vecina_sin_su_poligono_no_cuenta():
    assert neighbours_from_text("Linda: norte, parcela 13 del plano; sur, parcela 12.") == []
    assert neighbours_from_text(RING)[0] == ("4", "21") and len(neighbours_from_text(RING)) == 4
    assert neighbours_from_text("Es la parcela 5 del polígono 4.") == []


def test_un_cultivo_no_es_un_paraje():
    for text, level in (
        ("Terreno de olivar de 3 ha en Baena", "parte"),
        ("Rústica al sitio de El Olivar, de 3 ha", "todo"),
    ):
        clues = ev.read_clues(text)
        assert ev.name_level(["EL OLIVAR"], clues.words, clues.said) == level
    clues = ev.read_clues("Olivar en Los Pozuelos")
    assert ev.name_level(["OLIVAR POZUELOS"], clues.words, clues.said) == "todo"


def test_nivel_del_cultivo():
    vina = ev.read_clues("PEDAZO DE TIERRA PLANTADO DE VIÑA").crops
    assert vina == {"vina"}
    assert ev.crop_level(["VIÑA SECANO"], vina) == "si"
    assert ev.crop_level(["PASTOS"], vina) == "no"
    assert ev.crop_level([], vina) == "sin_dato"
    assert ev.crop_level(["PASTOS"], set()) is None
    # El CAT y la web nombran distinto lo mismo; sin régimen, ni a favor ni en contra.
    assert ev.crop_level(["PASTIZAL"], {"pastos"}) == "si"
    assert ev.crop_level(["ALMENDROS"], {"secano"}) == "sin_dato"
    assert ev.crop_level(["HUERTA REGADÍO"], {"secano"}) == "no"
    assert ev.crop_level(["ALMENDROS"], {"secano", "vina"}) == "no"


# ── Decisión ─────────────────────────────────────────────────────────


def test_acepta_la_parcela_que_destaca(cfg, mundo):
    res = _locate(TEXT, cfg)
    top = res["ranking"][0]
    assert res["status"] == "aceptada" and top["ref"] == GOLD and top["p"] >= 0.9
    why = " ".join(ev.explain(top))
    assert "LOS POZUELOS" in why and "camino" in why
    assert sum(r["p"] for r in res["ranking"]) + res["p_none"] <= 1.001


def test_dos_gemelas_quedan_ambiguas(cfg, mundo):
    mundo["muni"] = _muni(twin=True)
    res = _locate(TEXT, cfg)
    assert res["status"] == "ambigua"
    assert {r["ref"] for r in res["ranking"][:2]} == {GOLD, "41016A00400099"}
    assert res["ranking"][0]["p"] == pytest.approx(res["ranking"][1]["p"], abs=0.02)


def test_sin_pistas_o_sin_municipio_no_responde(cfg, mundo):
    mundo["anchors"] = []
    assert _locate("OLIVAR DE SECANO", cfg)["status"] == "sin_pistas"
    assert ev.locate("x", "", "", cfg, weights=WEIGHTS)["status"] == "sin_municipio"


def test_superficie_identica_sin_toponimo(cfg, mundo):
    mundo["anchors"] = []
    res = _locate("OLIVAR EN LOS POZUELOS DE 50 AREAS, CON CAMINO", cfg)
    top = res["ranking"][0]
    assert top["ref"] == GOLD and top["levels"]["superficie"] == "igual"
    assert "distancia" not in top["levels"] and len(res["ranking"]) == ev.SHORTLIST_NO_ANCHOR
    assert "superficie 5.000 m² (casi nada de diferencia con la del texto)" in " ".join(
        ev.explain(top)
    )


def test_no_se_busca_fuera_lo_que_puede_ser_una_persona(cfg, mundo, monkeypatch):
    asked = []
    monkeypatch.setattr(ev, "nga_search", lambda cfg, name, *a: asked.append(name) or [])
    monkeypatch.setattr(
        ev, "nominatim_candidates", lambda cfg, q, limit=5: asked.append(q.split(",")[0]) or []
    )
    text = "Olivar al sitio de LOS POZUELOS. Propietario llamado Eusebio Gil Mora."
    ev.locate(text, "BOLLULLOS DE LA MITACION", "Sevilla", cfg, area_m2=5000)
    ev.find_anchors(cfg, ["[PERSONA] y otros"], "Ronda", "Málaga", None)
    assert set(asked) == {"POZUELOS"}


def test_poligono_y_parcela_citados_sin_ancla(cfg, mundo):
    mundo["anchors"] = []
    res = _locate("PARCELA CINCUENTA Y SEIS DEL POLIGONO CUATRO, DE 50 AREAS", cfg)
    assert res["status"] == "aceptada" and res["ranking"][0]["ref"] == GOLD
    assert "polígono y parcela" in ev.explain(res["ranking"][0])[0]


def test_varias_parcelas_citadas_que_suman_la_superficie(cfg, mundo):
    mundo["anchors"] = []
    # 50 áreas (la 56) + 15 (la 105) + 15 (la 106) = 80 áreas.
    text = (
        "Finca de {} áreas: polígono 4 parcela 56, polígono 4 parcela 105 y polígono 4 parcela 106"
    )
    res = _locate(text.format("80"), cfg)
    assert res["status"] == "aceptada" and res["ranking"][0]["ref"] == GOLD
    assert res["group"] == [GOLD, "41016A00400105", "41016A00400106"]
    # Si no suman lo que dice el anuncio, no se da por bueno el conjunto.
    assert "group" not in _locate(text.format("120"), cfg)


def test_una_cita_con_todo_en_contra_no_se_acepta(cfg, mundo):
    mundo["anchors"] = []
    # Existe, pero es de 15 áreas, no de 9 ha, y ni el paraje ni el cultivo cuadran.
    res = _locate("OLIVAR EN LOS POZUELOS, PARCELA 105 DEL POLIGONO 4, DE 9 HECTAREAS", cfg)
    assert res["ranking"][0]["ref"] == "41016A00400105" and res["status"] == "ambigua"


def test_el_catastro_caido_no_inventa_pruebas(cfg, mundo, monkeypatch):
    monkeypatch.setattr(ev, "cadastral_ref_details", lambda ref, cfg: None)
    top = _locate(TEXT, cfg)["ranking"][0]
    assert "nombre" not in top["levels"] and "superficie" in top["levels"]


def test_lo_no_preseleccionado_tambien_cuenta():
    d = ev.Dossier("ok", [ev.Candidate("A", 1, 10.0, levels={"superficie": "<=2%"})], zone=10,
                   zone_counts={"superficie": {"<=2%": 10}})  # fmt: skip
    alone = ev.decide(d, WEIGHTS)["ranking"][0]["p"]
    d.rest = [(["<=2%", None, None], 9)]  # nueve gemelas fuera de la preselección
    assert ev.decide(d, WEIGHTS)["ranking"][0]["p"] < alone


# ── Ajuste y validación cruzada ──────────────────────────────────────


def _rec(i: int, muni: str, hit: bool = True) -> dict:
    ref = f"41016A00400{i:03d}"
    good = ev.Candidate(ref, 1, 100.0, levels={"superficie": "<=2%", "nombre": "todo"})
    bad = [
        ev.Candidate(f"B{i}{j}", 1, 100.0, levels={"superficie": ">50%", "nombre": "nada"})
        for j in range(20)
    ]
    d = ev.Dossier("ok", [good, *bad], zone=21, zone_counts={"superficie": {"<=2%": 1, ">50%": 20}})
    gold = (
        good if hit else ev.Candidate("X", 1, None, levels={"superficie": ">50%", "nombre": "nada"})
    )
    return {"case_id": f"L{i}", "municipality": muni, "gold": gold.ref, "gold_cand": gold,
            "dossier": d, "name_zone": {"todo": 1, "nada": 99}}  # fmt: skip


def test_el_ajuste_aprende_que_pesa():
    w = ee.fit([_rec(i, f"M{i}") for i in range(10)])
    assert w["m"]["nombre"]["todo"] > 0.8 > 0.2 > w["u"]["nombre"]["todo"]
    assert w["prior"]["municipio"] == pytest.approx(11 / 12, abs=0.001)
    for f, lv in w["m"].items():
        assert sum(lv.values()) == pytest.approx(1, abs=0.01), f


def test_el_nombre_no_se_ajusta_con_las_candidatas():
    """Sin CAT solo se conoce el nombre de las candidatas, y casi todas lo llevan
    porque se eligieron por estar cerca de ese paraje: no sirven de referencia."""
    with_cat = _rec(0, "A")
    without = _rec(1, "B")
    del without["name_zone"]
    for c in without["dossier"].candidates:
        c.levels["nombre"] = "todo"
    w = ee.fit([with_cat, without])
    assert w["u"]["nombre"]["todo"] == pytest.approx(0.01, abs=0.01)
    # La correcta de un municipio con CAT enseña aunque allí decida ``paraje``.
    del with_cat["gold_cand"].levels["nombre"]
    assert ee.fit([with_cat])["m"]["nombre"]["todo"] == pytest.approx(0.25)
    with_cat["name_gold"] = "todo"
    assert ee.fit([with_cat])["m"]["nombre"]["todo"] == pytest.approx(0.5)


def test_con_cat_la_ficha_de_la_web_no_repite_el_nombre():
    clues = ev.read_clues("Olivar en Los Pozuelos", "BOLLULLOS")
    det = _details(GOLD)
    for from_cat in (False, True):
        c = ev.Candidate(GOLD, 1)
        ev.add_details(c, det, clues, from_cat)
        assert ev.has_details(c) and ("nombre" in c.levels) is not from_cat
    assert ev.Dossier("ok", zone_counts={"construida_no": {"si": 1}}).from_cat
    assert not ev.Dossier("ok", zone_counts={"superficie": {"igual": 1}}).from_cat


def test_la_validacion_cruzada_excluye_el_municipio(monkeypatch):
    recs = [_rec(0, "A"), _rec(1, "A"), _rec(2, "B")]
    seen = []
    real = ee.fit
    monkeypatch.setattr(ee, "fit", lambda rs: seen.append([r["case_id"] for r in rs]) or real(rs))
    rows = ee.cross_validate(recs)
    assert seen == [["L2"], ["L0", "L1"]] and len(rows) == 3


def test_fichas_ida_y_vuelta_y_resumen(tmp_path):
    recs = [_rec(i, f"M{i}", hit=i % 3 > 0) for i in range(9)]
    for r in recs:  # todas con su ficha ya mirada: no hay que pedir nada
        for c in [*r["dossier"].candidates, r["gold_cand"]]:
            c.levels["construida_no"] = "no"
    ee.save_dossiers(recs, tmp_path / "fichas.jsonl")
    back = ee.load_dossiers(tmp_path / "fichas.jsonl")
    assert back[0]["dossier"].candidates[0] == recs[0]["dossier"].candidates[0]
    assert ee.fit(back) == ee.fit(recs)
    run_dir, _, missing = ee.run_evidence([], {}, tmp_path, reuse=str(tmp_path))
    assert missing == (0, 9 * 21 + 9)  # las candidatas y la correcta de cada lote
    md = (run_dir / "resumen.md").read_text(encoding="utf-8")
    assert "| 0.90 |" in md and "Calibración" in md
    json.loads((run_dir / "decisiones.jsonl").read_text(encoding="utf-8").splitlines()[0])


# ── Como sistema del benchmark ───────────────────────────────────────


def test_sistema_pruebas_acepta_o_propone_tres(cfg, mundo, monkeypatch, tmp_path):
    monkeypatch.setattr(ev, "default_weights", lambda: WEIGHTS)
    lote = Case(id="L", url="", tags={"split": "test"}, gold={"ref_catastral": GOLD},
                input={"text": TEXT, "municipality": "BOLLULLOS", "province": "Sevilla"})  # fmt: skip

    def run(run_id):
        run_dir = run_benchmark([lote], ["pruebas"], cfg, tmp_path, run_id=run_id)
        assert not (run_dir / "errors.jsonl").read_text(encoding="utf-8")
        row = json.loads((run_dir / "results.jsonl").read_text(encoding="utf-8"))
        return row, write_report(run_dir)["systems"][0]

    row, summary = run("unica")
    assert row["grades"]["locate"] == "correct" and row["pred"]["ref_catastral"] == GOLD
    assert summary["found"] == 1.0

    mundo["muni"] = _muni(twin=True)  # dos iguales: se abstiene y las propone
    row, summary = run("gemelas")
    assert row["grades"] == {"locate": "abstain", "score": 0, "review": True}
    assert not row["pred"]["ref_catastral"] and len(row["pred"]["candidates"]) == 3
    assert summary["found"] == 0.0


def test_lo_que_el_texto_no_cita_no_gana_a_lo_que_cita():
    # Caso real: el punto «exacto» del portal cae en otra parcela, a más de un kilómetro.
    def dossier(cited: str, area: float) -> ev.Dossier:
        far, near = {"punto": ">1000"}, {"punto": "dentro", "superficie": "igual"}
        return ev.Dossier(
            "ok",
            [
                ev.Candidate("OTRA", 1_100.0, levels=near),
                ev.Candidate("B", 600.0, direct=cited, levels=far),
                ev.Candidate("C", 400.0, direct=cited, levels=far),
            ],
            zone=5000,
            zone_counts={
                "punto": Counter({">1000": 4999, "dentro": 1}),
                "superficie": Counter({">50%": 4999, "igual": 1}),
            },
            text_area=area,
        )

    assert ev.decide(dossier("", 1000.0), WEIGHTS)["status"] == "aceptada"  # sin citas, vale
    both = ev.decide(dossier("explicita", 1000.0), WEIGHTS)
    assert both["status"] == "aceptada" and both["group"] == ["B", "C"]
    # Si las citadas no suman lo anunciado, no se sabe quién tiene razón.
    mismatch = ev.decide(dossier("explicita", 5000.0), WEIGHTS)
    assert mismatch["ranking"][0]["ref"] == "OTRA" and mismatch["ranking"][0]["p"] >= 0.9
    assert mismatch["status"] == "ambigua" and "group" not in mismatch


def test_que_no_conste_el_cultivo_no_es_una_prueba():
    """Donde casi todas lo tienen, no constar es raro, y le daba la finca a una casa."""
    counts = {"si": 5000, "no": 5000}
    assert ev._ratio("cultivo", "sin_dato", counts, WEIGHTS) == 1.0
    assert (
        ev._ratio("cultivo", "si", counts, WEIGHTS)
        > 1
        > ev._ratio("cultivo", "no", counts, WEIGHTS)
    )


@pytest.mark.parametrize(
    ("text", "m2"),
    [("Superficie total: 14.206 m²El terreno", 14206), ("20,477 m2Pozo", 20477), ("5 m21", None)],
)
def test_metros_pegados_a_la_frase_siguiente(text, m2):
    assert surface_m2_from_text(text) == m2
