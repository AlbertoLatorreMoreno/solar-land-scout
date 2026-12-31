"""El punto del anuncio cae en otro municipio (sin red)."""

import pytest
from test_evidence import TEXT, WEIGHTS, _muni, mundo  # noqa: F401
from test_verification import _cascade_hit, _parcel, _row, catastro  # noqa: F401

from solar_agent import evidence as ev
from solar_agent import verification as ver
from solar_agent.geo.catastro_atom import from_utm, to_utm
from solar_agent.listing_signals import POINT_AREA, POINT_EXACT, Signals, outside
from solar_agent.scoring import evaluate_parcel

HERE = (37.0, -5.0)
AWAY = (37.1, -5.0)  # 11 km al norte


def test_el_punto_fuera_del_termino():
    muni = _muni()
    assert not outside(muni, Signals(HERE, POINT_EXACT))
    assert outside(muni, Signals(AWAY, POINT_EXACT)) and outside(muni, Signals(AWAY, POINT_AREA))
    assert not outside(muni, Signals(AWAY, "")) and not outside(muni, Signals())
    x, y = to_utm(*HERE, 30)  # la linde del término no es exacta
    assert not outside(muni, Signals(from_utm(x, y - 600, 30), POINT_AREA))


def test_no_se_acepta_si_el_anuncio_situa_la_finca_en_otro_municipio(cfg, mundo):  # noqa: F811
    where = dict(cfg=cfg, weights=WEIGHTS)
    town = ("BOLLULLOS DE LA MITACION", "Sevilla")
    assert ev.locate(TEXT, *town, **where)["status"] == "aceptada"
    out = ev.locate(TEXT, *town, **where, point=AWAY, point_kind=POINT_EXACT)
    assert out["status"] == "ambigua" and "fuera" in out["elsewhere"] and out["ranking"]
    # Con la referencia de una parcela de aquí no hay duda.
    text = f"{TEXT} REFERENCIA 41016A00400056"
    out = ev.locate(text, *town, **where, point=AWAY, point_kind=POINT_EXACT)
    assert out["status"] == "aceptada"


def test_un_numero_de_parcela_no_basta_si_nada_mas_cuadra():
    odd = {"superficie": ">50%", "clase": "rustica", "cultivo": "si", "linde": "si"}
    levels = {"C": odd, "P": {**odd, "paraje": "dentro"}, "A": {**odd, "superficie": "<=50%"}}

    def status(kind, by_number=("X",)):
        found = [ev.Candidate("X", 50_000.0, direct="explicita", levels=levels[kind])]
        dossier = ev.Dossier("ok", found, zone=10, text_area=5_000, by_number=list(by_number))
        return ev.decide(dossier, WEIGHTS, accept_p=0.5)

    out = status("C")
    assert out["status"] == "ambigua" and ver._contradicted(out, "X")
    assert status("P")["status"] == status("A")["status"] == "aceptada"
    assert status("C", by_number=())["status"] == "aceptada"  # la referencia dice el municipio
    note = ver._missing_citation(_parcel(), out)
    assert "mide 50.000 m²" in note and "comprueba el dato o el municipio" in note
    # Si cita otra que sí está situada, serán varias: el municipio no está en duda.
    out["ranking"].append({**out["ranking"][0], "ref": "Y", "unplaced": False})
    assert not ver._missing_citation(_parcel(), out)


@pytest.mark.usefixtures("fake_geo", "catastro")
def test_la_cascada_no_salta_el_aviso_y_se_dice_por_que(cfg, monkeypatch):
    cfg["verifier"]["evidence"] = True
    rows = [_row("14021A00500101", 0.6)]
    res = {"status": "ambigua", "ranking": rows, "p_none": 0.3}
    monkeypatch.setattr(ver.evidence, "locate", lambda *a, **k: res)
    _cascade_hit(monkeypatch)
    assert ver._by_rules(_parcel(), cfg)[1]
    res["elsewhere"] = "el punto de su mapa cae fuera del municipio"
    assert ver._by_rules(_parcel(), cfg)[1] is None
    r = ver.verify_result(evaluate_parcel(_parcel(), cfg), cfg)
    assert r.verification["status"] == "ambigua"
    assert "Comprueba el municipio" in r.notes[-1] and "cae fuera" in r.notes[-1]


def test_que_falte_el_cultivo_no_senala_a_nadie():
    counts = {"cultivo": {"si": 500, "no": 499, "sin_dato": 1}}
    assert ev._ratio("cultivo", "sin_dato", counts, WEIGHTS) == 1.0
    assert ev._ratio("cultivo", "si", counts, WEIGHTS) > 1.0
