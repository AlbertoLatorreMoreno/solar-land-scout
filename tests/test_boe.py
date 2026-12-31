"""Parseo de las Subastas del BOE con HTML sintético (sin red)."""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from solar_agent.geo import geocode
from solar_agent.geo.cache import _cache_dir
from solar_agent.sources import boe
from solar_agent.sources.boe import (
    looks_like_land,
    parse_detail,
    parse_eur,
    parse_search,
    parse_value,
    surface_from_text,
)
from solar_agent.textparse import polygon_parcel_from_text, refs_from_text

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

GENERAL_HTML = """
<table><tr><th>Identificador</th><td>SUB-AT-2026-0001</td></tr>
<tr><th>Valor subasta</th><td>45.250,00 &#x20AC;</td></tr>
<tr><th>Tasaci&#xF3;n</th><td>60.000,00 &#x20AC;</td></tr></table>
"""


def goods(*items: tuple[str, str], extra: str = "") -> str:
    """Pestaña «Bienes» con la estructura real del portal (textos inventados)."""
    return "<h3>Datos del bien subastado</h3>" + "".join(
        f"<div><h4>Bien {n} - Inmueble ({category})</h4><table>"
        f"<tr><th>Descripci&#xF3;n</th><td>{text}</td></tr>{extra}"
        "<tr><th>Direcci&#xF3;n</th><td>CALLE MAYOR 1</td></tr>"
        "<tr><th>Localidad</th><td>ANTEQUERA</td></tr>"
        "<tr><th>Provincia</th><td>M&#xE1;laga</td></tr></table></div>"
        for n, (category, text) in enumerate(items, 1)
    )


RUSTIC = "Finca r&#xFA;stica"
REF = "<tr><th>Referencia catastral</th><td><a href='#'>29015A012000340000XY</a></td></tr>"
# Ni una palabra de las que delatan suelo, y una persona inventada.
CALM_LAND = (
    "Suerte de tierra calma al sitio de Cerro Gordo, de dos hectáreas. Linda: norte, "
    "Don Zutano Pérez Gil; sur, arroyo. TITULARIDADES Nombre: FULANA Apellidos: LOPEZ RUIZ "
    "N.I.F.: 12.345.678-Z. Allí vivió Mengano Ruiz Soto, que la vendió."
)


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
    text = "100% PLENO DOMINIO. FINCA R&#xDA;STICA AL PARTIDO DE LOS LLANOS. 2,5 HECT&#xC1;REAS."
    d = parse_detail(goods((RUSTIC, text), extra=REF))
    assert d["localidad"] == "Antequera"
    assert d["ref_catastral"] == "29015A012000340000XY"
    assert d["descripcion"].startswith("100% PLENO DOMINIO")
    assert d["tipo"] == "terreno"
    assert d["size_m2"] == 25_000


A, B = "29015A01200034", "29015A01200035"


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        (f"{A}0000LG", (f"{A}0000LG", [])),
        ("29015 A 012 00034 0000 LG", (f"{A}0000LG", [])),
        (f"RC {A}", (A, [])),
        (f"{A} {B}", ("", [A, B])),
        (f"{A}0000LG {B}0000LQ", ("", [A, B])),
        (f"RC {A}0000ZZ", (f"{A}0000ZZ", [])),  # mal copiada: se avisa después
        ("5011501DISEMIN", ("5011501DISEMIN", [])),
        ("DESCONOCIDA", ("", [])),
        ("IDUFIR 29005000123456", ("", [])),
        ("POLIGONO 12 PARCELA 34", ("", [])),
    ],
)
def test_el_campo_de_la_referencia(field, expected):
    assert boe.parse_ref(field) == expected


def test_lo_que_diga_el_campo_sin_ser_una_referencia_no_se_pierde():
    def read(field, text="Olivar. Linda: norte, camino"):
        ref = f"<tr><th>Referencia catastral</th><td>{field}</td></tr>"
        return parse_detail(goods((RUSTIC, text), extra=ref))

    d = read("POLIGONO 12 PARCELA 34")
    assert polygon_parcel_from_text(d["descripcion"]) == [("12", "34", True)]
    d = read(f"{A} {B}")
    assert d["referencias"] == refs_from_text(d["descripcion"]) == [A, B]
    # El anonimizador no las toma por el vecino con el que acaba el texto.
    d = read(f"{A} {B}", "Olivar. Linda: norte, Luis Ruiz Gil; sur, Eva Gil Ruiz")
    assert refs_from_text(d["descripcion"]) == [A, B] and "Ruiz" not in d["descripcion"]
    assert read("DESCONOCIDA")["descripcion"] == "Olivar. Linda: norte, camino"


