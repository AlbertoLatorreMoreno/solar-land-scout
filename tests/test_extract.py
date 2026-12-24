"""Extractores por reglas (v1 = versión 2.1.0, v2 = mejorada) con un Catastro falso."""

from __future__ import annotations

import pytest

from solar_agent.agents import Listing
from solar_agent.agents import tools as tools_mod
from solar_agent.agents.extract import (
    RulesV1,
    RulesV2,
    class_from_text,
    refs_from_text,
    surface_m2_from_text,
    words_to_number,
)
from solar_agent.sources.boe import surface_from_text


@pytest.mark.parametrize(
    "text, m2",
    [
        ("una hectárea, treinta y seis áreas, setenta y una centiáreas", 13671),
        ("RÚSTICA: finca de 1 ha 36 a 71 ca", 13671),
        ("SUPERFICIE 5 HECTAREAS, 6 AREAS, 17 CENTIAREAS", 50617),
        ("de cabida treinta y seis áreas y setenta y una centiáreas", 3671),
        ("superficie de 2,5 ha con una casa de 120 m2", 25000),
        ("vivienda de 90 m² construidos sobre parcela de 500 m²", 500),
        ("Superficie: 25.000,00 m2", 25000),
        ("terreno de 12.500 metros cuadrados a 500 metros de la carretera", 12500),
        ("lotes 1 a 3: finca de dieciséis hectáreas", 160000),
    ],
)
def test_superficie_en_espanol(text, m2):
    assert surface_m2_from_text(text) == pytest.approx(m2)


def test_superficie_no_confunde_el_verbo_haber():
    t = "Juicio en el que ha sido dictada. En 2019 ha sido inscrita la finca."
    assert surface_m2_from_text(t) is None
    # La versión 2.1.0 sí lo confundía: «2019 ha» → 2.019 hectáreas.
    assert surface_from_text(t) == 20_190_000


def test_numeros_en_letra():
    assert words_to_number("dos mil quinientos") == 2500
    assert words_to_number("setenta y una") == 71
    assert words_to_number("dieciséis") == 16
    assert words_to_number("olivar") is None


@pytest.mark.parametrize(
    "text, expected",
    [
        ("URBANA: Vivienda en calle Mayor", False),
        ("FINCA RÚSTICA con vivienda", True),
        ("Olivar a 2 km del casco urbano", True),
        ("Terreno de secano apto para huerto solar", True),
        ("Plaza de garaje en sótano", False),
        ("Parcela de terreno", None),
    ],
)
def test_clase_desde_el_texto(text, expected):
    assert class_from_text(text) is expected


def test_referencias_con_separadores():
    refs = refs_from_text("Ref. 29094A008 00243 y 29094-A-008-00244; urbana 9872023VH5797S0001WX")
    assert refs == ["29094A00800243", "29094A00800244", "9872023VH5797S"]


class FakeCatastro:
    """Un Catastro con una sola parcela rústica: 14021A00500012 (Baena)."""

    REF = "14021A00500012"

    def __init__(self):
        self.polpar_calls = []

    def details(self, rc, cfg):
        if rc != self.REF:
            return None
        return {
            "ref": rc, "cls": "RU", "municipality": "BAENA", "province": "CORDOBA",
            "use": "Agrario", "surface_m2": 13671.0, "poligono": "5", "parcela": "12",
            "paraje": "TALEGON", "crops": ["OLIVOS SECANO"], "address": "",
        }  # fmt: skip

    def coords(self, rc, cfg):
        return {"lat": 37.6, "lon": -4.3} if rc == self.REF else None

    def polpar(self, prov, muni, pol, par, cfg):
        self.polpar_calls.append((prov, muni, pol, par))
        return self.REF if (prov, muni, pol, par) == ("CORDOBA", "BAENA", "5", "12") else None


@pytest.fixture
def catastro(monkeypatch):
    fake = FakeCatastro()
    monkeypatch.setattr(tools_mod, "cadastral_ref_details", fake.details)
    monkeypatch.setattr(tools_mod, "cadastral_ref_to_coords", fake.coords)
    monkeypatch.setattr(tools_mod, "poligono_parcela_to_ref", fake.polpar)
    return fake


LISTING = Listing(
    text="RUSTICA: olivar en el paraje Talegón, parcela 12 del polígono 5, de una hectárea, "
    "treinta y seis áreas y setenta y una centiáreas.",
    municipality="Baena",
    province="Córdoba",
)


def test_v1_usa_la_provincia_de_config_y_no_localiza_fuera_de_malaga(cfg, catastro):
    facts, trace = RulesV1().run(LISTING, cfg)
    assert catastro.polpar_calls[0][0] == "MALAGA"  # el fallo de la versión 2.1.0
    assert facts.ref_catastral is None
    assert facts.surface_m2 is None  # no entiende la superficie en letra
    assert trace.tool_calls


def test_v2_localiza_y_toma_los_datos_del_catastro(cfg, catastro):
    facts, trace = RulesV2().run(LISTING, cfg)
    assert facts.ref_catastral == FakeCatastro.REF
    assert facts.is_rustic is True and facts.provenance["is_rustic"] == "catastro"
    assert facts.surface_m2 == 13671.0 and facts.provenance["surface_m2"] == "catastro"
    assert (facts.lat, facts.lon) == (37.6, -4.3)
    assert [c["tool"] for c in trace.tool_calls] == [
        "catastro_poligono_parcela",
        "catastro_parcela",
    ]
