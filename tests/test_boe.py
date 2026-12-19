"""Parseo de las Subastas del BOE con HTML sintético (sin red)."""

from __future__ import annotations

import pytest

from solar_agent.sources.boe import (
    looks_like_land,
    parse_detail,
    parse_eur,
    parse_search,
    surface_from_text,
)

SEARCH_HTML = """
<div class="listadoResult"><ul>
  <li class="resultado-busqueda">
    <h3>SUBASTA SUB-AT-2026-0001</h3>
    <h4>U.R. SUBASTAS ANDALUCÍA - MALAGA (AEAT)</h4>
    <p>Estado: Celebrándose</p>
    <p>100% PLENO DOMINIO DE FINCA RUSTICA. PD/ LOS LLANOS. 29200 - ANTEQUERA (MALAGA)</p>
    <a href="./detalleSubasta.php?idSub=SUB-AT-2026-0001&amp;idBus=xyz" title="Subasta"> </a>
  </li>
  <li class="resultado-busqueda">
    <h3>SUBASTA SUB-JA-2026-0002</h3>
    <p>DESCRIPCION: URBANA. Vivienda en planta segunda, procedente de finca rústica</p>
    <a href="./detalleSubasta.php?idSub=SUB-JA-2026-0002&amp;idBus=xyz"> </a>
  </li>
</ul></div>
"""

DETAIL_HTML = """
<p>Aviso: la Descripción registral puede no coincidir con la catastral, sin
exceso ni defecto de cabida ni modificación de linderos.</p>
<h3>Datos del bien subastado</h3>
<p>Bien 1 - Inmueble (Finca rústica)</p>
<p>Descripción 100% PLENO DOMINIO. FINCA RÚSTICA AL PARTIDO DE LOS LLANOS.
TIENE UNA SUPERFICIE DE 2,5 HECTÁREAS.</p>
<p>IDUFIR 29000000000000 Referencia catastral 29015A01200034</p>
<p>Localidad ANTEQUERA Provincia MÁLAGA</p>
<p>Valor subasta 45.250,00 €</p>
"""


def test_parse_search_separa_resultados_y_su_texto():
    res = parse_search(SEARCH_HTML)
    assert [ref for ref, _ in res] == ["SUB-AT-2026-0001", "SUB-JA-2026-0002"]
    assert "FINCA RUSTICA" in res[0][1]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("100% PLENO DOMINIO DE FINCA RUSTICA. PD/ LOS LLANOS", True),
        ("Parcela de terreno de secano con olivar", True),
        ("FINCA RÚSTICA con vivienda de aperos", True),
        ("FINCA REGISTRAL Nº 27171. Vivienda en planta quinta", False),
        ("URBANA. Vivienda procedente de finca rústica", False),
        ("Plaza de garaje y trastero", False),
        ("", False),
    ],
)
def test_looks_like_land(text, expected):
    assert looks_like_land(text) is expected


def test_parse_detail_extrae_los_datos_del_bien():
    d = parse_detail(DETAIL_HTML)
    assert d["valor"] == 45250
    assert d["localidad"] == "Antequera"
    assert d["ref_catastral"] == "29015A01200034"
    assert d["descripcion"].startswith("100% PLENO DOMINIO")  # no el aviso legal
    assert d["tipo"] == "terreno"
    assert d["size_m2"] == 25_000


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("192.675,00", 192675), ("5.737,04", 5737), ("1000", 1000), ("abc", None)],
)
def test_parse_eur(raw, expected):
    assert parse_eur(raw) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("superficie de 2,5 ha", 25_000),
        ("TIENE UNA SUPERFICIE DE 2.012,09 M2", 2_012),
        ("12.500 m²", 12_500),
        ("sin superficie", None),
    ],
)
def test_surface_from_text(text, expected):
    assert surface_from_text(text) == expected
