"""Parcelas de un municipio desde el ATOM INSPIRE del Catastro (GML simulado)."""

from __future__ import annotations

import time

import requests

from solar_agent.geo import catastro_atom as atom


def _parcel(ref, x0, y0, x1, y1):
    ring = f"{x0} {y0} {x1} {y0} {x1} {y1} {x0} {y1} {x0} {y0}"
    area = abs((x1 - x0) * (y1 - y0))
    return f"""<member><cp:CadastralParcel gml:id="ES.SDGC.CP.{ref}">
<cp:areaValue uom="m2">{area}</cp:areaValue><cp:geometry>
<gml:MultiSurface srsName="http://www.opengis.net/def/crs/EPSG/0/25830"><gml:surfaceMember>
<gml:Surface><gml:patches><gml:PolygonPatch><gml:exterior><gml:LinearRing>
<gml:posList srsDimension="2">{ring}</gml:posList></gml:LinearRing></gml:exterior>
</gml:PolygonPatch></gml:patches></gml:Surface></gml:surfaceMember></gml:MultiSurface>
</cp:geometry><cp:referencePoint><gml:Point><gml:pos>{(x0 + x1) / 2} {(y0 + y1) / 2}</gml:pos>
</gml:Point></cp:referencePoint></cp:CadastralParcel></member>"""


X, Y = atom.to_utm(37.0, -5.0, 30)  # un punto en el huso 30
GML = (
    "<FeatureCollection>"
    + "".join(
        [
            _parcel("41016A00400056", X, Y, X + 100, Y + 50),  # la parcela
            _parcel("41016A00409006", X + 100, Y - 50, X + 110, Y + 100),  # camino al este
            _parcel("41016A00400057", X, Y + 50, X + 100, Y + 120),  # vecina al norte
            _parcel("41020A01000001", X, Y - 80, X + 100, Y),  # otro término al sur
        ]
    )
    + "</FeatureCollection>"
)


def test_lee_parcelas_huso_y_superficie():
    zone, parcels = atom.parse_gml(GML)
    assert zone == 30 and len(parcels) == 4
    assert parcels["41016A00400056"].area_m2 == 5000
    assert atom.is_public_domain("41016A00409006") and not atom.is_public_domain("41016A00400056")


def test_linderos_por_geometria():
    zone, parcels = atom.parse_gml(GML)
    muni = atom.Municipality("41016", zone, parcels)
    got = {(n["rumbo"], n["tipo"]) for n in muni.neighbours("41016A00400056")}
    assert got == {("E", "dominio_publico"), ("N", "parcela"), ("S", "otro_termino")}


def test_parcelas_cerca_de_un_punto():
    zone, parcels = atom.parse_gml(GML)
    muni = atom.Municipality("41016", zone, parcels)
    near = muni.near(37.0, -5.0, 120)
    assert near[0][0].ref in {"41016A00400056", "41020A01000001"}
    assert all(d <= 120 for _, d in near)
    assert muni.near(37.5, -5.0, 500) == []


def test_municipio_sin_provincia_exige_nombre_exacto_y_unico(cfg, monkeypatch):
    index = {"29": {"29012": {"nombre": "ALORA"}}, "14": {"14007": {"nombre": "BAENA"}},
             "23": {"23001": {"nombre": "REPETIDO"}}, "18": {"18001": {"nombre": "REPETIDO"}}}  # fmt: skip
    monkeypatch.setattr(atom, "atom_municipalities", lambda cfg, p: index.get(p, {}))
    assert atom.find_municipality(cfg, "", "Baena") == "14007"
    assert atom.find_municipality(cfg, "", "Baen") is None
    assert atom.find_municipality(cfg, "", "Repetido") is None


def test_si_el_servidor_no_contesta_no_se_insiste(cfg, monkeypatch):
    now, asked = [time.time()], []

    class Mudo:
        def get(self, url, timeout):
            asked.append(url)
            raise requests.ConnectTimeout("no contesta")

    monkeypatch.setattr(atom, "get_session", lambda cfg: Mudo())
    monkeypatch.setattr(atom.time, "time", lambda: now[0])
    assert atom.municipality_parcels(cfg, "14007") is None
    assert atom.find_municipality(cfg, "", "Baena") is None  # sin provincia: las ocho
    assert len(asked) == 1
    now[0] += atom._PAUSE_S + 1
    assert atom.atom_municipalities(cfg, "14") == {} and len(asked) == 2


def test_un_indice_con_error_no_para_los_demas(cfg, monkeypatch):
    class Resp:
        text = '<link href="https://x/29/29012-ALORA/A.ES.SDGC.CP.29012.zip"/>'

        def __init__(self, url):
            self.broken = "/14/" in url

        def raise_for_status(self):
            if self.broken:
                raise requests.HTTPError("500")

    session = type("S", (), {"get": lambda self, url, timeout: Resp(url)})()
    monkeypatch.setattr(atom, "get_session", lambda cfg: session)
    assert atom.atom_municipalities(cfg, "14") == {}
    assert atom.atom_municipalities(cfg, "29")["29012"]["nombre"] == "ALORA"


def test_codigo_de_municipio_por_nombre(cfg, monkeypatch):
    munis = {
        "41016": {"nombre": "BOLLULLOS DE LA MITACION", "url": "u1"},
        "41085": {"nombre": "LA RINCONADA", "url": "u2"},
        "21054": {"nombre": "LA PALMA DEL CONDADO", "url": "u3"},
    }
    monkeypatch.setattr(atom, "atom_municipalities", lambda cfg, prov: munis)
    assert atom.find_municipality(cfg, "Sevilla", "BOLLULLOS DE LA MITACION") == "41016"
    assert atom.find_municipality(cfg, "Sevilla", "SAN JOSE LA RINCONADA") == "41085"
    assert atom.find_municipality(cfg, "Huelva", "PALMA CDO LA") == "21054"
    assert atom.find_municipality(cfg, "Sevilla", "CARMONA") is None
    assert atom.find_municipality(cfg, "Madrid", "MADRID") is None


def test_vecinas_urbanas_no_son_otro_termino():
    gml = (
        "<FeatureCollection>"
        + _parcel("0011016VH6000N", X, Y, X + 50, Y + 50)
        + _parcel("0011017VH6000N", X + 50, Y, X + 100, Y + 50)
        + "</FeatureCollection>"
    )
    zone, parcels = atom.parse_gml(gml)
    muni = atom.Municipality("41016", zone, parcels)
    assert [(n["rumbo"], n["tipo"]) for n in muni.neighbours("0011016VH6000N")] == [
        ("E", "parcela")
    ]
