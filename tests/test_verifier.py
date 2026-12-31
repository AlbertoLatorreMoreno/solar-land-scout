"""Agente verificador con un doble de Claude Code (sin red ni suscripción)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from test_extract import FakeCatastro

from solar_agent import verification as ver
from solar_agent.agents import AgentError, Listing
from solar_agent.agents import tools as tools_mod
from solar_agent.agents import verifier as vf
from solar_agent.agents.mcp_server import TOOLS, tool_ids
from solar_agent.bench.dataset import Case
from solar_agent.bench.report import summarize
from solar_agent.bench.runner import make_system, run_benchmark
from solar_agent.models import Parcel
from solar_agent.scoring import evaluate_parcel

LISTING = Listing(
    text="RÚSTICA: olivar en el paraje Talegón, término de Baena. Linda: norte, [PERSONA].",
    municipality="Baena",
    province="Córdoba",
    surface_m2=13_671,
)


def claude_json(answer=None, *, subtype="success", turns=5, **extra) -> str:
    payload = {
        "type": "result",
        "subtype": subtype,
        "is_error": False,
        "num_turns": turns,
        "duration_ms": 12_345,
        "total_cost_usd": 0.0123,
        "usage": {
            "input_tokens": 1_000,
            "cache_creation_input_tokens": 2_000,
            "cache_read_input_tokens": 3_000,
            "output_tokens": 400,
        },
        "modelUsage": {"claude-haiku-5-5": {}},
        "result": json.dumps(answer) if answer is not None else "",
        **extra,
    }
    if answer is not None:
        payload["structured_output"] = answer
    return json.dumps(payload)


class FakeClaude:
    """Imita ``claude -p``: guarda la llamada y escribe el registro de herramientas."""

    def __init__(self, stdout: str, tools=("catastro_parcela", "validar_ubicacion"), code=0):
        self.stdout, self.tools, self.code = stdout, tools, code
        self.calls = []

    def __call__(self, cmd, prompt, *, cwd, timeout):
        cfg = json.loads((Path(cwd) / "mcp.json").read_text(encoding="utf-8"))
        env = cfg["mcpServers"]["solar"]["env"]
        self.calls.append({"cmd": cmd, "prompt": prompt, "env": env})
        with open(env["SOLAR_TOOL_LOG"], "a", encoding="utf-8") as f:
            for t in self.tools:
                f.write(json.dumps({"tool": t, "ok": True, "latency_s": 0.1}) + "\n")
        return self.code, self.stdout, ""


GOOD = {
    "ref_catastral": FakeCatastro.REF,
    "lat": 37.6,
    "lon": -4.3,
    "confianza": "alta",
    "evidencias": ["paraje Talegón en Baena", "superficie 13.671 m² coincide"],
}


@pytest.fixture
def catastro(monkeypatch):
    fake = FakeCatastro()
    for mod in (tools_mod, ver):
        monkeypatch.setattr(mod, "cadastral_ref_details", fake.details)
        monkeypatch.setattr(mod, "cadastral_ref_to_coords", fake.coords)
    monkeypatch.setattr(tools_mod, "poligono_parcela_to_ref", fake.polpar)
    return fake


def test_comando_limitado_al_servidor_mcp_y_sus_herramientas(tmp_path):
    cmd = vf.build_command("C:/bin/claude.exe", "haiku", 12, tmp_path)
    arg = lambda flag: cmd[cmd.index(flag) + 1]  # noqa: E731
    assert cmd[1] == "-p" and arg("--output-format") == "json" and arg("--model") == "haiku"
    assert "--strict-mcp-config" in cmd and arg("--tools") == ""  # sin Bash, ficheros ni web
    assert arg("--allowedTools").split(",") == tool_ids(vf.auto_tools({}))
    assert "mcp__solar__repuntuar" not in arg("--allowedTools")  # repuntúa el pipeline
    assert arg("--permission-mode") == "dontAsk" and arg("--max-turns") == "12"
    assert json.loads(arg("--json-schema")) == vf.ANSWER_SCHEMA
    # Con un .cmd los argumentos pasarían por cmd.exe: sin esquema en la línea.
    assert "--json-schema" not in vf.build_command("claude.cmd", "haiku", 12, tmp_path)


def test_el_agente_devuelve_propuesta_consumo_y_herramientas(cfg):
    fake = FakeClaude(claude_json(GOOD))
    out = vf.locate_with_agent(LISTING, cfg, runner=fake)
    assert out["ref_catastral"] == FakeCatastro.REF and out["confidence"] == "alta"
    assert out["status"] == "ok" and len(out["evidence"]) == 2
    u = out["usage"]
    assert (u["turns"], u["input_tokens"], u["output_tokens"]) == (5, 6_000, 400)
    assert u["cost_usd"] == 0.0123 and u["agent_time_s"] == 12.345
    assert [c["tool"] for c in out["tool_calls"]] == ["catastro_parcela", "validar_ubicacion"]
    prompt = fake.calls[0]["prompt"]
    assert "Baena" in prompt and "13,671 m²" in prompt and "[PERSONA]" in prompt


def test_respuesta_en_texto_si_no_hay_salida_estructurada(cfg):
    stdout = json.dumps(
        {"subtype": "success", "num_turns": 2, "result": "Hecho:\n" + json.dumps(GOOD)}
    )
    assert vf.locate_with_agent(LISTING, cfg, runner=FakeClaude(stdout))["ref_catastral"]


@pytest.mark.parametrize(
    ("stdout", "status"),
    [
        (claude_json({**GOOD, "ref_catastral": None, "confianza": "baja"}), "ok"),
        (claude_json(None, subtype="error_max_turns", turns=12), "max_turns"),
        (json.dumps({"subtype": "success", "result": "no la encuentro"}), "sin_json"),
    ],
)
def test_abstencion_y_tope_de_turnos_no_dan_parcela(cfg, stdout, status):
    out = vf.locate_with_agent(LISTING, cfg, runner=FakeClaude(stdout))
    assert out["ref_catastral"] is None and out["status"] == status


@pytest.mark.parametrize(
    ("stdout", "kind"),
    [("Not logged in · Please run /login", "auth"), ("Claude usage limit reached", "usage_limit")],
)
def test_fallos_de_infraestructura(cfg, stdout, kind):
    with pytest.raises(AgentError) as e:
        vf.locate_with_agent(LISTING, cfg, runner=FakeClaude(stdout, code=1))
    assert e.value.kind == kind


def test_sistema_del_benchmark_usa_antes_la_cascada(cfg, catastro):
    fake = FakeClaude(claude_json(GOOD))
    with_polpar = Listing(text="Olivar, parcela 12 del polígono 5.", municipality="Baena",
                          province="Córdoba")  # fmt: skip
    facts, trace = make_system("agente:haiku", runner=fake).run(with_polpar, cfg)
    assert facts.ref_catastral == FakeCatastro.REF and fake.calls == []
    assert trace.usage.runs == 0 and trace.steps[-1]["to"] == "cascada"


def test_la_respuesta_del_agente_se_valida(cfg, catastro):
    sys_ = make_system("agente:sonnet", runner=FakeClaude(claude_json(GOOD)))
    facts, trace = sys_.run(LISTING, cfg)
    assert sys_.name == "agente:sonnet" and facts.ref_catastral == FakeCatastro.REF
    assert facts.provenance["ref_catastral"] == "agente" and trace.usage.turns == 5
    assert "--model" in sys_.runner.calls[0]["cmd"]
    # Una referencia que no existe no cuenta: equivale a no responder.
    bad = {**GOOD, "ref_catastral": "14021A09999999"}
    facts, trace = make_system("agente:haiku", runner=FakeClaude(claude_json(bad))).run(
        LISTING, cfg
    )
    assert facts.ref_catastral is None and trace.status == "rejected"
    assert facts.provenance["rechazada"] == "14021A09999999"


def test_pipeline_con_agente_verifica_y_recalifica(cfg, fake_geo, catastro, monkeypatch):
    monkeypatch.setattr(ver, "geolocate_listing", lambda *a, **k: {"ok": False})
    p = Parcel(
        id="a1", title="Olivar", lat=37.62, lon=-4.32, size_m2=14_000, municipality="Baena",
        source="idealista", coord_precision="aproximada",
        description="Olivar en Talegón. Propietario: JUAN GARCIA, N.I.F. 12.345.678-Z.",
        images=["https://ejemplo.invalid/foto1.jpg"],
    )  # fmt: skip
    fake = FakeClaude(claude_json(GOOD))
    r2 = ver.verify_result(evaluate_parcel(p, cfg), cfg, use_agent=True, runner=fake)
    assert r2.verification["status"] == "verificada" and r2.verification["method"] == "agente"
    assert r2.verification["evidence"] == GOOD["evidencias"]
    assert r2.verification["usage"]["turns"] == 5 and r2.verification["tool_calls"] == 2
    assert not r2.provisional and r2.parcel.coord_precision == "exacta"
    call = fake.calls[0]
    assert "12.345.678-Z" not in call["prompt"]  # anonimizado antes de enviarlo
    assert json.loads(call["env"]["SOLAR_FOTOS"]) == p.images
    json.dumps(r2.to_dict())  # serializable para el CSV/JSON y el mapa


def test_si_claude_code_no_esta_sigue_provisional(cfg, fake_geo, monkeypatch):
    monkeypatch.setattr(ver, "geolocate_listing", lambda *a, **k: {"ok": False})

    def missing(cmd, prompt, *, cwd, timeout):
        raise AgentError("not_installed", "No se encuentra `claude`")

    p = Parcel(id="a", title="t", lat=37.6, lon=-4.3, size_m2=50_000, coord_precision="aproximada",
               description="olivar")  # fmt: skip
    r = ver.verify_result(evaluate_parcel(p, cfg), cfg, use_agent=True, runner=missing)
    assert r.provisional and r.verification["error_kind"] == "not_installed"


def test_benchmark_con_agente_mide_turnos_tokens_y_coste(cfg, tmp_path, catastro):
    cases = [
        Case(id=f"c{i}", url="", input=LISTING.__dict__ | {"images": []},
             gold={"is_rustic": True, "ref_catastral": FakeCatastro.REF}, tags={"split": "dev"})
        for i in range(2)
    ]  # fmt: skip
    for c in cases:
        c.input = {k: c.input[k] for k in ("text", "municipality", "province")}
    run = run_benchmark(
        cases, ["agente:haiku"], cfg, tmp_path, runner=FakeClaude(claude_json(GOOD)), run_id="t"
    )
    [s] = summarize(run)["systems"]
    assert s["found"] == 1.0 and s["wrong"] == 0.0 and s["agent_share"] == 1.0
    assert s["turns_per_agent_run"] == 5 and s["input_tokens"] == 6_000
    assert s["cost_per_100"] == pytest.approx(1.23)
    meta = json.loads((run / "meta.json").read_text())
    assert meta["agent_runs"] == 2


def test_servidor_mcp_expone_las_herramientas():
    pytest.importorskip("mcp")
    from mcp import Client

    from solar_agent.agents.mcp_server import build_server

    box = tools_mod.Toolbox({"apis": {}, "verifier": {}})
    box.parcel = lambda rc: {"found": True, "ref_catastral": rc}

    async def go():
        async with Client(build_server(box)) as client:
            names = [t.name for t in (await client.list_tools()).tools]
            res = await client.call_tool("catastro_parcela", {"ref_catastral": "x"})
            return names, res.content[0].text

    names, text = asyncio.run(go())
    assert names == TOOLS and json.loads(text)["found"] is True


# ── Parcelas de superficie parecida (WFS INSPIRE del Catastro) ─────────

GML = """<?xml version="1.0" encoding="ISO-8859-1"?>
<FeatureCollection xmlns:gml="http://www.opengis.net/gml/3.2" xmlns:cp="http://inspire.ec.europa.eu/schemas/cp/4.0">
{feats}
</FeatureCollection>"""
FEAT = """<member><cp:CadastralParcel gml:id="ES.SDGC.CP.{ref}">
  <cp:areaValue uom="m2">{m2}</cp:areaValue>
  <cp:geometry><gml:posList srsDimension="2" count="4">1 2 3 4</gml:posList></cp:geometry>
  <cp:nationalCadastralReference>{ref}</cp:nationalCadastralReference>
  <cp:referencePoint><gml:Point gml:id="p"><gml:pos>{lat} {lon}</gml:pos></gml:Point></cp:referencePoint>
