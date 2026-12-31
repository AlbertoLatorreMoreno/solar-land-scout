"""Avisos del entorno: capacidad de la red, vías pecuarias y otras plantas (sin red)."""

from __future__ import annotations

import pytest

from solar_agent.geo import entorno
from solar_agent.geo.catastro_atom import to_utm
from solar_agent.models import Parcel
from solar_agent.scoring import evaluate_parcel

LAT, LON = 37.0, -4.6


def _parcel(**kw):
    base = dict(id="p", title="p", lat=LAT, lon=LON, size_m2=150_000, coord_precision="exacta")
    return Parcel(**{**base, **kw})


def _row(name, km_east, mw, region="01 - Andalucía", kv="66"):
    x, y = to_utm(LAT, LON, 30)
    x, y = (f"{v:.2f}".replace(".", ",") for v in (x + km_east * 1000, y))
    return f"{region};{name};{name};{x};{y};{kv};{mw}"


def _csv(*rows):
    head = (
        "Comunidad Autónoma;Subestación;Nombre Subestación;Coordenada UTM X;Coordenada UTM Y;"
        "Nivel de Tensión (kV);Capacidad disponible (MW)"
    )
    return "\ufeff" + "\n".join([head, *rows])


class Resp:
    def __init__(self, text="", data=None):
        self.text, self.content, self.data = text, text.encode(), data

    def json(self):
        return self.data


@pytest.fixture
def web(monkeypatch):
    """La página enlaza dos meses; ``web.csv`` es lo que trae el fichero y ``web.asked`` lo pedido."""

    class Web:
        csv = _csv(_row("LLENA", 2, "0"), _row("LLENA", 2, "0", kv="20"), _row("HUECO", 9, "40,64"))
        links = ("2026_12_03_R1299_generación.csv", "2026_11_04_R1299_generación.csv")

        def __init__(self):
            self.asked = []

    site = Web()

    def get(url, params, cfg, timeout=None):
        site.asked.append(url)
        if url.endswith(".html"):
            return Resp("".join(f'<a href="/x/{name}">' for name in site.links))
        return Resp(site.csv)

    monkeypatch.setattr(entorno, "http_get", get)
    return site


def test_la_capacidad_dice_la_mas_cercana_y_la_proxima_con_hueco(cfg, web):
    note = entorno.capacity_note(LAT, LON, cfg)
    assert "LLENA, a 2.0 km, no tiene potencia libre" in note
    assert "HUECO (40.6 MW), a 9.0 km" in note and "03-12-2026" in note
    entorno.capacity_note(LAT, LON + 0.1, cfg)
    assert len(web.asked) == 2 and "2026_12_03" in web.asked[1]  # el último mes, una sola vez


def test_de_varias_barras_cuenta_la_de_mas_hueco_y_solo_andalucia(cfg, web):
    web.csv = _csv(
        _row("LEJANA", 0, "90", region="02 - Aragón"),
        _row("DOBLE", 3, "0"),
        _row("DOBLE", 3, "1.040,50", kv="20"),
    )
    assert "DOBLE, a 3.0 km, tiene 1040.5 MW libres" in entorno.capacity_note(LAT, LON, cfg)


def test_la_capacidad_no_se_mira_fuera_de_andalucia_ni_sin_pagina(cfg, web):
    assert entorno.capacity_note(40.4, -3.7, cfg) == ""
    cfg["apis"]["capacity_page"] = ""
    assert entorno.capacity_note(LAT, LON, cfg) == "" and web.asked == []


def test_el_fichero_tambien_se_lee_en_la_codificacion_de_excel(cfg, web, monkeypatch):
    old = entorno.http_get

    def get(url, params, cfg, timeout=None):
        r = old(url, params, cfg, timeout)
        r.content = r.text.lstrip("\ufeff").encode("cp1252")
        return r

    monkeypatch.setattr(entorno, "http_get", get)
    web.csv = _csv(_row("PEÑARROYA", 2, "5"))
    assert "PEÑARROYA, a 2.0 km, tiene 5.0 MW libres" in entorno.capacity_note(LAT, LON, cfg)


def test_si_no_hay_fichero_no_hay_aviso_ni_se_insiste(cfg, web):
    web.links = ()
    assert entorno.capacity_note(LAT, LON, cfg) == entorno.capacity_note(LAT, LON, cfg) == ""
    assert len(web.asked) == 1


def _way(name, dlat):
    line = [[LON - 0.05, LAT + dlat], [LON + 0.05, LAT + dlat]]
    return {
        "properties": {"NOMBRE": name},
        "geometry": {"type": "MultiLineString", "coordinates": [line]},
    }


