"""La misma finca en varios anuncios: cuándo se cruzan y qué se hace con ello."""

from __future__ import annotations

import pytest
from test_extract import FakeCatastro

from solar_agent import verification as ver
from solar_agent.duplicates import find_twins, same_land
from solar_agent.models import Parcel, ViabilityResult
from solar_agent.scoring import evaluate_parcel, select_candidates


def _ad(pid="a", **kw) -> Parcel:
    base = dict(
        id=pid, title="Finca", lat=37.62, lon=-4.32, size_m2=14_337, municipality="Baena",
        coord_precision="aproximada", description="Finca de olivar.",
    )  # fmt: skip
    return Parcel(**{**base, **kw})


@pytest.mark.parametrize(
    ("other", "same"),
    [
        ({}, True),
        ({"municipality": "BAENA"}, True),
        ({"municipality": "Cabra"}, False),
        ({"size_m2": 14_338}, False),  # exacta es exacta: parecida no basta
        # La registral de uno es la catastral que el otro solo escribe en el texto.
        ({"size_m2": 15_120, "description": "Superficie catastral de 14.337 m²."}, True),
        ({"size_m2": 15_120, "description": "Referencia 14.337 de la agencia."}, False),
        # Caso real (Alameda): uno vende tres fincas y el otro, solo una de ellas.
        ({"size_m2": 56_428, "description": "Fincas de 12.116 m² y 14.337 m²."}, False),
        ({"size_m2": 15_120, "description": "Linda con otra de 14.337 m²."}, False),
        ({"size_m2": None}, False),
    ],
)
def test_misma_finca(other, same):
    assert same_land(_ad(), _ad("b", **other)) is same
    assert same_land(_ad("b", **other), _ad()) is same


def test_una_cifra_redonda_no_identifica():
    """Caso real: dos fincas distintas de 30.000 m² y 160.000 €."""
    assert not same_land(_ad(size_m2=30_000, price_eur=160_000),
                         _ad("b", size_m2=30_000, price_eur=160_000))  # fmt: skip


def test_si_citan_parcelas_distintas_no_son_la_misma():
    a = _ad(description="Polígono 5, parcela 12.")
    assert not same_land(a, _ad("b", description="Polígono 5, parcela 13."))
    assert not same_land(a, _ad("b", ref_catastral="14021A00500013"))
    assert same_land(a, _ad("b", description="Ref. 14021A005000120000XX"))


def _result(p: Parcel, score: float) -> ViabilityResult:
    return ViabilityResult(parcel=p, overall_score=score, verdict="REVISAR", provisional=True)


def test_los_repetidos_ocupan_un_solo_puesto(cfg):
    ads = [_ad("a"), _ad("b"), _ad("c", size_m2=20_123), _ad("d", size_m2=9_871)]
    results = [_result(p, s) for p, s in zip(ads, (90, 89, 70, 60), strict=True)]
    cfg["verifier"].update(n1=2, n2=2)
    chosen = select_candidates(results, cfg, find_twins(ads))
    assert [r.parcel.id for r in chosen] == ["a", "c"]
    assert results[0].candidate == ["N1", "N2"] and results[1].candidate == []


@pytest.fixture
def catastro(monkeypatch):
    fake = FakeCatastro()
    monkeypatch.setattr(ver, "cadastral_ref_details", fake.details)
    monkeypatch.setattr(ver, "cadastral_ref_to_coords", fake.coords)
    monkeypatch.setattr(ver, "_cascade", lambda p, cfg: None)
    return fake


def _cites(asked: list):
    """Ficha de pruebas de mentira: solo acepta si alguien cita la parcela."""

    def by_evidence(p, cfg, hints=None):
        asked.append(p.description)
        row = {"ref": FakeCatastro.REF, "p": 0.99, "area_m2": 14_337, "dist_m": None,
               "names": [], "levels": {}, "ratios": {}, "direct": "explicita"}  # fmt: skip
        ok = "parcela 12" in p.description
        return {"status": "aceptada" if ok else "ambigua", "ranking": [row], "p_none": 0.0}

    return by_evidence


def test_el_repetido_pone_la_cita_y_los_dos_quedan_situados(cfg, fake_geo, catastro, monkeypatch):
    asked: list = []
    monkeypatch.setattr(ver, "_by_evidence", _cites(asked))
    cfg["verifier"].update(n1=1, n2=1)
    a, b = _ad("a"), _ad("b", description="Polígono 5, parcela 12.", price_eur=50_000)
    results = [evaluate_parcel(p, cfg) for p in (a, b)]
    results[0].overall_score = results[1].overall_score + 1
    out = ver.verify_candidates(results, cfg)
    assert [r.verification["status"] for r in out] == ["verificada", "verificada"]
    chosen, other = sorted(out, key=lambda r: not r.candidate)
    assert other.verification["method"] == "repetido"
    assert other.parcel.ref_catastral == chosen.parcel.ref_catastral == FakeCatastro.REF
    assert any(n.startswith("🔁") and "50.000 €" in n for n in out[0].notes)
    if chosen.parcel.id == "a":  # primero con lo suyo; si no basta, con lo del otro, sin mezclar
        assert asked == [a.description, b.description]
        assert "otro anuncio" in chosen.verification["evidence"][0]


def test_si_con_lo_suyo_basta_no_se_mezcla(cfg, fake_geo, catastro, monkeypatch):
    asked: list = []
    monkeypatch.setattr(ver, "_by_evidence", _cites(asked))
    p = _ad(description="Polígono 5, parcela 12.")
    r = ver.verify_result(evaluate_parcel(p, cfg), cfg, twins=[_ad("b")])
    assert r.verification["status"] == "verificada" and asked == [p.description]


def test_si_los_repetidos_se_contradicen_no_se_acepta(cfg, fake_geo, catastro, monkeypatch):
    refs = {"b": FakeCatastro.REF, "c": "14021A00900001"}

    def by_rules(p, cfg):
        ref = refs.get(p.id)
        return None, ref and {
            "method": "cascada",
            "source": "x",
            "ref_catastral": ref,
            "evidence": [],
        }

    monkeypatch.setattr(ver, "_by_rules", by_rules)
    p = evaluate_parcel(_ad(), cfg)
    r = ver.verify_result(p, cfg, twins=[_ad("b"), _ad("c")])
    assert r.verification["status"] == "no_encontrada"
    refs["c"] = refs["b"]
    r = ver.verify_result(p, cfg, twins=[_ad("b"), _ad("c")])
    assert r.verification["status"] == "verificada"