def test_valor_de_la_subasta():
    assert parse_value(GENERAL_HTML) == 45_250
    assert parse_value(GENERAL_HTML.replace("Valor subasta", "Otro")) == 60_000
    assert parse_value("<p>sin importes</p>") is None


def test_la_descripcion_larga_llega_entera():
    text = (
        "Olivar. " + "Con la localidad y la dirección de siempre. " * 40 + "Polígono 5 parcela 9."
    )
    assert len(text) > 1500
    assert parse_detail(goods((RUSTIC, text)))["descripcion"] == text


def test_la_categoria_del_boe_basta_sin_palabras_de_suelo():
    assert not looks_like_land(CALM_LAND)
    assert parse_detail(goods((RUSTIC, CALM_LAND)))["tipo"] == "terreno"
    # Y al revés: suelo clasificado de otra forma entra por su texto.
    assert parse_detail(goods(("Otros", "Parcela de secano")))["tipo"] == "terreno"
    assert parse_detail(goods(("Vivienda", "Piso en planta segunda")))["tipo"] == ""


def test_entre_varios_bienes_elige_la_finca_rustica():
    d = parse_detail(goods(("Vivienda", "Piso con trastero"), (RUSTIC, "Haza de tres hectáreas")))
    assert (d["tipo"], d["size_m2"]) == ("terreno", 30_000)


def test_ficha_sin_tabla_de_bienes():
    assert parse_detail("<p>Página en mantenimiento</p>") == {}


# ── Descarga, con un portal simulado ──────────────────────────────────


class FakePortal:
    """Buscador y fichas del BOE: ``{id: (texto del buscador, html de bienes)}``."""

    def __init__(self, auctions: dict, rustic: list[str]):
        self.auctions, self.rustic, self.details = auctions, rustic, 0

    def get(self, url, params=None, timeout=None):
        if params:
            ids = self.rustic if params.get("dato[4]") == boe.RUSTIC_SUBTYPE else self.auctions
            html = "".join(
                f'<li class="resultado-busqueda"><p>{self.auctions[i][0]}</p>'
                f'<a href="./detalleSubasta.php?idSub={i}&amp;idBus=x"></a></li>'
                for i in ids
            )
        elif "ver=1" in url:
            html = GENERAL_HTML
        else:
            self.details += 1
            html = self.auctions[re.search(r"idSub=([^&]+)", url)[1]][1]
        if html == "CAE":
            raise OSError("portal caído")
        return SimpleNamespace(text=html, raise_for_status=lambda: None)


@pytest.fixture
def portal(monkeypatch):
    def start(auctions, rustic):
        fake = FakePortal(auctions, rustic)
        monkeypatch.setattr(boe, "get_session", lambda cfg: fake)
        monkeypatch.setattr(boe.time, "sleep", lambda s: None)
        return fake

    return start


def test_no_se_pierden_fincas_rusticas_y_se_dice_cuantas_se_omiten(cfg, portal, caplog):
    caplog.set_level("INFO")
    portal(
        {
            "SUB-1": ("URBANA. Vivienda", goods(("Vivienda", "Piso"))),
            "SUB-2": ("Parcela de secano", goods(("Otros", "Parcela de secano"))),
            "SUB-3": ("Suerte de tierra calma", goods((RUSTIC, CALM_LAND))),
        },
        rustic=["SUB-3"],
    )
    rows = boe.fetch_auctions(cfg, "malaga")
    assert [r["id"] for r in rows] == ["boe-SUB-3", "boe-SUB-2"]  # la oficial, primero
    assert rows[0]["price_eur"] == 45_250 and rows[0]["size_m2"] == 20_000
    assert "3 subastas de inmuebles" in caplog.text and "1 que no lo parecen" in caplog.text


