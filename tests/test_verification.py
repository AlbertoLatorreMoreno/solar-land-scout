"""Verificación de candidatos: validación determinista, cascada y recalificación."""

from __future__ import annotations

import pytest
from test_extract import FakeCatastro

from solar_agent import verification as ver
from solar_agent.models import Parcel
from solar_agent.scoring import evaluate_parcel


@pytest.fixture
def catastro(monkeypatch):
    fake = FakeCatastro()
    monkeypatch.setattr(ver, "cadastral_ref_details", fake.details)
    monkeypatch.setattr(ver, "cadastral_ref_to_coords", fake.coords)
    monkeypatch.setattr(ver, "local_parcel", lambda *a, **k: None)  # sin descargas
    return fake


def _parcel(**kw) -> Parcel:
    base = dict(
        id="p1", title="Olivar en Baena", lat=37.62, lon=-4.32, size_m2=14_000,
        municipality="Baena", source="idealista", coord_precision="aproximada",
        description="Olivar en el paraje Talegón, término de Baena.",
    )  # fmt: skip
    base.update(kw)
    return Parcel(**base)


@pytest.mark.parametrize(
    ("catastro_name", "listing", "expected"),
    [
        ("BAENA", "Baena", True),
        ("VELEZ-MALAGA", "Vélez-Málaga", True),
        ("ALORA", "Álora", True),
        ("CABRA", "Baena", False),
        ("BAENA", "", None),
    ],
)
def test_municipio_coherente(catastro_name, listing, expected):
    assert ver.municipality_matches(catastro_name, listing) is expected


def test_validacion_acepta_la_parcela_buena(cfg, catastro):
    v = ver.validate_location(FakeCatastro.REF, municipality="Baena", surface_m2=14_000, cfg=cfg)
    assert v["ok"] and v["cls"] == "RU" and (v["lat"], v["lon"]) == (37.6, -4.3)
    assert v["checks"] == {
        "exists": True,
        "coords": True,
        "municipality": True,
        "surface_diff": 0.024,
        "surface": True,
    }


@pytest.mark.parametrize(
    ("ref", "muni", "m2", "reason"),
    [
        ("14021A09999999", "Baena", 14_000, "no existe"),
        (FakeCatastro.REF, "Cabra", 14_000, "municipio incoherente"),
        (FakeCatastro.REF, "Baena", 30_000, "superficie incompatible"),
    ],
)
def test_validacion_rechaza(cfg, catastro, ref, muni, m2, reason):
    v = ver.validate_location(ref, municipality=muni, surface_m2=m2, cfg=cfg)
    assert not v["ok"] and reason in " ".join(v["reasons"])


def test_sin_superficie_en_el_anuncio_no_se_comprueba_pero_no_falla(cfg, catastro):
    v = ver.validate_location(FakeCatastro.REF, municipality="Baena", surface_m2=None, cfg=cfg)
    assert v["ok"] and v["checks"]["surface"] is None


def _cascade_hit(monkeypatch, ref=FakeCatastro.REF):
    def fake(parcel, cfg, **kw):
        return {"ok": True, "ref_catastral": ref, "source": "Catastro (polígono/parcela)"}

    monkeypatch.setattr(ver, "geolocate_listing", fake)


def test_cascada_verifica_y_recalifica_en_la_parcela_real(cfg, fake_geo, catastro, monkeypatch):
    _cascade_hit(monkeypatch)
    fake_geo.protected.update(inside=True, name="Sierra", code="ES0000", type="ZEC")
    r = evaluate_parcel(_parcel(), cfg)
    r.candidate = ["N1", "N2"]
    assert r.provisional and r.verdict == "REVISAR"
    r2 = ver.verify_result(r, cfg)
    # En la parcela real ya puede descartar.
    assert r2.verdict == "DESCARTAR" and not r2.provisional
    assert r2.parcel.coord_precision == "exacta" and r2.parcel.ref_catastral == FakeCatastro.REF
    assert r2.candidate == ["N1", "N2"]
    v = r2.verification
    assert v["status"] == "verificada" and v["method"] == "cascada"
    assert v["previous"]["verdict"] == "REVISAR" and v["moved_km"] > 0
    assert r2.notes[0].startswith("📍 Ubicación verificada por cascada")


