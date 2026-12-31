"""Clase del suelo en un punto exacto (sin red)."""

from __future__ import annotations

import pytest

from solar_agent import scoring
from solar_agent.geo import catastro_clase as cc
from solar_agent.models import Parcel

CASES = [  # referencia que da el Catastro, veredicto, lo que dice el aviso
    ("29015A00900055", "VIABLE", ""),
    ("3251405UF7635S", "DESCARTAR", "suelo urbano"),
    ("29015A00909001", "REVISAR", "dominio público"),
    ("001800100UG63E", "REVISAR", "construcción aislada"),
    (None, "REVISAR", "ninguna parcela"),
    ("caído", "REVISAR", "no contesta"),
]


@pytest.fixture
def catastro(monkeypatch, fake_geo):
    """El Catastro contesta ``answer["rc"]``; ``answer["asked"]`` cuenta las consultas."""
    answer = {"rc": None, "asked": 0}

    class Resp:
        def __init__(self, rc):
            pc = f"<pc1>{rc[:7]}</pc1><pc2>{rc[7:]}</pc2>" if rc else "<err><cod>16</cod></err>"
            self.content = f"<r>{pc}</r>".encode()

    def get(url, params, cfg):
        answer["asked"] += 1
        if answer["rc"] == "caído":
            raise OSError("sin respuesta")
        return Resp(answer["rc"])

    monkeypatch.setattr(cc, "_ovc_get", get)
    monkeypatch.setattr(cc, "_down_until", [0.0])
    monkeypatch.setattr(scoring, "land_class", cc.land_class)
    return answer


def _parcel(**kw):
    base = dict(id="p", title="p", lat=37.0, lon=-4.6, size_m2=150_000, coord_precision="exacta")
    return Parcel(**{**base, **kw})


@pytest.mark.parametrize(("rc", "verdict", "note"), CASES)
def test_un_punto_exacto_sin_clase_la_pregunta(cfg, catastro, rc, verdict, note):
    catastro["rc"] = rc
    r = scoring.evaluate_parcel(_parcel(), cfg)
    assert r.verdict == verdict and note in " ".join(r.notes)
    assert catastro["asked"] == 1


def test_no_se_pregunta_si_no_hace_falta(cfg, catastro):
    catastro["rc"] = "3251405UF7635S"
    for kw in (
        {"coord_precision": "aproximada"},
        {"coord_precision": ""},
        {"catastro_class": "RU"},
        {"ref_catastral": "29015A00900055"},
    ):
        assert scoring.evaluate_parcel(_parcel(**kw), cfg).verdict != "DESCARTAR"
    assert catastro["asked"] == 0


def test_una_referencia_urbana_no_descarta_sin_mirar_el_punto(cfg, catastro):
    catastro["rc"] = "29015A00900055"
    r = scoring.evaluate_parcel(_parcel(ref_catastral="3251405UF7635S"), cfg)
    assert r.verdict == "VIABLE" and catastro["asked"] == 1


def test_lo_contestado_se_guarda_y_si_no_contesta_no_se_insiste(cfg, catastro):
    catastro["rc"] = "29015A00900055"
    for _ in range(2):
        scoring.evaluate_parcel(_parcel(), cfg)
    assert catastro["asked"] == 1
    catastro["rc"] = "caído"
    for lat in (37.1, 37.2):
        assert scoring.evaluate_parcel(_parcel(lat=lat), cfg).verdict == "REVISAR"
    assert catastro["asked"] == 2


def test_un_error_en_un_punto_no_calla_al_catastro_para_los_demas(cfg, catastro, monkeypatch):
    ok = cc._ovc_get
    bad = type("R", (), {"content": b"<r><err><cod>1</cod><des>PROVINCIA</des></err></r>"})()
    monkeypatch.setattr(cc, "_ovc_get", lambda *a: bad)
    assert scoring.evaluate_parcel(_parcel(), cfg).verdict == "REVISAR"
    monkeypatch.setattr(cc, "_ovc_get", ok)
    catastro["rc"] = "29015A00900055"
    assert scoring.evaluate_parcel(_parcel(lat=37.1), cfg).verdict == "VIABLE"
