"""Regresiones de los fallos que encontró el benchmark en la versión 2.1.0."""

from __future__ import annotations

import pytest

from solar_agent import cli, verification
from solar_agent.models import Parcel, ViabilityResult, rank_key
from solar_agent.scoring import evaluate_parcel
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


def _patch_catastro(monkeypatch, cls="RU", municipality="VELEZ-MALAGA", surface_m2=22921.0):
    det = {"cls": cls, "surface_m2": surface_m2, "municipality": municipality}
    monkeypatch.setattr(verification, "cadastral_ref_details", lambda rc, cfg: det)
    monkeypatch.setattr(
        verification, "cadastral_ref_to_coords", lambda rc, cfg: {"lat": 36.812, "lon": -4.109}
    )
    monkeypatch.setattr(verification, "settlement_municipalities", lambda cfg, name: [])
    monkeypatch.setattr(boe, "geocode", lambda *a, **k: (36.78, -4.10, "municipio"))


def test_boe_con_referencia_parte_de_la_parcela_real(cfg, monkeypatch):
    monkeypatch.setattr(boe, "fetch_auctions", lambda cfg, p, m: [dict(ROW)])
    _patch_catastro(monkeypatch)
    [p] = boe.load_auctions(cfg, "malaga")
    assert (p.lat, p.lon, p.coord_precision) == (36.812, -4.109, "exacta")
    assert p.size_m2 == 22921.0  # antes: «¿? ha», el texto no traía superficie
    assert p.doubt == ""  # sin cifra en la subasta no hay nada que comparar


def _auction(cfg, monkeypatch, listed_m2, **catastro):
    monkeypatch.setattr(boe, "fetch_auctions", lambda *a: [{**ROW, "size_m2": listed_m2}])
    _patch_catastro(monkeypatch, **catastro)
    [p] = boe.load_auctions(cfg, "malaga")
    return p, evaluate_parcel(p, cfg)


def test_subasta_que_cuadra_con_el_catastro_es_firme(cfg, fake_geo, monkeypatch):
    p, r = _auction(cfg, monkeypatch, 110_000, surface_m2=120_000.0)
    assert (p.doubt, p.size_m2) == ("", 120_000.0)
    assert (r.verdict, r.provisional) == ("VIABLE", False)


@pytest.mark.parametrize(
    ("listed", "catastro", "said"),
    [
        (200_000, {"surface_m2": 30_000.0}, ["30.000 m²", "200.000 m²", "todas las referencias"]),
        (30_000, {"surface_m2": 120_000.0}, ["120.000 m²", "solo se venda una parte"]),
        (120_000, {"surface_m2": 120_000.0, "municipality": "RONDA"}, ["RONDA", "Velez-Malaga"]),
    ],
)
def test_subasta_que_no_cuadra_es_provisional_y_lo_dice(
    cfg, fake_geo, monkeypatch, listed, catastro, said
):
    p, r = _auction(cfg, monkeypatch, listed, **catastro)
    assert p.coord_precision == "exacta" and r.provisional  # antes: VIABLE firme, sin aviso
    assert r.verdict == "REVISAR"  # con nota de VIABLE, pero de una parcela que puede ser otra
    assert r.notes[0].startswith("📍 Veredicto provisional")
    assert all(s in r.notes[0] for s in said)


def test_la_duda_no_deja_descartar_salvo_que_sea_pequena_con_las_dos_cifras(
    cfg, fake_geo, monkeypatch
):
    # Se anuncian 10 ha y la referencia es de una parcela de 0,6: puede tener más.
    _, r = _auction(cfg, monkeypatch, 100_000, surface_m2=6_000.0)
    assert (r.verdict, r.provisional) == ("REVISAR", True)
    # Con 0,3 y 0,6 ha no cuadra, pero ninguna de las dos llega.
    _, r = _auction(cfg, monkeypatch, 3_000, surface_m2=6_000.0)
    assert r.verdict == "DESCARTAR"
    # Lo que depende del punto tampoco descarta: la parcela puede ser otra.
    fake_geo.protected = {**fake_geo.protected, "inside": True, "names": ["Red Natura"]}
    _, r = _auction(cfg, monkeypatch, 120_000, surface_m2=120_000.0, municipality="RONDA")
    assert r.verdict == "REVISAR"


def test_suelo_urbano_de_otro_municipio_no_descarta(cfg, fake_geo, monkeypatch):
    p, r = _auction(cfg, monkeypatch, 120_000, cls="UR", municipality="RONDA")
    assert (p.coord_precision, p.size_m2, p.catastro_class) == ("aproximada", 120_000, "")
    assert r.verdict == "REVISAR" and r.provisional and "RONDA" in r.notes[0]


def test_suelo_urbano_de_un_municipio_sin_comprobar_no_descarta(cfg, fake_geo, monkeypatch):
    _patch_catastro(monkeypatch, cls="UR", municipality="RONDA")
    monkeypatch.setattr(verification, "settlement_municipalities", lambda *a: None)  # no contesta
    row = {**ROW, "municipality": "Aldea Rara", "size_m2": 120_000}
    monkeypatch.setattr(boe, "fetch_auctions", lambda *a: [row])
    [p] = boe.load_auctions(cfg, "malaga")
    r = evaluate_parcel(p, cfg)
    assert (r.verdict, r.provisional) == ("REVISAR", True) and "no se sabe si" in r.notes[0]


def test_varias_referencias_se_avisan_y_se_buscan_todas(cfg, monkeypatch):
    refs = ["29094A00800243", "29094A00800244"]
    row = {**ROW, "ref_catastral": "", "referencias": refs}
    monkeypatch.setattr(boe, "fetch_auctions", lambda *a: [row])
    _patch_catastro(monkeypatch)
    [p] = boe.load_auctions(cfg, "malaga")
    assert "2 referencias" in p.doubt and all(ref in p.doubt for ref in refs)
    # Sin referencia puesta, la busca la ficha de pruebas; de momento, cerca de la primera.
    assert (p.ref_catastral, p.coord_precision, p.lat) == ("", "aproximada", 36.812)


def test_boe_no_omite_lo_urbano_lo_marca_para_descartar(cfg, monkeypatch):
    monkeypatch.setattr(boe, "fetch_auctions", lambda cfg, p, m: [dict(ROW)])
    _patch_catastro(monkeypatch, cls="UR")
    [p] = boe.load_auctions(cfg, "malaga")
    assert p.catastro_class == "UR" and p.coord_precision == "exacta"