def test_parcela_verificada_urbana_se_descarta(cfg, fake_geo, catastro, monkeypatch):
    _cascade_hit(monkeypatch)
    details = catastro.details
    monkeypatch.setattr(ver, "cadastral_ref_details", lambda rc, c: {**details(rc, c), "cls": "UR"})
    r2 = ver.verify_result(evaluate_parcel(_parcel(), cfg), cfg)
    assert r2.verdict == "DESCARTAR" and "suelo urbano según el Catastro" in " ".join(r2.notes)


def test_ubicacion_que_no_pasa_la_validacion_no_cuenta(cfg, fake_geo, catastro, monkeypatch):
    _cascade_hit(monkeypatch)
    r = evaluate_parcel(_parcel(municipality="Cabra"), cfg)
    r2 = ver.verify_result(r, cfg)
    assert r2 is r and r2.provisional and r2.verification["status"] == "rechazada"
    assert r2.parcel.coord_precision == "aproximada"


def test_sin_pistas_sigue_provisional_y_nunca_se_descarta_por_eso(cfg, fake_geo, monkeypatch):
    monkeypatch.setattr(ver, "geolocate_listing", lambda *a, **k: {"ok": False})
    r = evaluate_parcel(_parcel(), cfg)
    r2 = ver.verify_result(r, cfg)
    assert r2.verdict == r.verdict == "VIABLE" and r2.provisional
    assert r2.verification == {"status": "no_encontrada", "method": "cascada"}
    assert "con --verificar la buscaría el agente" in r2.notes[-1]


def test_solo_se_verifican_los_candidatos(cfg, fake_geo, catastro, monkeypatch):
    cfg["verifier"].update(n1=1, n2=0)
    seen = []

    def fake(parcel, cfg, **kw):
        seen.append(parcel.id)
        return {"ok": False}

    monkeypatch.setattr(ver, "geolocate_listing", fake)
    results = [evaluate_parcel(_parcel(id=i, size_m2=m2), cfg) for i, m2 in
               (("grande", 150_000), ("mediana", 40_000))]  # fmt: skip
    out = ver.verify_candidates(results, cfg)
    assert seen == ["grande"] and [r.candidate for r in out] == [["N1"], []]


def test_el_texto_que_recibe_el_agente_esta_anonimizado(cfg):
    p = _parcel(description="Finca de JUAN GARCIA LOPEZ, con N.I.F. 12.345.678-Z, en Baena.")
    listing = ver.listing_from_parcel(p, cfg)
    assert "12.345.678-Z" not in listing.text
    assert listing.municipality == "Baena" and listing.surface_m2 == 14_000


# ── Ficha de pruebas ─────────────────────────────────────────────────


def _row(ref, p, m2=14_340.0):
    return {"ref": ref, "p": p, "area_m2": m2, "dist_m": 120, "direct": "", "names": ["TALEGON"],
            "levels": {"nombre": "todo"}, "ratios": {"nombre": 9.0}}  # fmt: skip


@pytest.fixture
def ficha(cfg, monkeypatch, tmp_path):
    """Activa la ficha con un resultado a medida: ``ficha["res"]``."""
    state = {"res": None, "provinces": []}
    cfg["verifier"]["evidence"] = True
    weights = tmp_path / "w.json"
    weights.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(ver.evidence, "WEIGHTS_FILE", weights)

    def fake(text, muni, province, cfg, *, area_m2=None, hints=None, **anuncio):
        state["provinces"].append(province)
        if hints:
            state["hints"] = hints
            return state["with_hints"]
        if province and state.get("other_province"):
            return {"status": "sin_municipio", "ranking": [], "p_none": 1.0}
        return state["res"]

    monkeypatch.setattr(ver.evidence, "locate", fake)
    monkeypatch.setattr(ver, "geolocate_listing", lambda *a, **k: {"ok": False})
    return state


def test_la_ficha_acepta_y_recalifica_sin_cortar_por_superficie(cfg, fake_geo, catastro, ficha):
    ficha["res"] = {"status": "aceptada", "ranking": [_row(FakeCatastro.REF, 0.97)], "p_none": 0.0}
    # 30.000 m² en el anuncio: el ±25 % la rechazaría, pero la ficha ya lo ha sopesado.
    r2 = ver.verify_result(evaluate_parcel(_parcel(size_m2=30_000), cfg), cfg)
    v = r2.verification
    assert v["status"] == "verificada" and v["method"] == "pruebas" and v["confidence"] == "97%"
    assert "TALEGON" in v["evidence"][0] and v["checks"]["surface"] is False
    assert r2.provisional and r2.parcel.ref_catastral == FakeCatastro.REF  # 14.340 de 30.000
    assert any("tendrá más parcelas" in n for n in r2.notes)  # mide menos de la mitad