def test_cada_lote_de_suelo_es_un_terreno_con_su_valor(cfg, portal):
    price = "<p>Valor Subasta 6.596,90 €</p>"
    fake = portal({"SUB-1": ("Varios", goods(("Vivienda", "Piso")))}, rustic=["SUB-1"])
    lots = {
        "1": goods(("Vivienda", "Piso")),
        "2": price + goods((RUSTIC, "Mitad indivisa de olivar de 3 ha")),
        "3": price + goods((RUSTIC, "Olivar de 4 ha")),
    }
    one = fake.get

    def get(url, params=None, timeout=None):
        if "idLote=" in url:
            html = lots[url.rsplit("=", 1)[1]]
        elif "ver=1" in url:
            html = "<p>Lotes</p><p>3</p><p>Forma adjudicación Separada</p>"
        else:
            return one(url, params, timeout)
        return SimpleNamespace(text=html, raise_for_status=lambda: None)

    fake.get = get
    rows = boe.fetch_auctions(cfg, "malaga", max_details=1)
    assert [r["id"] for r in rows] == ["boe-SUB-1-lote-2", "boe-SUB-1-lote-3"]
    assert [r["price_eur"] for r in rows] == [6596, 6596] and rows[0]["url"].endswith("idLote=2")
    assert "solo se vende una parte: mitad indivisa" in rows[0]["title"]
    assert rows[1]["parcial"] == ""


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("50 % del pleno dominio de olivar", "el 50 %"),
        ("SOCIEDADES CITADAS.17,36% DEL PLENO DOMINIO", "el 17,36 %"),
        ("Una tercera parte indivisa de la finca", "parte indivisa"),
        ("Nuda propiedad de una suerte de tierra", "nuda propiedad"),
        ("Se vende la mitad de la finca rústica", "la mitad"),
        ("La mitad de la finca", "la mitad"),
        ("La mitad de la finca es olivar", ""),
        ("Olivar que ocupa la mitad de la finca", ""),
        ("100 % del pleno dominio de olivar", ""),
        ("Olivar que ocupa el 30 % de la finca", ""),
        ("Finca con una mitad indivisa del pozo", ""),
    ],
)
def test_lo_que_no_vende_la_finca_entera(text, said):
    found = boe.partial_right(text)
    assert said in found and bool(found) == bool(said)


def test_avisa_del_tope(cfg, portal, caplog):
    portal(
        {
            "SUB-1": ("SUBASTA SUB-1 (9 lotes)", goods((RUSTIC, "Olivar de 3 ha"))),
            "SUB-2": ("SUBASTA SUB-2 (4 lotes)", goods(("Vivienda", "Piso"))),
            "SUB-3": ("Olivar", goods((RUSTIC, "Olivar de 4 ha"))),
            "SUB-4": ("Olivar", goods((RUSTIC, "Olivar de 5 ha"))),
        },
        rustic=["SUB-1", "SUB-2", "SUB-3", "SUB-4"],
    )
    rows = boe.fetch_auctions(cfg, "malaga", max_details=2)
    assert [r["id"] for r in rows] == ["boe-SUB-1", "boe-SUB-3"]
    assert "quedan 1 subastas sin mirar" in caplog.text


def test_una_ficha_que_falla_se_dice_y_la_lista_no_se_guarda(cfg, portal, caplog):
    ok = ("Olivar", goods((RUSTIC, "Olivar de 3 ha")))
    fake = portal({"SUB-1": ok, "SUB-2": ("Olivar", "CAE")}, rustic=["SUB-1", "SUB-2"])
    assert len(boe.fetch_auctions(cfg, "malaga")) == 1
    assert "SUB-2" in caplog.text
    fake.auctions["SUB-2"] = ok
    assert len(boe.fetch_auctions(cfg, "malaga")) == 2  # la incompleta no estaba en caché
    seen = fake.details
    assert len(boe.fetch_auctions(cfg, "malaga")) == 2 and fake.details == seen  # esta sí


def test_ni_nombres_ni_nif_en_la_cache_ni_en_las_consultas(cfg, portal, monkeypatch):
    portal({"SUB-1": ("Suerte de tierra calma", goods((RUSTIC, CALM_LAND)))}, rustic=["SUB-1"])
    asked = []

    def nominatim(cfg, query):
        asked.append(query)
        return (37.02, -4.56) if query.startswith("Antequera") else None

    monkeypatch.setattr(geocode, "nominatim_search", nominatim)
    monkeypatch.setattr(geocode, "overpass_place", lambda cfg, name, anchor: asked.append(name))
    [parcel] = boe.load_auctions(cfg, "malaga")
    assert any("Cerro Gordo" in q for q in asked)  # el paraje sí se busca
    assert not any("sub" in q.lower() for q in asked)  # el número de subasta, no
    # El anonimizador no reconoce «vivió…», pero ese nombre tampoco sale.
    assert "Mengano" in parcel.description and not any("Mengano" in q for q in asked)

    cache = "".join(p.read_text(encoding="utf-8") for p in _cache_dir(cfg).glob("*.json"))
    assert "Cerro Gordo" in cache
    for where in (cache, " ".join(asked), parcel.description):
        for secret in ("zutano", "pérez", "fulana", "lopez", "12.345.678"):
            assert secret not in where.lower()
    assert not any("persona" in q.lower() or "nif" in q.lower() for q in asked)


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


def test_un_piso_en_una_parcela_de_un_poligono_no_es_suelo():
    assert not boe.looks_like_land(
        "POLIGONO EL SALADILLO PARCELA IX-4 1º B Torre 4 hoy calle Lorca 13"
    )
    assert boe.looks_like_land("Parcela de secano al sitio de La Torre, 1º lote")
