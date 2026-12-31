"""El texto sitúa la finca en otro municipio, y fincas de varias parcelas (todo inventado)."""

from __future__ import annotations

import pytest
from test_extract import FakeCatastro
from test_verification import _parcel, catastro  # noqa: F401

from solar_agent import evidence as ev
from solar_agent import verification as ver
from solar_agent.bench import dataset as ds
from solar_agent.geo.municipios import municipios_del_texto
from solar_agent.geo.ocr import control_letters
from solar_agent.scoring import evaluate_parcel
from solar_agent.textparse import refs_from_text, sealed_refs_from_text


def _full(ref: str) -> str:
    return f"{ref}0000{control_letters(ref + '0000')}"


# ── Qué municipio dice el texto ──────────────────────────────────────


@pytest.mark.parametrize(
    ("portal", "text", "expected"),
    [
        ("Córdoba", "Dehesa ubicada entre Espiel y Belmez (Córdoba).", 2),
        ("Utrera", "¿Cerca de todo?Vendo olivar localizado en LOS MOLARES.", 1),
        ("Lucena", "Olivar en término municipal de Cabra, de cabida dos hectáreas.", 1),
        ("Atarfe", "Huerta sita en la localidad de Granada.", 1),
        ("Málaga", "La finca se encuentra en Vélez-Málaga, con agua.", 1),
        # Cerca no es dentro.
        ("Utrera", "Finca a 10 km de Osuna y cerca de Osuna, situada a 5 minutos de Osuna.", 0),
        ("Istán", "Finca limítrofe con otra situada en el término municipal de Ojén.", 0),
        ("Istán", "Linda con el término municipal de Ojén.", 0),
        # Calles, carreteras, apellidos y palabras corrientes.
        (
            "Sevilla",
            "Calle Osuna. Finca en la carretera de Osuna a Écija, situada en Ronda Norte",
            0,
        ),
        ("Sevilla", "Parcela situada en olivares centenarios. Vendedor: Juan Carmona.", 0),
        # La provincia, la agencia y un paraje que se llama como un pueblo de otra provincia.
        ("Cártama", "Finca situada en Málaga.", 0),
        ("Motril", "Somos una agencia inmobiliaria situada en Almuñécar.", 0),
        ("Manilva", "Parcelas situadas en Úbeda, junto al río.", 0),
        ("Manilva", "Olivar en término de Úbeda, de cabida dos hectáreas.", 1),
        # Si nombra también el del anuncio, no se contradicen.
        ("Lucena", "Finca en término de Cabra y en término de Lucena.", 0),
        ("Castell de Ferro", "Finca situada en Motril.", 0),  # un núcleo: no se sabe de quién es
        ("", "Finca situada en Motril.", 0),
        ("Motril", "", 0),
    ],
)
def test_otro_municipio_en_el_texto(portal, text, expected):
    assert len(municipios_del_texto(text, portal)) == expected


# ── Qué se hace con él ───────────────────────────────────────────────

OWN, OTHER = "14021A00500012", "14013A00500012"


def _card(ref: str, status: str = "aceptada", direct: str = "", p: float = 0.95) -> dict:
    row = {"ref": ref, "p": p, "area_m2": 14_000.0, "direct": direct, "names": [], "dist_m": None}
    return {"status": status, "ranking": [{**row, "levels": {}, "ratios": {}}], "p_none": 0.0}


@pytest.fixture
def fichas(cfg, monkeypatch, tmp_path):
    cfg["verifier"]["evidence"] = True
    weights = tmp_path / "w.json"
    weights.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(ev, "WEIGHTS_FILE", weights)
    monkeypatch.setattr(ver, "_cascade", lambda *a: None)
    cards = {"Baena": _card(OWN), "CABRA": _card(OTHER)}
    monkeypatch.setattr(
        ev, "locate", lambda text, town, *a, **k: cards.get(town, {"status": "sin_municipio"})
    )
    return cards