def test_finca_de_varias_parcelas(cfg, fake_geo, catastro, ficha):
    rows = [_row(FakeCatastro.REF, 0.5), _row("14021A00500101", 0.4, 6_000.0)]
    ficha["res"] = {"status": "aceptada", "ranking": rows, "p_none": 0.0,
                    "group": [r["ref"] for r in rows]}  # fmt: skip
    r2 = ver.verify_result(evaluate_parcel(_parcel(size_m2=20_340), cfg), cfg)
    v = r2.verification
    assert not any("tendrá más parcelas" in n for n in r2.notes)
    assert v["status"] == "verificada" and v["parcels"] == [r["ref"] for r in rows]
    assert v["catastro_surface_m2"] == 20_340 and "suman 20.340 m²" in v["evidence"][0]


def test_grupo_de_los_planos_en_un_nucleo(cfg, fake_geo, catastro, ficha, monkeypatch):
    """El anuncio dice el núcleo, no el municipio, y los planos señalan dos parcelas."""
    rows = [_row(FakeCatastro.REF, 0.1), _row("14021A00500101", 0.1, 6_000.0)]
    ficha["res"] = {"status": "aceptada", "ranking": rows, "p_none": 0.0,
                    "group": [r["ref"] for r in rows], "group_from": "planos"}  # fmt: skip
    listing = evaluate_parcel(_parcel(size_m2=20_340, municipality="Albendín"), cfg)
    assert ver.verify_result(listing, cfg).verification["status"] == "rechazada"
    monkeypatch.setattr(ver, "settlement_municipalities", lambda cfg, name: {"Baena"})
    v = ver.verify_result(listing, cfg).verification
    assert v["status"] == "verificada" and v["checks"]["municipality"] is True
    assert v["evidence"][0].startswith("los planos señalan 2 parcelas que suman 20.340 m²")


def test_la_ficha_ambigua_deja_tres_para_elegir(cfg, fake_geo, catastro, ficha):
    rows = [_row(FakeCatastro.REF, 0.4), *(_row(f"14021A0050010{i}", 0.1) for i in range(4))]
    ficha["res"] = {"status": "ambigua", "ranking": rows, "p_none": 0.2}
    r = evaluate_parcel(_parcel(), cfg)
    r2 = ver.verify_result(r, cfg)
    v = r2.verification
    assert v["status"] == "ambigua" and r2.provisional and r2.verdict == r.verdict
    assert [c["ref"] for c in v["candidates"]] == [x["ref"] for x in rows[:3]]
    assert v["candidates"][0]["lat"] == 37.6 and "60%" in r2.notes[-1]


def test_propuesta_rechazada_conserva_las_candidatas(cfg, fake_geo, catastro, ficha, monkeypatch):
    rows = [_row(FakeCatastro.REF, 0.4), _row("14021A00500101", 0.2)]
    ficha["res"] = {"status": "ambigua", "ranking": rows, "p_none": 0.4}
    monkeypatch.setattr(
        "solar_agent.agents.verifier.locate_with_agent",
        lambda *a, **k: {"method": "agente", "source": "agente", "ref_catastral": "14021A09999999",
                         "confidence": "alta", "evidence": []},
    )  # fmt: skip
    r2 = ver.verify_result(evaluate_parcel(_parcel(), cfg), cfg, use_agent=True)
    v = r2.verification
    assert v["status"] == "ambigua" and r2.provisional and "no existe" in v["reasons"][0]
    assert [c["ref"] for c in v["candidates"]] == [x["ref"] for x in rows]
    assert "no pasa la validación" in r2.notes[-1] and "14021A00500101" in r2.notes[-1]


def test_elegida_a_mano_se_comprueba_y_recalifica(cfg, fake_geo, catastro, ficha):
    r2 = ver.verify_result(
        evaluate_parcel(_parcel(size_m2=30_000), cfg), cfg, chosen_ref=FakeCatastro.REF
    )
    assert r2.verification["status"] == "verificada" and r2.verification["method"] == "a mano"
    assert ficha["provinces"] == []  # ya no hace falta la ficha
    # Una referencia que no existe o de otro municipio no cuela, aunque se elija a mano.
    bad = ver.verify_result(
        evaluate_parcel(_parcel(municipality="Cabra"), cfg), cfg, chosen_ref=FakeCatastro.REF
    )
    assert bad.verification["status"] == "rechazada"


