"""Subastas que no cuadran, cifras de los CSV, referencias mal copiadas y red de respaldo."""

import pytest
from test_regressions import ROW, _auction, _patch_catastro

from solar_agent import verification as ver
from solar_agent.agents.tools import Toolbox
from solar_agent.geo import grid
from solar_agent.geo.ocr import control_letters
from solar_agent.models import Parcel
from solar_agent.scoring import evaluate_parcel, grid_criterion
from solar_agent.sources import boe
from solar_agent.sources.manual import _to_quantity, load_csv
from webapp import build_data, server

RC = "29094A00800243"
GOOD = RC + "0000" + control_letters(RC + "0000" + "XX")
BAD = RC + "0000" + ("AA" if not GOOD.endswith("AA") else "BB")


# ── Subastas ─────────────────────────────────────────────────────────


def test_an_auction_without_a_point_keeps_its_doubt_and_official_area(cfg, fake_geo, monkeypatch):
    monkeypatch.setattr(boe, "fetch_auctions", lambda *a: [{**ROW, "size_m2": 300_000}])
    _patch_catastro(monkeypatch, surface_m2=120_000.0)
    monkeypatch.setattr(ver, "cadastral_ref_to_coords", lambda rc, cfg: None)
    monkeypatch.setattr(ver, "local_parcel", lambda *a: None)
    [p] = boe.load_auctions(cfg, "malaga")
    assert p.coord_precision == "aproximada" and "no cuadra" in p.doubt
    assert (p.size_m2, p.listed_m2) == (120_000.0, 300_000)
    assert evaluate_parcel(p, cfg).verdict == "REVISAR"


def _verify_again(cfg, monkeypatch, listed):
    """Lo que hace el botón del mapa con una subasta que ya está en el Catastro."""
    p, r = _auction(cfg, monkeypatch, listed, surface_m2=120_000.0)
    prop = build_data.to_property(r.to_dict())
    extras = {
        "point_kind": "", "description": "Finca rústica", "ref_catastral": RC,
        "images": [], "plans": [],
    }  # fmt: skip
    again = server._parcel_from_prop(prop, extras)
    monkeypatch.setattr(ver, "_by_evidence", lambda *a, **k: None)
    result = ver.ViabilityResult(again, verdict="REVISAR")
    return prop, again, ver.verify_result(result, cfg, chosen_ref=RC)


def test_verifying_from_the_map_compares_with_the_auction_not_with_itself(
    cfg, fake_geo, monkeypatch
):
    prop, again, r = _verify_again(cfg, monkeypatch, 300_000)
    assert (
        "no cuadra" in prop["doubt"]
        and "puede no ser" in build_data.precision_of(prop, "", None)[1]
    )
    assert again.size_m2 == 300_000
    assert r.provisional and any("300.000" in n for n in r.notes)
    assert r.parcel.doubt == "" and r.parcel.listed_m2 == 300_000


def test_an_auction_without_area_does_not_match_the_official_one(cfg, fake_geo, monkeypatch):
    _, again, r = _verify_again(cfg, monkeypatch, None)
    assert again.size_m2 is None and r.provisional


def test_a_gazetteer_that_is_down_is_a_doubt():
    val = {"checks": {"municipality": None}, "unavailable": True, "reasons": ["no se sabe"]}
    assert "no se sabe" in boe.reference_doubt({**val, "cls": "RU"}, "X", None)


# ── Referencias ──────────────────────────────────────────────────────


def test_a_miscopied_reference_is_never_used(cfg, monkeypatch):
    val = ver.validate_location(BAD, cfg=cfg)
    assert not val["ok"] and "mal copiada" in val["reasons"][0]
    assert Toolbox(cfg).parcel(BAD)["found"] is False
    monkeypatch.setattr(boe, "fetch_auctions", lambda *a: [{**ROW, "ref_catastral": BAD}])
    _patch_catastro(monkeypatch)
    [p] = boe.load_auctions(cfg, "malaga")
    assert p.coord_precision == "aproximada" and "mal copiada" in p.doubt
    monkeypatch.setattr(boe, "fetch_auctions", lambda *a: [{**ROW, "ref_catastral": GOOD}])
    [p] = boe.load_auctions(cfg, "malaga")
    assert p.coord_precision == "exacta" and p.doubt == ""


