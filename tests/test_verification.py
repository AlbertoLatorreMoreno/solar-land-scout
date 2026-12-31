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
    assert not r2.provisional and r2.parcel.ref_catastral == FakeCatastro.REF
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


def test_con_varias_parcelas_citadas_y_duda_no_se_coge_la_primera(
    cfg, fake_geo, catastro, ficha, monkeypatch
):
    rows = [{**_row(FakeCatastro.REF, 0.4), "direct": "explicita"}, _row("14021A00500101", 0.3)]
    ficha["res"] = {"status": "ambigua", "ranking": rows, "p_none": 0.3}
    _cascade_hit(monkeypatch)
    r = evaluate_parcel(_parcel(), cfg)
    assert ver.verify_result(r, cfg).verification["method"] == "cascada"  # una sola: vale
    rows[1]["direct"] = "explicita"
    v = ver.verify_result(evaluate_parcel(_parcel(), cfg), cfg).verification
    assert v["status"] == "ambigua" and len(v["candidates"]) == 2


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