def test_con_dos_municipios_no_se_acepta_sola_ninguna(cfg, fichas, monkeypatch):
    text = "Olivar en término de Cabra, polígono 5, parcela 12."
    dossier, found = ver._by_rules(_parcel(description=text), cfg)
    assert found is None and dossier["status"] == "ambigua"
    assert [r["ref"] for r in dossier["ranking"]] == [OWN, OTHER]
    # Tampoco si no se puede mirar en el otro, ni si solo acepta una de las dos fichas.
    del fichas["CABRA"]
    dossier, found = ver._by_rules(_parcel(description=text), cfg)
    assert found is None and dossier["unseen"] == ["CABRA"]
    # La cascada busca el polígono y la parcela solo en el del portal: tampoco vale.
    monkeypatch.setattr(ver, "_cascade", lambda *a: {"ref_catastral": OWN})
    fichas["Baena"] = _card(OWN, "ambigua")
    assert ver._by_rules(_parcel(description=text), cfg)[1] is None
    fichas.update(Baena=_card(OWN, "ambigua"), CABRA=_card(OTHER))
    dossier, found = ver._by_rules(_parcel(description=text), cfg)
    assert found is None and dossier["ranking"][0]["ref"] == OTHER


def test_sin_mapa_tampoco_vale_la_primera_que_encuentre_la_cascada(cfg, fichas, monkeypatch):
    fichas.clear()
    monkeypatch.setattr(ver, "_cascade", lambda *a: {"ref_catastral": OWN})

    def found(text, **kw):
        return ver._by_rules(_parcel(description=text, **kw), cfg)[1]

    assert found("Olivar, polígono 5, parcela 12.")
    assert not found("Olivar en término de Cabra, polígono 5, parcela 12.")
    assert found(f"Olivar en término de Cabra, referencia {OWN}.")
    assert not found(f"Referencias {OWN} y 14021A00600034.")
    assert found("Olivar en término de Cabra.", ref_catastral=OWN)


def test_ni_el_agente_ni_un_repetido_se_saltan_la_duda(
    cfg,
    fake_geo,
    catastro,  # noqa: F811
    fichas,
    monkeypatch,
):
    ref = FakeCatastro.REF
    fichas["Baena"] = {**_card(ref, "ambigua"), "elsewhere": "el punto que da cae fuera"}
    monkeypatch.setattr(
        "solar_agent.agents.verifier.locate_with_agent",
        lambda *a, **k: {"method": "agente", "source": "agente", "ref_catastral": ref,
                         "confidence": "alta", "evidence": []},
    )  # fmt: skip
    ad = evaluate_parcel(_parcel(), cfg)
    r = ver.verify_result(ad, cfg, use_agent=True)
    v = r.verification
    assert v["status"] == "ambigua" and "fuera de Baena" in v["reasons"][0]
    # Otro anuncio de la misma finca la sitúa si da su referencia, que dice el municipio.
    twin = _parcel(id="p2", description="Polígono 5, parcela 12.")
    hit = {"method": "pruebas", "source": "x", "ref_catastral": ref, "evidence": []}
    monkeypatch.setattr(ver, "_from_twins", lambda *a: dict(hit))
    status = [
        ver.verify_result(evaluate_parcel(_parcel(), cfg), cfg, twins=[t]).verification["status"]
        for t in (twin, _parcel(id="p2", description=f"Referencia {ref}."))
    ]
    assert status == ["ambigua", "verificada"]


def test_sin_contradiccion_no_cambia_nada(cfg, fichas):
    dossier, found = ver._by_rules(_parcel(), cfg)
    assert found["ref_catastral"] == OWN and "towns" not in dossier


def test_la_referencia_completa_dice_el_municipio(cfg, fichas):
    fichas.update(Baena=_card(OWN, "ambigua"), CABRA=_card(OTHER, direct="explicita"))
    text = f"Olivar en término de Cabra, referencia {_full(OTHER)}."
    assert ver._by_rules(_parcel(description=text), cfg)[1]["ref_catastral"] == OTHER


def test_vale_el_municipio_del_texto_si_es_el_de_la_parcela(
    cfg,
    fake_geo,
    catastro,  # noqa: F811
    fichas,
):
    ref = FakeCatastro.REF  # de Baena, y el portal dice Cabra
    fichas.update(Cabra=_card(OTHER, "ambigua"), BAENA=_card(ref, direct="explicita"))
    text = f"Olivar en término de {{}}, referencia {_full(ref)}."
    r = ver.verify_result(
        evaluate_parcel(_parcel(municipality="Cabra", description=text.format("Baena")), cfg), cfg
    )
    assert r.verification["status"] == "verificada" and r.parcel.ref_catastral == ref
    assert "el anuncio la pone en Cabra, pero su texto y la parcela son de Baena" in r.notes[1]


def test_la_nota_avisa_de_la_duda(cfg, fake_geo, catastro, fichas):  # noqa: F811
    del fichas["CABRA"]
    text = "Olivar en término de Cabra."
    r = ver.verify_result(evaluate_parcel(_parcel(description=text), cfg), cfg)
    assert r.verification["status"] == "ambigua"
    assert "El texto la sitúa en Cabra, pero el anuncio la pone en Baena" in r.notes[-1]
    assert "No se ha podido mirar en Cabra" in r.notes[-1]


