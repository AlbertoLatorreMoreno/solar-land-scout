"""A quién se le busca la parcela, cuándo se deja de lanzar el agente y qué se dice."""

import pytest

from solar_agent import verification as ver
from solar_agent.agents import AgentError
from solar_agent.agents.verifier import _classify
from solar_agent.geo.municipios import municipio_oficial
from solar_agent.models import Parcel, ViabilityResult

CITED = "Finca en el polígono 5, parcela 12."


def result(pid, score, verdict="REVISAR", **kw):
    p = Parcel(id=pid, title="", lat=37.0, lon=-4.5, municipality="Baena", **kw)
    return ViabilityResult(p, overall_score=score, verdict=verdict)


@pytest.fixture
def calls(monkeypatch):
    seen = []

    def verify(r, cfg, *, use_agent=False, runner=None, **kw):
        seen.append((r.parcel.id, use_agent))
        r.verification = {"status": "no_encontrada"}
        return r

    monkeypatch.setattr(ver, "verify_result", verify)
    monkeypatch.setattr(ver, "catastro_limited", lambda: False)
    monkeypatch.setattr(ver, "catastro_requests", lambda: 0)
    return seen


CFG = {"verifier": {"n1": 1, "n2": 0}, "geolocate": {}}


def test_the_rest_go_without_the_agent_and_cited_ones_first(calls):
    ads = [
        result("sin cita", 50),
        result("mejor", 90),
        result("con cita", 40, description=CITED),
        result("descartado", 10, "DESCARTAR", description=CITED),
        result("exacto", 80, coord_precision="exacta"),
    ]
    out = ver.verify_candidates(ads, CFG, use_agent=True)
    assert calls == [("mejor", True), ("con cita", False), ("sin cita", False)]
    assert [r.parcel.id for r in out] == [r.parcel.id for r in ads]


def test_the_rest_stop_at_the_request_budget(calls, monkeypatch, caplog):
    monkeypatch.setattr(ver, "catastro_requests", lambda: 300 * len(calls))
    ver.verify_candidates([result(str(i), 50 - i) for i in range(6)], CFG)
    assert [c[0] for c in calls] == ["0", "1", "2"]
    assert "3 anuncios sin buscar" in caplog.text


@pytest.mark.parametrize("kind, launched", [("usage_limit", 1), ("auth", 1), ("timeout", 3)])
def test_the_agent_stops_when_it_cannot_work(monkeypatch, kind, launched):
    seen = []

    def verify(r, cfg, *, use_agent=False, runner=None, **kw):
        seen.append(use_agent)
        r.verification = {"status": "no_encontrada"}
        if use_agent:
            r.verification = {"status": "error", "error_kind": kind}
        return r

    monkeypatch.setattr(ver, "verify_result", verify)
    cfg = {"verifier": {"n1": 3, "n2": 0}, "geolocate": {}}
    out = ver.verify_candidates([result(str(i), 50 - i) for i in range(3)], cfg, use_agent=True)
    assert seen.count(True) == launched
    assert sum("Sin pasar por el agente" in n for r in out for n in r.notes) == 3 - launched


@pytest.mark.parametrize(
    "text, kind",
    [
        ("You've hit your session limit · resets 3pm", "usage_limit"),
        ("You’ve hit your limit · resets Jan 2", "usage_limit"),
        ("You've hit your weekly limit", "usage_limit"),
        ("Weekly limit reached", "usage_limit"),
        ("API Error: Overloaded", "cli"),
        ("maximum context limit", "cli"),
    ],
)
def test_plan_limits_are_recognised(text, kind):
    assert _classify(text) == kind


def test_the_card_rules_over_the_cascade(monkeypatch):
    p = result("a", 50, description=CITED).parcel
    monkeypatch.setattr(ver, "_cascade", lambda *a: {"ref_catastral": "14007A00500012"})
    row = {"ref": "14007A00500012", "direct": "explicita"}
    for prob, accepted in ((0.1, False), (0.8, True)):
        card = {"status": "ambigua", "ranking": [{**row, "p": prob}]}
        monkeypatch.setattr(ver, "_by_evidence", lambda *a, card=card: card)
        assert bool(ver._by_rules(p, {})[1]) is accepted


def test_silence_from_the_catastro_is_not_a_missing_parcel(monkeypatch):
    count = iter(range(9))
    monkeypatch.setattr(ver, "service_failures", lambda: next(count))
    monkeypatch.setattr(ver, "_by_rules", lambda *a: (None, None))
    r = ver.verify_result(result("a", 50, description=CITED), {"geolocate": {}})
    assert (r.verification["status"], r.verification["error_kind"]) == ("error", "catastro")
    assert "no contesta" in r.notes[-1]


def test_an_ambiguous_town_is_named(monkeypatch):
    monkeypatch.setattr(ver, "_by_rules", lambda *a: (None, None))
    monkeypatch.setattr(ver, "settlement_municipalities", lambda *a: set())
    monkeypatch.setattr(ver, "resolve_municipality", lambda *a: (None, "UNO / OTRO"))
    r = result("a", 50)
    r.parcel.municipality = "Villanueva"
    r = ver.verify_result(r, {"geolocate": {}})
    assert "UNO o OTRO" in r.notes[-1]


def test_a_title_in_the_town_column():
    assert municipio_oficial("Terreno en Colmenar") == "COLMENAR"
    assert municipio_oficial("Finca rústica en venta en Coín") == "COIN"


def test_agent_errors_carry_their_kind():
    assert AgentError("auth", "x").kind in ver.AGENT_STOPS
