"""Descarga masiva CAT y límite de peticiones del Catastro (todo simulado)."""

from __future__ import annotations

import gzip
import logging
import zipfile

import pytest
import requests

from solar_agent import evidence as ev
from solar_agent.geo import catastro_cat as cat
from solar_agent.geo import geolocate as gl

REF = "41016A00100005"


def _line(kind: str, **at) -> str:
    """Registro de 1000 caracteres con campos en su posición (desde 1)."""
    row = list(kind.ljust(1000))
    for pos, value in {"p31": REF, **at}.items():
        i = int(pos[1:]) - 1
        row[i : i + len(value)] = value
    return "".join(row)


CAT = "\n".join(
    [
        _line("01", p31=" " * 14),
        _line("11", p266="SAN ANTONIO"),
        _line("14", p71="AAL"),
        _line("15", p206="QUILÍN", p308="SAN ANTONIO"),
        _line("17", p56="0000007470", p68="Olivos secano"),
        _line("17", p56="0000000194", p68="Improductivo"),
    ]
)


@pytest.fixture
def cat_dir(cfg, tmp_path):
    folder = tmp_path / "cat" / "sevilla"
    folder.mkdir(parents=True)
    with zipfile.ZipFile(folder / "41_R_14082026_CAT.zip", "w") as z:
        z.writestr("41_R/41016R_14082026.CAT.gz", gzip.compress(CAT.encode("latin-1")))
    cfg["apis"]["catastro_cat_dir"] = str(tmp_path / "cat")
    return cfg


def test_lee_la_ficha_del_cat(cat_dir):
    d = cat.cat_details(REF, cat_dir)
    assert d["paraje"] == "SAN ANTONIO" and d["names"] == ["SAN ANTONIO", "QUILÍN"]
    assert d["crops"] == ["OLIVOS SECANO", "IMPRODUCTIVO"] and d["buildings"] == ["AAL"]
    assert d["surface_m2"] == 7664
    assert d["crop_areas"] == {"OLIVOS SECANO": 7470, "IMPRODUCTIVO": 194}


def test_sin_cat_no_hay_ficha_ni_error(cfg, cat_dir, monkeypatch):
    assert cat.cat_details("29012A00100005", cat_dir) is None  # otra provincia
    assert cat.cat_details("41020A00100005", cat_dir) is None  # municipio ausente
    # Urbanas: «41020» no es el código de su municipio, ni se busca.
    monkeypatch.setattr(cat, "cat_municipality", lambda cfg, code: pytest.fail(code))
    assert cat.cat_details("4102000WG6345N", cat_dir) is None
    assert cat.cat_details("41020A1UF6907N", cat_dir) is None
    monkeypatch.undo()
    cat_dir["apis"]["catastro_cat_dir"] = ""
    assert cat.cat_details(REF, cat_dir) is None


def test_las_fichas_del_cat_no_gastan_peticiones(cat_dir, monkeypatch):
    asked = []
    monkeypatch.setattr(ev, "cadastral_ref_details", lambda r, c: asked.append(r))
    got = ev.fetch_details([REF, "29012A00100005"], cat_dir)
    assert asked == ["29012A00100005"]
    assert got[REF]["paraje"] == "SAN ANTONIO" and got["29012A00100005"] is None


def test_al_llegar_al_limite_deja_de_preguntar(cfg, monkeypatch, caplog):
    calls = []

    def limited(url, params, cfg):
        calls.append(params["RC"])
        r = requests.Response()
        r.status_code = 403
        r._content = b"Peticion denegada. Ha superado el limite de peticiones por hora."
        raise requests.HTTPError("403", response=r)

    monkeypatch.setattr(gl, "http_get", limited)
    monkeypatch.setattr(gl, "_limit_until", [0.0])
    with caplog.at_level(logging.WARNING):
        assert gl.cadastral_ref_details(REF, cfg) is None
        assert gl.cadastral_ref_details("41016A00100006", cfg) is None
    assert calls == [REF] and gl.catastro_limited()  # la segunda ya no sale a la red
    assert caplog.text.count("límite de peticiones por hora") == 1
    monkeypatch.setattr(gl, "_limit_until", [0.0])
    monkeypatch.setattr(gl, "http_get", lambda *a, **k: (_ for _ in ()).throw(AssertionError))
    assert gl.cadastral_ref_details(REF, cfg) is None  # el fallo no se guardó como «no existe»


def test_la_descarga_mas_reciente_y_la_de_jerez(tmp_path):
    """El nombre lleva día, mes y año: el orden alfabético daría la de diciembre de 2025."""
    for date in ("31122025", "14082026"):
        (tmp_path / f"11_R_{date}_CAT.zip").touch()
    cat._province_zip.cache_clear()
    for prov in ("11", "53"):  # los códigos 53 vienen dentro de la de Cádiz
        assert cat._province_zip(str(tmp_path), prov).endswith("11_R_14082026_CAT.zip")