# ── CSV ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "text, value",
    [
        ("95.000", 95_000), ("95,000", 95_000), ("1.234.567", 1_234_567), ("0,500", 0.5),
        ("1.234,56", 1234.56), ("1,234.56", 1234.56), ("140.000,50", 140_000.5),
        ("120000.0", 120_000), ("120000", 120_000), ("nan", None), ("-", None), ("N/D", None),
    ],
)  # fmt: skip
def test_thousands_and_decimals(text, value):
    assert _to_quantity(text, "size_m2", 1) == value


def test_coordinates_never_have_thousands(tmp_path, caplog):
    f = tmp_path / "x.csv"
    f.write_text("id;lat;lon;size_m2\na;36.721;-4,421;95.000\nb;36;-4;95 ha\n", encoding="utf8")
    [p] = load_csv(str(f))
    assert (p.lat, p.lon, p.size_m2) == (36.721, -4.421, 95_000)
    assert "«95.000» en size_m2 se lee como 95000" in caplog.text
    assert "«95 ha» en size_m2 no es un número" in caplog.text


# ── Red eléctrica ────────────────────────────────────────────────────


def _osm(monkeypatch, answer):
    monkeypatch.setattr(grid, "overpass_query", lambda q, cfg: answer)

    def down(cfg):
        raise RuntimeError("caído")

    monkeypatch.setattr(grid, "fetch_official_substations", down)
    monkeypatch.setattr(grid, "fetch_official_lines", down)


@pytest.mark.parametrize("answer", [{}, {"elements": [{"type": "way", "id": 1}]}])
def test_a_broken_answer_is_not_an_empty_one(cfg, monkeypatch, answer):
    _osm(monkeypatch, answer)
    assert grid.get_grid(37.0, -4.5, cfg)["ok"] is False


def test_the_backup_is_never_firm_and_ignores_village_transformers(cfg, monkeypatch):
    village = {"lat": 37.001, "lon": -4.5, "tags": {"substation": "minor_distribution"}}
    _osm(monkeypatch, {"elements": [village, {"lat": 37.03, "lon": -4.5}]})
    res = grid.get_grid(37.0, -4.5, cfg)
    assert res["substation_km"] == pytest.approx(3.3, abs=0.1)
    c = grid_criterion(res, cfg)
    assert c.needs_review and "OpenStreetMap" in c.meta["review_note"]
    _osm(monkeypatch, {"elements": [village]})
    c = grid_criterion(grid.get_grid(37.1, -4.5, cfg), cfg)
    assert c.value is None and c.needs_review and not c.hard_fail


def test_an_andalusian_border_town_uses_the_official_grid(cfg, fake_geo, monkeypatch):
    from solar_agent import scoring

    asked = []
    monkeypatch.setattr(scoring, "get_grid", lambda *a, **k: asked.append(k) or fake_geo.grid)
    for town in ("Ayamonte", "Badajoz"):
        p = Parcel(id="a", title="", lat=37.213, lon=-7.404, municipality=town)
        scoring.score_grid(p, cfg)
    assert asked == [{"andalusian": True}, {}]


def test_the_reference_of_the_farmhouse_does_not_make_the_land_urban(cfg, monkeypatch):
    val = {"cls": "UR", "surface_m2": 278.0, "lat": 37.63, "lon": -4.34, "municipality": "BAENA",
           "checks": {"municipality": True, "surface": False}, "reasons": []}  # fmt: skip
    monkeypatch.setattr(boe, "validate_location", lambda *a, **k: val)
    row = {**ROW, "ref_catastral": "5011501DISEMIN0001BW", "size_m2": 19_800}
    monkeypatch.setattr(boe, "wrong_control", lambda ref: False)
    monkeypatch.setattr(boe, "fetch_auctions", lambda *a: [{**row, "rustica": True}])
    [p] = boe.load_auctions(cfg, "malaga")
    assert (p.catastro_class, p.size_m2, p.ref_catastral) == ("", 19_800, "")
    assert (p.lat, p.point_kind, p.coord_precision) == (37.63, "exacto", "aproximada")
    assert "construcción de la finca" in p.doubt
    monkeypatch.setattr(boe, "fetch_auctions", lambda *a: [{**row, "rustica": False}])
    assert boe.load_auctions(cfg, "malaga")[0].catastro_class == "UR"
