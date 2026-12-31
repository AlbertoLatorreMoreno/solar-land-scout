"""Cliente del Nomenclátor Geográfico de Andalucía (respuestas simuladas)."""

from __future__ import annotations

from solar_agent.geo import catastro_atom as atom
from solar_agent.geo import nomenclator as nga

GML = """<wfs:FeatureCollection xmlns:app="http://www.deegree.org/app"><gml:featureMember>
<app:Entidad><app:nombre>Los Pozuelos</app:nombre><app:tipo>Lugar / Paraje</app:tipo>
<app:municipio>Bollullos de la Mitación</app:municipio>
<app:posicion><gml:Point><gml:pos>-6.126067 37.346415</gml:pos></gml:Point></app:posicion>
</app:Entidad></gml:featureMember><gml:featureMember>
<app:Entidad><app:nombre>Pozuelo Chico</app:nombre><app:tipo>Lugar / Paraje</app:tipo>
<app:municipio>Bollullos de la Mitación</app:municipio>
<app:posicion><gml:Point><gml:pos>-6.12871 37.34185</gml:pos></gml:Point></app:posicion>
</app:Entidad></gml:featureMember><gml:featureMember>
<app:Entidad><app:nombre>Los Pozuelos</app:nombre><app:tipo>Lugar / Paraje</app:tipo>
<app:municipio>Carmona</app:municipio>
<app:posicion><gml:Point><gml:pos>-5.6 37.4</gml:pos></gml:Point></app:posicion>
</app:Entidad></gml:featureMember></wfs:FeatureCollection>"""


class Resp:
    def __init__(self, text):
        self.text = text


def test_busca_filtra_municipio_y_cachea(cfg, monkeypatch):
    calls = []

    def fake_get(url, params, cfg):
        calls.append(params)
        return Resp(GML)

    monkeypatch.setattr(nga, "http_get", fake_get)
    out = nga.nga_search(cfg, "Los Pozuelos", "BOLLULLOS DE LA MITACION")
    assert [i["nombre"] for i in out] == ["Los Pozuelos"]  # «Pozuelo Chico» y Carmona fuera
    assert out[0]["lat"] == 37.346415 and out[0]["lon"] == -6.126067
    flt = calls[0]["FILTER"]
    assert "*P.Z..L.S*" in flt and "*B.LL.LL.S*" in flt  # tolerante a tildes
    assert nga.nga_search(cfg, "Los Pozuelos", "BOLLULLOS DE LA MITACION") == out
    assert len(calls) == 1  # la segunda vez, de la caché


def test_fallo_de_red_no_se_cachea(cfg, monkeypatch):
    def boom(url, params, cfg):
        raise OSError("sin red")

    monkeypatch.setattr(nga, "http_get", boom)
    assert nga.nga_search(cfg, "Montoya", "La Mojonera") == []
    monkeypatch.setattr(nga, "http_get", lambda u, p, c: Resp(GML.replace("Pozuelos", "Montoya")))
    assert nga.nga_search(cfg, "Montoya", "Bollullos de la Mitación")


def test_palabra_clave_ignora_las_genericas():
    assert nga.key_word("Hoyo de Montoya") == "MONTOYA"
    assert nga.key_word("Levante de la Venta de Tolín") == "TOLIN"
    assert nga.key_word("Cortijo de los Almendrillos") == "ALMENDRILLOS"
    assert nga.key_word("La Vega") == "VEGA"


def test_municipios_equivalentes():
    assert nga.municipality_matches("La Palma del Condado", "PALMA CDO LA")
    assert nga.municipality_matches("La Rinconada", "SAN JOSE LA RINCONADA")
    assert nga.municipality_matches("Vélez-Málaga", "VELEZ - MÁLAGA")
    assert not nga.municipality_matches("Puerto Real", "EL PUERTO DE SANTA MARIA")


def _entity(name: str, kind: str, muni: str) -> str:
    return (
        f"<app:Entidad><app:nombre>{name}</app:nombre><app:tipo>{kind}</app:tipo>"
        f"<app:municipio>{muni}</app:municipio><gml:pos>-3.36 36.72</gml:pos></app:Entidad>"
    )


def test_municipio_de_un_nucleo(cfg, monkeypatch):
    """«Castell de Ferro» no es un municipio, sino un núcleo de Gualchos."""
    index = {
        "18": {"18095": {"nombre": "GUALCHOS"}, "18001": {"nombre": "ALBOLOTE"}},
        "29": {"29012": {"nombre": "ALORA"}, "29900": {"nombre": "MALAGA"}},
    }
    town = "Entidad Singular INE"
    xml = "".join(
        _entity(*e)
        for e in [
            ("Castell de Ferro", town, "Gualchos"),
            ("Castillo de Castell de Ferro", "Patrimonio Cultural", "Málaga"),
            ("La Estación", town, "Albolote"),
            ("La Estación", "Población", "Gualchos"),
            ("Estación, La", town, "Álora"),
            ("El Encinar", "Lugar / Paraje", "Álora"),
            ("Álora", "Capital de Municipio", "Álora"),
            ("Álora", "Población", "Gualchos"),
        ]
    )
    xml = f"<wfs:FeatureCollection>{xml}</wfs:FeatureCollection>"
    asked = []
    monkeypatch.setattr(nga, "http_get", lambda url, p, cfg: asked.append(p) or Resp(xml))
    monkeypatch.setattr(atom, "atom_municipalities", lambda cfg, p: index.get(p, {}))
    resolve = atom.resolve_municipality
    assert resolve(cfg, "Granada", "Castell de Ferro") == ("18095", "Gualchos")
    assert "app:tipo" in asked[0]["FILTER"]  # solo núcleos: con los parajes no caben en 500
    assert resolve(cfg, "", "Castell de Ferro") == ("18095", "Gualchos")
    assert atom.find_municipality(cfg, "Granada", "Castell de Ferro") == "18095"
    assert resolve(cfg, "Málaga", "Castell de Ferro") == (None, "Castell de Ferro")
    assert resolve(cfg, "Málaga", "La Estación") == ("29012", "Álora")
    assert resolve(cfg, "Granada", "La Estación")[0] is None  # hay dos: no se adivina
    assert resolve(cfg, "Málaga", "El Encinar")[0] is None  # un paraje no es un núcleo
    assert resolve(cfg, "Málaga", "Álora") == ("29012", "Álora")
    assert nga.settlement_municipalities(cfg, "Alora") == {"Álora"}  # ya es un municipio
