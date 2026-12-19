"""Carga de parcelas desde CSV (formatos habituales de Excel)."""

from __future__ import annotations

import pytest

from solar_agent.sources.manual import load_csv


def _write(tmp_path, text: str, name: str = "p.csv"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def test_csv_con_comas(tmp_path):
    p = _write(
        tmp_path,
        "id,title,lat,lon,size_m2,price_eur,municipality,url,precision\n"
        "a,Finca A,37.03,-4.62,120000,150000,Antequera,,exacta\n",
    )
    [parcel] = load_csv(p)
    assert parcel.id == "a"
    assert parcel.size_ha == 12.0
    assert parcel.price_per_m2 == pytest.approx(1.25)
    assert parcel.coord_precision == "exacta"
    assert parcel.source == "manual"


def test_csv_de_excel_espanol_con_punto_y_coma(tmp_path):
    p = _write(
        tmp_path,
        "id;title;lat;lon;size_m2;price_eur\nb;Finca B;37,0179;-4,5611;95.000;140.000,50\n",
    )
    [parcel] = load_csv(p)
    assert parcel.lat == pytest.approx(37.0179)
    assert parcel.lon == pytest.approx(-4.5611)
    assert parcel.size_m2 == 95_000
    assert parcel.price_eur == pytest.approx(140_000.5)


def test_columnas_opcionales_de_anuncio(tmp_path):
    p = _write(
        tmp_path,
        "id,lat,lon,descripcion,ref_catastral,fotos,source,precision\n"
        'c,37,-4,"Polígono 22, parcela 223",29012A02200223,'
        "http://x/1.jpg;http://x/2.jpg,subastas-boe,municipio\n",
    )
    [parcel] = load_csv(p)
    assert parcel.description.startswith("Polígono 22")
    assert parcel.ref_catastral == "29012A02200223"
    assert parcel.images == ["http://x/1.jpg", "http://x/2.jpg"]
    assert parcel.source == "subastas-boe"
    assert parcel.coord_precision == "aproximada"


def test_filas_sin_coordenadas_se_omiten(tmp_path):
    p = _write(tmp_path, "id,lat,lon\nok,37,-4\nmal,,-4\n")
    parcels = load_csv(p)
    assert [x.id for x in parcels] == ["ok"]


def test_csv_sin_filas_validas_da_error_claro(tmp_path):
    p = _write(tmp_path, "id,lat,lon\nx,,\n")
    with pytest.raises(ValueError, match="lat,lon"):
        load_csv(p)


def test_los_ejemplos_del_repo_cargan(tmp_path):
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent / "examples"
    for name in ("sample_parcels.csv", "demo_parcels.csv", "template.csv"):
        parcels = load_csv(root / name)
        assert parcels, name


def test_punto_y_coma_con_decimales_de_punto(tmp_path):
    """Regresión: «36.72;-4.42» se leía como lat 3672."""
    p = _write(tmp_path, "id;lat;lon;size_m2\nd;36.72;-4.4214;95.000\n")
    [parcel] = load_csv(p)
    assert parcel.lat == pytest.approx(36.72)
    assert parcel.lon == pytest.approx(-4.4214)
    assert parcel.size_m2 == 95_000


def test_coordenadas_fuera_de_rango_se_omiten(tmp_path):
    p = _write(tmp_path, "id,lat,lon\nok,37,-4\nmal,3672,-442\n")
    assert [x.id for x in load_csv(p)] == ["ok"]
