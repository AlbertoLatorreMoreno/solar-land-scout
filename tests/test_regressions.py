"""Regresiones de los fallos que encontró el benchmark en la versión 2.1.0."""

from __future__ import annotations

from solar_agent import cli
from solar_agent.models import Parcel, ViabilityResult, rank_key
from solar_agent.sources import boe


def test_ranking_por_veredicto_y_luego_puntuacion():
    def res(verdict, score):
        return ViabilityResult(parcel=Parcel("x", "x", 0, 0), overall_score=score, verdict=verdict)

    ranked = sorted([res("DESCARTAR", 80.6), res("VIABLE", 79.6), res("REVISAR", 90)], key=rank_key)
    assert [r.verdict for r in ranked] == ["VIABLE", "REVISAR", "DESCARTAR"]


def test_boe_usa_la_provincia_de_la_subasta_en_poligono_parcela(cfg, monkeypatch):
    seen = {}

    def fake_load(cfg_, province, max_details):
        seen["province"] = cfg_["geolocate"]["province"]
        return []

    monkeypatch.setattr(cli, "load_auctions", fake_load)
    args = cli.build_arg_parser().parse_args(["--source", "boe", "--provincia", "cordoba"])
    cli._get_parcels(args, cfg)
    assert seen["province"] == "Córdoba"  # antes: siempre MALAGA


ROW = {
    "id": "boe-1",
    "title": "Subasta de terreno en Vélez-Málaga",
    "size_m2": None,
    "price_eur": 163460,
    "municipality": "Velez-Malaga",
    "url": "",
    "descripcion": "Finca rústica en el paraje Real Alto",
    "ref_catastral": "29094A00800243",
    "source": "subastas-boe",
}


def _patch_catastro(monkeypatch, cls="RU"):
    det = {"cls": cls, "surface_m2": 22921.0}
    monkeypatch.setattr(boe, "cadastral_ref_details", lambda rc, cfg: det)
    monkeypatch.setattr(
        boe, "cadastral_ref_to_coords", lambda rc, cfg: {"lat": 36.812, "lon": -4.109}
    )
    monkeypatch.setattr(boe, "geocode", lambda *a, **k: (36.78, -4.10, "municipio"))


def test_boe_con_referencia_parte_de_la_parcela_real(cfg, monkeypatch):
    monkeypatch.setattr(boe, "fetch_auctions", lambda cfg, p, m: [dict(ROW)])
    _patch_catastro(monkeypatch)
    [p] = boe.load_auctions(cfg, "malaga")
    assert (p.lat, p.lon, p.coord_precision) == (36.812, -4.109, "exacta")
    assert p.size_m2 == 22921.0  # antes: «¿? ha», el texto no traía superficie


def test_boe_no_omite_lo_urbano_lo_marca_para_descartar(cfg, monkeypatch):
    monkeypatch.setattr(boe, "fetch_auctions", lambda cfg, p, m: [dict(ROW)])
    _patch_catastro(monkeypatch, cls="UR")
    [p] = boe.load_auctions(cfg, "malaga")
    assert p.catastro_class == "UR" and p.coord_precision == "exacta"