</cp:CadastralParcel></member>"""


def _gml(rows):
    return GML.format(
        feats="\n".join(FEAT.format(ref=r, m2=m, lat=a, lon=o) for r, m, a, o in rows)
    )


def test_lee_las_parcelas_del_wfs_inspire():
    from solar_agent.geo.geolocate import parse_wfs_parcels

    xml = _gml([("14021A00500012", 13671, 37.60, -4.30), ("000300100UF98G", 136, 37.61, -4.31)])
    assert parse_wfs_parcels(xml) == [
        {"ref": "14021A00500012", "area_m2": 13671.0, "lat": 37.6, "lon": -4.3},
        {"ref": "000300100UF98G", "area_m2": 136.0, "lat": 37.61, "lon": -4.31},
    ]


def test_parcelas_por_superficie_filtra_y_ordena(cfg, monkeypatch):
    from solar_agent.geo import geolocate

    xml = _gml([
        ("14021A00500001", 20_000, 37.6010, -4.3000),  # 33 % más: fuera
        ("14021A00500002", 14_500, 37.6005, -4.3000),  # +6 %
        ("14021A00500003", 13_700, 37.6040, -4.3000),  # +0,2 %, más lejos
        ("14021A00500004", 13_700, 37.6001, -4.3000),  # +0,2 %, más cerca
        ("000300100UF98G", 13_650, 37.6000, -4.3000),  # urbana: fuera
    ])  # fmt: skip
    seen = {}

    def fake_get(url, params, cfg_):
        seen.update(params)
        return type("R", (), {"content": xml.encode("iso-8859-1")})()

    monkeypatch.setattr(geolocate, "http_get", fake_get)
    out = tools_mod.Toolbox(cfg).parcels_by_area(37.6, -4.3, 13_671, radio_m=5_000)
    assert out["found"] and out["radio_m"] == 1000  # el radio se acota
    assert (out["parcelas_en_la_zona"], out["rusticas"], out["con_superficie_parecida"]) == (
        5,
        4,
        3,
    )
    refs = [c["ref_catastral"] for c in out["candidatas"]]
    assert refs == ["14021A00500004", "14021A00500003", "14021A00500002"]
    assert out["candidatas"][0]["distancia_m"] < out["candidatas"][1]["distancia_m"]
    assert seen["typeNames"] == "CP:CadastralParcel" and seen["bbox"].endswith("EPSG::4326")
    # La segunda consulta a la misma zona sale de la caché.
    monkeypatch.setattr(geolocate, "http_get", lambda *a: (_ for _ in ()).throw(OSError()))
    assert tools_mod.Toolbox(cfg).parcels_by_area(37.6, -4.3, 13_671, 1000)["found"]


def test_parcelas_por_superficie_sin_superficie_o_sin_servicio(cfg, monkeypatch):
    from solar_agent.geo import geolocate

    box = tools_mod.Toolbox(cfg)
    assert box.parcels_by_area(37.6, -4.3, 0)["reason"] == "falta la superficie del anuncio"
    monkeypatch.setattr(geolocate, "http_get", lambda *a: (_ for _ in ()).throw(OSError("caído")))
    assert "no responde" in box.parcels_by_area(37.7, -4.3, 10_000)["error"]


def test_el_agente_espera_a_que_conecte_el_servidor_mcp(monkeypatch, tmp_path):
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(kw["env"])
        return type("P", (), {"returncode": 0, "stdout": "{}", "stderr": ""})()

    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "clave")  # con ella se facturaría por la API
    monkeypatch.setattr(vf.subprocess, "run", fake_run)
    vf.subprocess_runner(["claude"], "hola", cwd=tmp_path, timeout=5)
    assert seen["MCP_CONNECTION_NONBLOCKING"] == "false" and "CLAUDECODE" not in seen
    assert not set(vf.PAID_ENV) & set(seen)


def test_busqueda_por_superficie_apagada_por_defecto_en_modo_automatico(cfg):
    assert cfg["verifier"]["area_search"] is False
    off = vf.auto_tools(cfg)
    assert vf.AREA_TOOL not in off and "catastro_parcela" in off
    assert vf.AREA_TOOL not in vf.system_prompt(off) and "{area_tool}" not in vf.system_prompt(off)
    cfg["verifier"]["area_search"] = True
    on = vf.auto_tools(cfg)
    assert vf.AREA_TOOL in on and "la superficie sola no basta" in vf.system_prompt(on)
    fake = FakeClaude(claude_json(GOOD))
    vf.locate_with_agent(LISTING, cfg, runner=fake)
    allowed = fake.calls[0]["cmd"][fake.calls[0]["cmd"].index("--allowedTools") + 1]
    assert f"mcp__solar__{vf.AREA_TOOL}" in allowed


def test_local_photos_reach_the_server_with_their_full_path(cfg, tmp_path, monkeypatch):
    from solar_agent.agents import verifier

    monkeypatch.chdir(tmp_path)
    url = "https://x.es/1.jpg"
    env = verifier.mcp_config(tmp_path / "t", [url, "fotos/a.jpg"], cfg, ["plano.png"])
    env = next(iter(env["mcpServers"].values()))["env"]
    assert json.loads(env["SOLAR_FOTOS"]) == [url, str(tmp_path / "fotos" / "a.jpg")]
    assert json.loads(env["SOLAR_PLANOS"]) == [str(tmp_path / "plano.png")]