def test_las_vias_pecuarias_se_piden_por_paginas_y_se_miden_al_trazado(cfg, monkeypatch):
    monkeypatch.setattr(entorno, "_WAYS_PAGE", 2)
    ways = [_way("CORDEL LEJANO", 0.05), _way("VEREDA", 0.002), _way("COLADA DEL POZO", 0.001)]

    def get(url, params, cfg, timeout=None):
        start = params["startIndex"]
        return Resp(data={"features": ways[start : start + params["count"]]})

    monkeypatch.setattr(entorno, "http_get", get)
    assert entorno.nearest_way(LAT, LON, cfg) == {"name": "Colada Del Pozo", "m": 111}
    assert entorno.nearest_way(LAT + 0.02, LON, cfg) == {}
    assert entorno.nearest_way(40.0, -3.7, cfg) is None  # Madrid: el inventario no lo sabe


@pytest.mark.parametrize("n", [3, 4])  # la última página, a medias y llena
def test_las_vias_se_piden_todas_aunque_el_servicio_recorte_la_pagina(cfg, monkeypatch, n):
    ways = [_way(f"VEREDA {i}", 0.05) for i in range(n - 1)] + [_way("COLADA", 0.001)]

    def get(url, params, cfg, timeout=None):
        start = params["startIndex"]
        return Resp(data={"features": ways[start : start + 2]})

    monkeypatch.setattr(entorno, "http_get", get)
    assert entorno.nearest_way(LAT, LON, cfg)["name"] == "Colada"


def test_si_el_servicio_repite_la_pagina_no_se_pide_sin_fin(cfg, monkeypatch):
    page = Resp(data={"features": [_way("COLADA", 0.001)]})
    monkeypatch.setattr(entorno, "http_get", lambda *a, **k: page)
    assert entorno.nearest_way(LAT, LON, cfg) is None


def test_solo_cuentan_las_plantas_fotovoltaicas_de_un_megavatio(cfg, monkeypatch):
    def plant(name, dlat, mw, tech="Fotovoltaica"):
        props = {"NOMBRE": name, "POTENCIA": mw, "TECNOLOGIA": tech}
        point = {"type": "Point", "coordinates": [LON, LAT + dlat]}
        return {"properties": props, "geometry": point}

    plants = [
        plant("TEJADO", 0.001, "0,2 MW"),
        plant("TERMO", 0.002, "50,0 MW", "TERMOSOLAR"),
        plant("FV GRANDE", 0.01, "50,0 MW"),
    ]
    monkeypatch.setattr(entorno, "http_get", lambda *a, **k: Resp(data={"features": plants}))
    near = entorno.nearest_plant(LAT, LON, cfg)
    assert near["name"] == "FV GRANDE" and near["km"] == pytest.approx(1.11, abs=0.01)


# ── En el veredicto ─────────────────────────────────────────────


def _legal(res):
    return [n for n in res.notes if "incidencia territorial" in n]


def test_la_incidencia_territorial_salta_por_nucleo_por_otra_planta_o_por_tamano(cfg, fake_geo):
    assert not _legal(evaluate_parcel(_parcel(), cfg))
    fake_geo.plant = {"name": "FV GRANDE", "mw": 50.0, "km": 2.0}
    assert "FV GRANDE (50 MW)" in _legal(evaluate_parcel(_parcel(), cfg))[0]
    fake_geo.context["urban_km"] = 1.2
    (note,) = _legal(evaluate_parcel(_parcel(size_m2=1_600_000), cfg))
    assert "a 1.2 km de Pueblo" in note and "FV GRANDE" in note and "pasa de 150 ha" in note


def test_los_avisos_del_entorno_no_cambian_nota_ni_veredicto(cfg, fake_geo):
    before = evaluate_parcel(_parcel(), cfg)
    fake_geo.plant = {"name": "FV", "mw": 50.0, "km": 2.0}
    fake_geo.way = {"name": "Cordel", "m": 40}
    fake_geo.room = "Capacidad: ninguna"
    after = evaluate_parcel(_parcel(), cfg)
    assert (after.overall_score, after.verdict) == (before.overall_score, before.verdict)
    assert any("Vía pecuaria Cordel a ~40 m" in n for n in after.notes)
    assert "Capacidad: ninguna" in after.notes


def test_si_el_inventario_dice_que_no_hay_via_manda_sobre_osm(cfg, fake_geo):
    fake_geo.context.update(via_m=120, via_name="Cordel de Ronda")
    fake_geo.way = {}
    assert not any("REVPA" in n for n in evaluate_parcel(_parcel(), cfg).notes)
    fake_geo.way = None
    assert any("Cordel de Ronda" in n for n in evaluate_parcel(_parcel(), cfg).notes)