# ── Una casa no es la finca ──────────────────────────────────────────


def test_una_casa_deja_su_sitio_en_la_lista(cfg, catastro):  # noqa: F811
    def row(ref, area, direct=""):
        return {**_card(ref, direct=direct)["ranking"][0], "area_m2": area}

    house, plot = "1234567UG0123N", "7654321UG0123N"

    def shown(said, direct=""):
        rows = [row(house, 141.0, direct), row(plot, 9_000.0), row(OWN, 14_000.0)]
        res = {"status": "ambigua", "ranking": rows}
        return [c["ref"] for c in ver._shortlist(res, cfg, "Baena", said)]

    assert shown(14_000) == [plot, OWN]
    assert shown(150) == shown(None) == [house, plot, OWN]
    assert shown(14_000, "explicita") == [house, plot, OWN]  # la cita el texto


# ── Varias parcelas citadas ──────────────────────────────────────────


def _cited(said: float, areas: dict[str, float], sealed=()) -> dict:
    found = [ev.Candidate(ref, area, direct="explicita") for ref, area in areas.items()]
    return ev.decide(ev.Dossier("ok", found, zone=5000, text_area=said, sealed=list(sealed)))


def test_con_sus_referencias_completas_el_margen_es_el_de_una_parcela_sola():
    areas = {"A": 60_000.0, "B": 45_000.0, "C": 8_000.0}  # suman un 13 % más
    assert "group" not in _cited(100_000, areas)
    assert "group" not in _cited(100_000, areas, "AB")  # de una solo da polígono y parcela
    assert _cited(100_000, areas, "ABC")["group"] == ["A", "B", "C"]
    assert "group" not in _cited(80_000, areas, "ABC")  # un 41 %
    # Una sola ya mide lo anunciado: la otra puede ser otra finca que también se vende.
    assert "group" not in _cited(100_000, {"A": 99_000.0, "B": 20_000.0}, "AB")


def test_si_el_conjunto_mide_lo_anunciado_no_se_da_solo_la_mayor():
    levels = {"superficie": "<=50%"}
    found = [
        ev.Candidate("A", 50_000.0, direct="explicita", levels={**levels, "punto": "dentro"}),
        ev.Candidate("B", 21_000.0, direct="explicita", levels={"punto": ">1000"}),
    ]
    zone = {"punto": {">1000": 4999, "dentro": 1}, "superficie": {">50%": 4999, "<=50%": 1}}
    res = ev.decide(ev.Dossier("ok", found, zone=5000, zone_counts=zone, text_area=71_000.0))
    assert res["ranking"][0]["p"] >= ev.ACCEPT_P and res["group"] == ["A", "B"]


def test_referencias_completas_del_texto():
    one, two = _full("14021A00500012"), _full("14021A00600034")
    assert sealed_refs_from_text(f"Referencias {one} y 14021A00600034.") == {one[:14]}
    # El portal se come el salto de renglón entre dos.
    assert refs_from_text(f"RC: {one}{two}.") == [one[:14], two[:14]]
    assert sealed_refs_from_text(f"Olivar. Linda al norte con la {one}.") == set()
    wrong = one[:-2] + ("AA" if one[-2:] != "AA" else "BB")
    assert not sealed_refs_from_text(wrong) and not refs_from_text(wrong)


# ── La clave de respuesta del benchmark ──────────────────────────────


def test_una_referencia_mal_copiada_no_es_la_verdad(cfg, monkeypatch):
    fake = FakeCatastro()
    monkeypatch.setattr(ds, "cadastral_ref_details", fake.details)
    monkeypatch.setattr(ds, "cadastral_ref_to_coords", fake.coords)
    good = _full(FakeCatastro.REF)
    bad = good[:-2] + ("AA" if good[-2:] != "AA" else "BB")

    def gold(ref: str):
        fields = {
            "Descripción": "RUSTICA: olivar de secano en el paraje Talegón, término de Baena.",
            "Localidad": "BAENA",
            "Referencia catastral": ref,
        }
        lot = {"category": "Finca rústica", "fields": fields}
        return ds.make_case("SUB-1", lot, "Córdoba", cfg).gold["ref_catastral"]

    assert gold(good) == gold(FakeCatastro.REF) == FakeCatastro.REF
    assert gold(bad) is None
