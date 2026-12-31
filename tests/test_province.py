"""La provincia de un anuncio: de dónde sale y qué cambia al localizarlo."""

import pytest

from solar_agent import verification as ver
from solar_agent.duplicates import same_land
from solar_agent.models import Parcel, ViabilityResult
from solar_agent.sources.manual import load_csv

CFG = {"geolocate": {"province": "Málaga"}, "apis": {}}
HOMES = {
    "San José": {"Níjar", "Antequera"},
    "Castell de Ferro": {"Gualchos"},
    "Dos Sitios": {"Ronda", "Mijas"},
}


@pytest.fixture(autouse=True)
def gazetteer(monkeypatch):
    def homes(cfg, name):
        return next((v for k, v in HOMES.items() if k.upper() == name.upper().strip()), set())

    monkeypatch.setattr(ver, "settlement_municipalities", homes)
    monkeypatch.setattr(ver, "nearest_home", lambda *a: "")


def ad(town, province="", **kw):
    return Parcel(id="a", title="", lat=37.0, lon=-4.5, municipality=town, province=province, **kw)


@pytest.mark.parametrize(
    "town, said, expected",
    [
        ("Arcos de la Frontera", "", ("CADIZ", "anuncio")),
        ("Arcos de la Frontera", "Sevilla", ("CADIZ", "anuncio")),  # manda el municipio
        ("San José", "Almería", ("Almería", "anuncio")),
        ("San José, Almería", "", ("ALMERIA", "anuncio")),
        ("Castell de Ferro", "", ("GRANADA", "anuncio")),
        ("Dos Sitios", "", ("MALAGA", "anuncio")),
        ("San José", "", ("Málaga", "dudosa")),
        ("Sitio Desconocido", "", ("Málaga", "supuesta")),
        ("", "", ("Málaga", "supuesta")),
    ],
)
def test_where_the_province_comes_from(town, said, expected):
    assert ver.listing_province(ad(town, said), CFG) == expected


def test_a_silent_gazetteer_is_not_a_town(monkeypatch):
    monkeypatch.setattr(ver, "settlement_municipalities", lambda *a: None)
    assert ver.listing_province(ad("San José"), CFG) == (
        "Málaga",
        "dudosa",
    )  # no, San José del Valle
    assert ver.listing_province(ad("Ronda"), CFG) == ("MALAGA", "anuncio")
    assert ver.listing_province(ad(""), CFG) == ("Málaga", "supuesta")


def test_a_village_of_another_province_does_not_match():
    assert ver._in_municipality("NIJAR", "San José", CFG, "Almería") is True
    assert ver._in_municipality("ANTEQUERA", "San José", CFG, "Almería") is False


def test_the_cascade_asks_in_the_province_of_the_town(monkeypatch):
    asked = []
    monkeypatch.setattr(ver, "resolve_municipality", lambda c, p, m: ("18093", "Gualchos"))
    monkeypatch.setattr(
        ver,
        "geolocate_listing",
        lambda p, cfg, **k: asked.append((cfg["geolocate"]["province"], p.municipality)) or {},
    )
    ver._cascade(ad("Castell de Ferro", description="polígono 3 parcela 4"), CFG)
    assert asked == [("GRANADA", "Gualchos")]
    assert CFG["geolocate"]["province"] == "Málaga"


@pytest.mark.parametrize(
    "province, chosen, status",
    [("", "", "rechazada"), ("Málaga", "", "verificada"), ("", "29015A00300004", "verificada")],
)
def test_a_guessed_province_never_verifies(monkeypatch, province, chosen, status):
    found = {
        "method": "cascada", "source": "s", "ref_catastral": "29015A00300004",
        "confidence": "alta", "evidence": [],
    }  # fmt: skip
    monkeypatch.setattr(ver, "_by_rules", lambda p, cfg: (None, found))
    val = {
        "ok": True, "ref": "29015A00300004", "checks": {}, "reasons": [], "cls": "RU",
        "municipality": "ANTEQUERA", "surface_m2": 50000, "lat": 37.0, "lon": -4.5,
    }  # fmt: skip
    monkeypatch.setattr(ver, "validate_location", lambda *a, **k: {**val, "reasons": []})
    monkeypatch.setattr(ver, "evaluate_parcel", lambda p, cfg: ViabilityResult(parcel=p))
    monkeypatch.setattr(ver, "_check_surface", lambda *a: None)
    r = ver.verify_result(ViabilityResult(ad("San José", province)), CFG, chosen_ref=chosen)
    assert r.verification["status"] == status
    if status == "rechazada":
        assert "varias provincias" in r.notes[-1]


def test_same_figures_in_two_provinces_are_not_the_same_land():
    a, b = (ad("San José", p, size_m2=22457.0) for p in ("Almería", "Málaga"))
    assert not same_land(a, b)
    assert same_land(a, ad("San José", "ALMERIA", size_m2=22457.0))


def test_the_csv_may_say_the_province(tmp_path):
    f = tmp_path / "x.csv"
    f.write_text("id,lat,lon,municipality,provincia\n1,37,-4,San José,Almería\n", encoding="utf8")
    assert load_csv(str(f))[0].province == "Almería"


def test_a_doubtful_village_is_searched_where_the_point_falls(monkeypatch):
    for town, expected in (("Níjar", "ALMERIA"), ("Baena", "Málaga"), ("", "Málaga")):
        monkeypatch.setattr(ver, "nearest_home", lambda *a, town=town: town)
        assert ver.listing_province(ad("San José"), CFG) == (expected, "dudosa")


def test_a_cited_parcel_that_does_not_exist_is_said():
    p = ad("Baena", description="Finca en el polígono 12, parcela 15.")
    card = {"ranking": [{"ref": "14007A01200016"}]}
    assert "polígono 12, parcela 15, que no se ha encontrado en Baena" in ver._missing_citation(
        p, card
    )
    card["ranking"].append({"ref": "14007A01200015"})
    assert ver._missing_citation(p, card) == ""
    assert ver._missing_citation(ad("Baena"), card) == ""


def test_the_nearest_village_of_that_name(monkeypatch):
    from solar_agent.geo import nomenclator

    rows = [
        {"nombre": "San José", "tipo": "Población", "municipio": m, "lat": lat, "lon": lon}
        for m, lat, lon in (("Níjar", 36.76, -2.11), ("Marbella", 36.5, -4.9))
    ]
    monkeypatch.setattr(nomenclator, "_search", lambda *a, **k: rows)
    assert nomenclator.nearest_home(CFG, "San José", 36.8, -2.2) == "Níjar"
    assert nomenclator.nearest_home(CFG, "San Juan", 36.8, -2.2) == ""