def test_la_ficha_prueba_fuera_de_la_provincia_configurada(cfg, fake_geo, catastro, ficha):
    ficha.update(other_province=True)
    ficha["res"] = {"status": "aceptada", "ranking": [_row(FakeCatastro.REF, 0.95)], "p_none": 0.0}
    r2 = ver.verify_result(evaluate_parcel(_parcel(), cfg), cfg)
    assert ficha["provinces"] == ["MALAGA", ""] and r2.verification["status"] == "verificada"


def test_sin_pesos_guardados_no_hay_ficha(cfg, fake_geo, ficha, monkeypatch, tmp_path):
    monkeypatch.setattr(ver.evidence, "WEIGHTS_FILE", tmp_path / "no.json")
    r2 = ver.verify_result(evaluate_parcel(_parcel(), cfg), cfg)
    assert r2.verification["status"] == "no_encontrada" and ficha["provinces"] == []


# ── Superficie oficial ───────────────────────────────────────────────


def _official(ficha, *areas):
    """La ficha acepta una parcela de ``areas[0]`` m², o un grupo que mide ``areas``."""
    refs = [FakeCatastro.REF, "14021A00500101", "14021A00500102"][: len(areas)]
    rows = [_row(ref, 0.9, m2) for ref, m2 in zip(refs, areas, strict=True)]
    ficha["res"] = {"status": "aceptada", "ranking": rows, "p_none": 0.0}
    if len(areas) > 1:
        ficha["res"]["group"] = refs


def _verified(cfg, **parcel):
    return ver.verify_result(evaluate_parcel(_parcel(**parcel), cfg), cfg)


def _surface_note(r):
    return next((n for n in r.notes if n.startswith("⚠ Superficie")), "")


def test_diez_hectareas_anunciadas_y_media_real_se_descarta(cfg, fake_geo, catastro, ficha):
    _official(ficha, 6_000.0)
    r2 = _verified(cfg, size_m2=100_000, price_eur=60_000)
    assert r2.verdict == "DESCARTAR" and r2.provisional
    assert r2.parcel.size_m2 == 6_000 and r2.potential_mw == 0.3
    assert r2.parcel.price_per_m2 == 10.0 and r2.criteria[0].value == 0.6
    v = r2.verification
    assert (v["listing_surface_m2"], v["catastro_surface_m2"]) == (100_000, 6_000)
    note = _surface_note(r2)
    assert "6.000 m²" in note and "100.000 m²" in note and "no es firme" in note


def test_sin_superficie_en_el_anuncio_puntua_con_la_oficial(cfg, fake_geo, catastro, ficha):
    _official(ficha, 120_000.0)
    r2 = _verified(cfg, size_m2=None)
    assert r2.verdict == "VIABLE" and not r2.provisional
    assert r2.parcel.size_m2 == 120_000 and r2.potential_mw == 6.0
    assert r2.verification["listing_surface_m2"] is None and not _surface_note(r2)


def test_varias_parcelas_puntuan_con_la_suma(cfg, fake_geo, catastro, ficha):
    _official(ficha, 70_000.0, 50_000.0)
    r2 = _verified(cfg, size_m2=None)
    assert r2.parcel.size_m2 == 120_000 and r2.potential_mw == 6.0 and not r2.provisional


@pytest.mark.parametrize(
    ("announced", "official", "verdict"),
    [
        (224_570, 12_645.0, "VIABLE"),  # una parcela de una finca grande
        (30_000, 120_000.0, "VIABLE"),  # se vende una parte
        (130_000, 90_000.0, "VIABLE"),
    ],
)
def test_si_las_superficies_no_cuadran_nada_es_firme(
    cfg, fake_geo, catastro, ficha, announced, official, verdict
):
    _official(ficha, official)
    r2 = _verified(cfg, size_m2=announced)
    assert r2.verdict == verdict and r2.provisional
    shown = [f"{m2:,.0f} m²".replace(",", ".") for m2 in (announced, official)]
    assert all(m2 in _surface_note(r2) for m2 in shown)


