"""Tests de las funciones puras del motor (sin red)."""

import socket

from solar_agent.config import load_config
from solar_agent.geo import haversine_km
from solar_agent.models import Parcel
from solar_agent.scoring import _lerp_score, score_surface


def test_haversine_malaga_antequera():
    # Málaga capital -> Antequera, ~45 km en línea recta.
    d = haversine_km(36.7213, -4.4214, 37.0179, -4.5611)
    assert 30 < d < 50, d


def test_lerp_lower_is_better():
    # pendiente: 0% perfecto, 15% nulo
    assert _lerp_score(0, 5, 15) == 100
    assert _lerp_score(20, 5, 15) == 0
    assert 0 < _lerp_score(10, 5, 15) < 100


def test_lerp_higher_is_better():
    # irradiación: más es mejor
    assert _lerp_score(2000, 1750, 1225) == 100
    assert _lerp_score(1000, 1750, 1225) == 0


def test_surface_scoring_and_potential_mw():
    cfg = load_config()
    big = Parcel(id="x", title="grande", lat=37, lon=-4, size_m2=120000)
    c, mw = score_surface(big, cfg)
    assert c.score == 100 and mw == 6.0  # 12 ha / 2 ha/MW

    tiny = Parcel(id="y", title="pequeña", lat=37, lon=-4, size_m2=3000)
    c2, mw2 = score_surface(tiny, cfg)
    assert c2.hard_fail is True  # 0.3 ha -> descartable por tamaño


def test_un_test_que_deshace_sus_parches_sigue_sin_red(monkeypatch):
    cut = socket.getaddrinfo
    monkeypatch.undo()
    assert socket.getaddrinfo is cut