def test_dentro_de_la_tolerancia_es_firme(cfg, fake_geo, catastro, ficha):
    _official(ficha, 120_000.0)
    r2 = _verified(cfg, size_m2=150_000)  # la oficial es un 20 % menor
    assert r2.verdict == "VIABLE" and not r2.provisional and not _surface_note(r2)


def test_si_descarta_otro_criterio_y_no_cuadran_tampoco_es_firme(cfg, fake_geo, catastro, ficha):
    fake_geo.protected.update(inside=True, name="Sierra", code="ES0000", type="ZEC")
    _official(ficha, 12_645.0)
    r2 = _verified(cfg, size_m2=224_570)
    assert r2.verdict == "DESCARTAR" and r2.provisional and _surface_note(r2)


@pytest.mark.parametrize(
    ("description", "firm"),
    [
        ("Finca de 12 hectáreas en el paraje Talegón.", True),
        ("Finca de 30 hectáreas en el paraje Talegón.", False),
    ],
)
def test_la_cifra_del_texto_tambien_cuenta(cfg, fake_geo, catastro, ficha, description, firm):
    _official(ficha, 120_000.0)
    r2 = _verified(cfg, size_m2=None, description=description)
    assert r2.verdict == "VIABLE" and r2.provisional is not firm
    assert r2.parcel.size_m2 == 120_000
    assert ("el texto del anuncio" in _surface_note(r2)) is not firm


@pytest.mark.parametrize(
    ("description", "firm"),
    [
        ("Cortijo con almacén de 1.500 m2.", True),  # el portal cuadra: lo menor no estorba
        ("La finca completa suma 224.570 m2.", False),
    ],
)
def test_si_el_texto_da_mas_que_el_portal_no_es_firme(
    cfg, fake_geo, catastro, ficha, description, firm
):
    _official(ficha, 120_000.0)
    r2 = _verified(cfg, size_m2=120_000, description=description)
    assert r2.provisional is not firm


@pytest.mark.parametrize(
    "description",
    [
        "Olivar en el paraje Talegón.",
        "Se venden parc. 12 y 13 del polígono 5.",
        "Se vende la parcela 12 y otras.",
        "",
    ],
)
def test_sin_cifra_no_se_descarta_solo_por_tamano(cfg, fake_geo, catastro, ficha, description):
    _official(ficha, 6_000.0)
    listing = _parcel(size_m2=None, description=description or "Olivar.")
    r2 = ver.verify_result(evaluate_parcel(listing, cfg), cfg)
    assert r2.verdict == "REVISAR" and r2.provisional and r2.parcel.size_m2 == 6_000
    assert not any(c.hard_fail for c in r2.criteria)
    assert not any(n.startswith("Descarte automático") for n in r2.notes)
    assert "más parcelas" in _surface_note(r2)


def test_sin_cifra_tampoco_descarta_una_nota_baja_por_tamano(cfg, fake_geo, catastro, ficha):
    fake_geo.slope["slope_pct"] = 29.0
    fake_geo.grid.update(substation_km=9.0)
    fake_geo.protected.update(nearby=True, name="Sierra")
    fake_geo.flood.update(years=100, depth_m=1.0)
    _official(ficha, 15_000.0)
    assert _verified(cfg, size_m2=15_000).verdict == "DESCARTAR"  # con cifra, sí
    r2 = _verified(cfg, size_m2=None)
    assert r2.overall_score < cfg["verdict"]["review_min_score"]
    assert r2.verdict == "REVISAR" and r2.provisional and _surface_note(r2)


def test_sin_cifra_lo_que_descarta_otro_criterio_sigue_descartado(cfg, fake_geo, catastro, ficha):
    fake_geo.protected.update(inside=True, name="Sierra", code="ES0000", type="ZEC")
    _official(ficha, 6_000.0)
    r2 = _verified(cfg, size_m2=None)
    assert r2.verdict == "DESCARTAR" and not r2.provisional


def test_si_el_catastro_no_da_superficie_la_del_anuncio_no_es_firme(
    cfg, fake_geo, catastro, ficha, monkeypatch
):
    details = catastro.details
    monkeypatch.setattr(
        ver, "cadastral_ref_details", lambda rc, c: {**details(rc, c), "surface_m2": None}
    )
    _official(ficha, 0)
    r2 = _verified(cfg, size_m2=100_000)
    assert r2.parcel.size_m2 == 100_000 and r2.provisional
    assert "no da la superficie" in _surface_note(r2)


def test_lo_construido_en_suelo_urbano_no_es_la_superficie_del_terreno(
    cfg, fake_geo, catastro, monkeypatch
):
    _cascade_hit(monkeypatch)
    details = catastro.details
    monkeypatch.setattr(ver, "cadastral_ref_details", lambda rc, c: {**details(rc, c), "cls": "UR"})
    r2 = _verified(cfg, size_m2=14_000)
    assert r2.verdict == "DESCARTAR" and r2.parcel.size_m2 == 14_000


def test_otro_anuncio_de_la_finca_usa_la_misma_superficie_oficial(cfg, fake_geo, catastro, ficha):
    _official(ficha, 120_000.0)
    known = _verified(cfg, size_m2=None)
    other = evaluate_parcel(_parcel(id="p2", size_m2=120_000), cfg)
    r2 = ver.verify_result(other, cfg, known=known)
    assert r2.parcel.size_m2 == 120_000 and not r2.provisional


@pytest.mark.parametrize("portal", [None, 150_000])
def test_la_tolerancia_es_la_misma_venga_la_cifra_de_donde_venga(
    cfg, fake_geo, catastro, ficha, portal
):
    _official(ficha, 117_000.0)  # un 22 % menos que lo anunciado
    r2 = _verified(cfg, size_m2=portal, description="Finca de 15 hectáreas en Talegón.")
    assert not r2.provisional and not _surface_note(r2)


def test_en_suelo_urbano_la_cifra_que_se_cita_es_la_construida(
    cfg, fake_geo, catastro, monkeypatch
):
    _cascade_hit(monkeypatch)
    details = catastro.details
    built = {"cls": "UR", "surface_m2": 200.0}
    monkeypatch.setattr(ver, "cadastral_ref_details", lambda rc, c: {**details(rc, c), **built})
    r = evaluate_parcel(_parcel(size_m2=100_000), cfg)
    r2 = ver.verify_result(r, cfg, chosen_ref=FakeCatastro.REF)
    assert r2.verdict == "DESCARTAR" and r2.provisional and r2.parcel.size_m2 == 100_000
    assert "200 m² construidos" in _surface_note(r2)


@pytest.mark.parametrize(
    "description",
    [
        "Se venden parcelas de 0,6 hectáreas y 20 hectáreas.",
        "Parcela de 0,6 ha; la finca completa, 20 ha.",
        "La parcela mide 0,6 ha. En total son 20 ha.",
    ],
)
def test_con_varias_cifras_en_el_texto_cuenta_la_mayor(cfg, fake_geo, catastro, ficha, description):
    _official(ficha, 6_000.0)
    r2 = _verified(cfg, size_m2=None, description=description)
    assert r2.verdict == "DESCARTAR" and r2.provisional
    assert "200.000 m²" in _surface_note(r2)


def test_la_cifra_registral_en_hectareas_areas_y_centiareas_se_lee_entera(
    cfg, fake_geo, catastro, ficha
):
    _official(ficha, 13_671.0)
    text = "Olivar de una hectárea, treinta y seis áreas y setenta y una centiáreas."
    r2 = _verified(cfg, size_m2=None, description=text)
    assert r2.verification["listing_text_m2"] == 13_671 and not r2.provisional


@pytest.mark.parametrize(
    ("description", "larger"),
    [
        ("Olivar en Talegón. Se venden tres fincas de 0,6 ha, 5 ha, 12 ha.", 120_000),
        ("Se venden dos parcelas: 0,6 ha, 20 ha.", 200_000),
        ("Parcela de 0,6 ha más otra de 20 ha.", 200_000),
        ("Parcela de 0,6 ha (la finca completa tiene 20 ha).", 200_000),
        ("Parcela: 0,6 ha\nFinca completa 20 ha", 200_000),
        ("0,6 hectáreas dentro de una finca de 20 hectáreas.", 200_000),
        ("Superficie: 0,6 ha - Total: 20 ha", 200_000),
        ("Finca de 200.000 metros con 0,6 ha de olivar.", 200_000),
        ("Finca de 200.000 m2 con 0,6 ha de olivar.", 200_000),
        ("Hay dos: 1 ha 36 a 71 ca, 3 ha 20 a 10 ca.", 32_010),
        ("3 parcelas de 6.000 m2 cada una.", 6_000),
        ("Dos parcelas de 0,6 ha cada una.", 6_000),
    ],
)
def test_una_cifra_del_texto_no_basta_para_descartar_en_firme(
    cfg, fake_geo, catastro, ficha, description, larger
):
    _official(ficha, 6_000.0)
    r2 = _verified(cfg, size_m2=None, description=description)
    assert r2.verdict == "DESCARTAR" and r2.provisional
    note = _surface_note(r2)
    assert "6.000 m²" in note and f"{larger:,} m²".replace(",", ".") in note
    assert r2.verification["listing_text_m2"] == larger


def test_con_la_cifra_del_portal_que_cuadra_el_descarte_es_firme(cfg, fake_geo, catastro, ficha):
    _official(ficha, 6_000.0)
    r2 = _verified(cfg, size_m2=6_000, description="Parcela de 0,6 ha.")
    assert r2.verdict == "DESCARTAR" and not r2.provisional and not _surface_note(r2)


@pytest.mark.parametrize(
    ("kw", "firm"),
    [
        ({"description": "Finca de 200.000 metros en Talegón."}, False),
        ({"description": "Finca de 30 fanegas en Talegón."}, False),
        ({"title": "Finca de 20 ha", "description": "Olivar en Talegón."}, False),
        ({"title": "Finca de 20 ha", "description": ""}, False),
        ({"description": "Olivar a 2.000 metros del pueblo."}, True),  # una distancia
    ],
)
def test_la_cifra_que_no_va_en_hectareas_o_va_en_el_titulo_tambien_cuenta(
    cfg, fake_geo, catastro, ficha, kw, firm
):
    _official(ficha, 120_000.0)
    listing = _parcel(size_m2=None)
    for key, value in kw.items():
        setattr(listing, key, value)
    chosen = "" if listing.description else FakeCatastro.REF  # sin texto no hay ficha
    r2 = ver.verify_result(evaluate_parcel(listing, cfg), cfg, chosen_ref=chosen)
    assert r2.verdict == "VIABLE" and r2.provisional is not firm
    assert bool(_surface_note(r2)) is not firm


@pytest.mark.parametrize(
    "description",
    [
        "Finca de 200 000 m2 en Talegón.",
        "Finca de 200.000 m. en Talegón.",
        "Finca de 20 Hs en Talegón.",
        "Finca de 20 hect. en Talegón.",
        "Finca de 2 millones de m2 en Talegón.",
        "Finca de dos millones y medio de metros en Talegón.",
        "Finca de doscientos mil metros en Talegón.",
        "Finca de 60.000.000 m2 en Talegón.",
        "Finca de 12 ha de olivar y 200 000 m2 de monte en Talegón.",
        "Finca de 30 aranzadas en Talegón.",
        "Finca de 40 marjales en Talegón.",
        "Finca de 30 tareas en Talegón.",
    ],
)
def test_otras_formas_de_escribir_la_superficie_tambien_cuentan(
    cfg, fake_geo, catastro, ficha, description
):
    _official(ficha, 120_000.0)
    r2 = _verified(cfg, size_m2=None, description=description)
    assert r2.verdict == "VIABLE" and r2.provisional and _surface_note(r2)


@pytest.mark.parametrize(
    "description",
    [
        "Finca de 120 000 m2 en Talegón.",
        "Olivar en Talegón, a 2.000 m. del pueblo y a 300 m de la carretera.",
        "Olivar en Talegón, parcela 12 200 del plano.",
    ],
)
def test_lo_que_cuadra_o_no_es_una_superficie_no_quita_la_firmeza(
    cfg, fake_geo, catastro, ficha, description
):
    _official(ficha, 120_000.0)
    r2 = _verified(cfg, size_m2=None, description=description)
    assert r2.verdict == "VIABLE" and not r2.provisional and not _surface_note(r2)


@pytest.mark.parametrize(
    ("description", "firm"),
    [
        ("Finca de 30 fanegas en Talegón.", False),
        ("Finca de 30 aranzadas en Talegón.", False),
        ("Parcela de 1 fanega (6.000 m2) en Talegón.", True),
    ],
)
def test_una_medida_local_sin_metros_no_deja_descartar_en_firme_por_tamano(
    cfg, fake_geo, catastro, ficha, description, firm
):
    _official(ficha, 6_000.0)
    r2 = _verified(cfg, size_m2=6_000, description=description)
    assert r2.verdict == "DESCARTAR" and r2.provisional is not firm
    assert ("medida local" in _surface_note(r2)) is not firm
