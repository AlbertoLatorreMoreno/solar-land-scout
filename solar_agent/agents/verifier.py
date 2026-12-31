"""Agente de búsqueda: Claude Code con la suscripción del usuario.

Es el que se usa cuando no hay nombres oficiales del municipio (descarga CAT).
Con ellos se usa el de pistas (:mod:`solar_agent.agents.clues`), que comparte
:func:`run_claude`.

Por cada candidato, el pipeline lanza ``claude -p`` (sin API de pago: usa la
sesión con la que el usuario abrió Claude Code) con:

* ``--mcp-config`` + ``--strict-mcp-config``: solo el servidor MCP local de
  este proyecto (:mod:`solar_agent.agents.mcp_server`);
* ``--tools ""`` y ``--allowedTools`` con esas herramientas: sin Bash, sin
  ficheros, sin web; ``--permission-mode dontAsk`` deniega lo demás;
* ``--system-prompt-file``: un prompt corto en lugar del de Claude Code;
* ``--model``, ``--max-turns`` y ``--output-format json`` (+ ``--json-schema``),
  de donde salen tokens, turnos, duración y coste nocional.

El texto del anuncio llega anonimizado (:func:`solar_agent.pii.redact`). La
respuesta del agente **no se cree**: el pipeline la valida contra el Catastro
(:func:`solar_agent.verification.validate_location`).
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import AgentError, Listing, ParcelFacts, Trace, Usage
from .mcp_server import SERVER_NAME, TOOLS, tool_ids

log = logging.getLogger(__name__)

# El agente del modo automático no repuntúa: lo hace después el pipeline con el
# motor determinista. Así se ahorran turnos y llamadas lentas.
AUTO_TOOLS = [t for t in TOOLS if t not in ("repuntuar", "nombres_oficiales")]
# Búsqueda por superficie (WFS INSPIRE): DESACTIVADA en modo automático. En el
# piloto de dev llevó al agente de 0 a 7 parcelas equivocadas de 10: en cada
# zona hay decenas de parcelas con superficie parecida y la validación
# (municipio, ±25 %) las acepta todas. Se activa con verifier.area_search.
AREA_TOOL = "catastro_parcelas_por_superficie"


def auto_tools(cfg: dict) -> list[str]:
    """Herramientas del modo automático según la configuración."""
    if cfg.get("verifier", {}).get("area_search", False):
        return list(AUTO_TOOLS)
    return [t for t in AUTO_TOOLS if t != AREA_TOOL]


SYSTEM_PROMPT = """\
Eres un verificador de ubicación de terrenos rústicos en Andalucía (España). Recibes el \
texto anonimizado de un anuncio o de una subasta, el municipio, la provincia y, a veces, \
la superficie, un punto aproximado y fotos. Tu tarea: encontrar la parcela catastral \
REAL que se vende y devolver su referencia catastral de 14 caracteres.

Herramientas (solo estas fuentes: Catastro, topónimos de OpenStreetMap y fotos del \
anuncio):
- catastro_poligono_parcela: si el texto da polígono y parcela, es la vía directa.
- catastro_parcela: comprueba una referencia (clase, municipio, superficie, paraje, \
cultivos, coordenadas).
- buscar_toponimo: localiza parajes, cortijos, arroyos o caminos citados en el texto.
{area_tool}- catastro_parcelas_cercanas: parcelas a unas decenas de metros de un punto preciso.
- fotos_anuncio: mira las fotos si las hay (planos, carteles, referencias escritas).
- validar_ubicacion: la comprobación que se aplicará a tu respuesta.

Reglas:
1. Una parcela equivocada es PEOR que no responder: se analizaría el terreno de otra \
persona. Si no tienes pruebas concretas, responde ref_catastral = null. Si una \
herramienta dice que el Catastro no contesta, no sabes si la parcela existe: no digas \
que no existe ni saques conclusiones sobre el anuncio.
2. No inventes referencias. Solo vale una que hayas consultado con catastro_parcela y \
que encaje con el municipio, la superficie (±25 %) y las pistas del texto (paraje, \
cultivo, linderos).
3. Antes de responder con una referencia, pásala por validar_ubicacion.
4. Sé eficiente: pocas llamadas, sin repetir consultas.

Respuesta final: SOLO un objeto JSON con ref_catastral (string o null), lat, lon \
(números o null), confianza ("alta", "media" o "baja") y evidencias (lista de frases \
cortas con lo que comprobaste)."""

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "ref_catastral": {"type": ["string", "null"]},
        "lat": {"type": ["number", "null"]},
        "lon": {"type": ["number", "null"]},
        "confianza": {"type": "string", "enum": ["alta", "media", "baja"]},
        "evidencias": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["ref_catastral", "confianza", "evidencias"],
}


_AREA_TOOL_LINE = (
    "- catastro_parcelas_por_superficie: con la superficie del anuncio y el punto de un "
    "paraje, lista las parcelas rústicas de la zona (radio de hasta 1 km) con superficie "
    "parecida. OJO: en una zona suele haber decenas con superficie parecida; la superficie "
    "sola no basta para elegir una.\n"
)


def system_prompt(tools: list[str]) -> str:
    """El prompt del agente, con solo las herramientas que tiene permitidas."""
    return SYSTEM_PROMPT.replace("{area_tool}", _AREA_TOOL_LINE if AREA_TOOL in tools else "")


def photos_line(listing: Listing, how: str) -> str:
    """Cuántos planos o fotos puede ver el agente (si hay planos, solo ve los planos)."""
    if listing.plans:
        return f"Planos del anuncio: {len(listing.plans)} ({how})"
    if listing.images:
        return f"Fotos del anuncio: {len(listing.images)} ({how})"
    return "Fotos del anuncio: ninguna"


def build_prompt(listing: Listing) -> str:
    """El mensaje del usuario para ``claude -p`` (se envía por la entrada estándar)."""
    lines = [
        f"Municipio: {listing.municipality or 'desconocido'}",
        f"Provincia: {listing.province or 'desconocida'}",
    ]
    if listing.surface_m2:
        lines.append(f"Superficie según el anuncio: {listing.surface_m2:,.0f} m²")
    if listing.lat is not None and listing.lon is not None:
        lines.append(
            f"Punto aproximado del anuncio (NO es la parcela): {listing.lat:.5f}, {listing.lon:.5f}"
        )
    lines.append(photos_line(listing, "fotos_anuncio sin argumentos"))
    lines += ["", "Texto del anuncio (anonimizado):", listing.text.strip() or "(sin texto)"]
    lines += ["", "Localiza la parcela y responde con el JSON."]
    return "\n".join(lines)


def find_claude(cfg: dict) -> str:
    """Ruta del ejecutable de Claude Code.

    En Windows, npm instala ``claude.cmd``; si existe, se usa el ``claude.exe``
    que envuelve, para no pasar argumentos por ``cmd.exe``.
    """
    configured = cfg.get("verifier", {}).get("claude_bin") or os.environ.get("SOLAR_CLAUDE_BIN")
    if configured:
        return configured
    found = shutil.which("claude")
    if not found:
        raise AgentError(
            "not_installed",
            "No se encuentra `claude` en el PATH. Instala Claude Code e inicia sesión "
            "(claude auth login) o indica verifier.claude_bin en config.yaml.",
        )
    if found.lower().endswith((".cmd", ".bat")):
        exe = Path(found).parent / "node_modules" / "@anthropic-ai" / "claude-code" / "bin"
        if (exe / "claude.exe").exists():
            return str(exe / "claude.exe")
    return found


def _absolute(folder: str | None) -> str:
    return str(Path(folder).resolve()) if folder else ""


def _from_here(src: str) -> str:
    """Una foto local, con su ruta entera: el servidor arranca en una carpeta temporal."""
    return src if re.match(r"https?:|data:", src, re.I) else os.path.abspath(src)


def mcp_config(tool_log: Path, images: list[str], cfg: dict, plans: list[str] = ()) -> dict:
    env = {
        "SOLAR_TOOL_LOG": str(tool_log),
        "SOLAR_FOTOS": json.dumps([_from_here(x) for x in images]),
        "SOLAR_PLANOS": json.dumps([_from_here(x) for x in plans]),
        "SOLAR_CACHE_DIR": str(Path(cfg["apis"].get("cache_dir", ".cache")).resolve()),
        # Claude Code arranca el servidor en una carpeta temporal: ruta absoluta.
        "SOLAR_CAT_DIR": _absolute(cfg["apis"].get("catastro_cat_dir")),
        "PYTHONIOENCODING": "utf-8",
    }
    if os.environ.get("SOLAR_AGENT_CONFIG"):
        env["SOLAR_AGENT_CONFIG"] = os.environ["SOLAR_AGENT_CONFIG"]
    return {
        "mcpServers": {
            SERVER_NAME: {
                "command": sys.executable,
                "args": ["-m", "solar_agent.agents.mcp_server"],
                "env": env,
            }
        }
    }


def build_command(
    claude: str,
    model: str,
    max_turns: int,
    workdir: Path,
    tools: list[str] | None = None,
    schema: dict | None = None,
) -> list[str]:
    cmd = [
        claude,
        "-p",
        "--output-format",
        "json",
        "--model",
        model,
        "--max-turns",
        str(max_turns),
        "--mcp-config",
        str(workdir / "mcp.json"),
        "--strict-mcp-config",
        "--tools",
        "",
        "--allowedTools",
        ",".join(tool_ids(tools if tools is not None else auto_tools({}))),
        "--permission-mode",
        "dontAsk",
        "--system-prompt-file",
        str(workdir / "system.md"),
        "--no-session-persistence",
    ]
    # Con un .cmd los argumentos pasan por cmd.exe: el esquema (llaves y
    # comillas) se omite y la respuesta se lee del texto.
    if not claude.lower().endswith((".cmd", ".bat")):
        cmd += ["--json-schema", json.dumps(schema or ANSWER_SCHEMA, separators=(",", ":"))]
    return cmd


PAID_ENV = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
)


def subprocess_runner(cmd: list[str], prompt: str, *, cwd: Path, timeout: float):
    """Ejecuta ``claude -p`` y devuelve ``(returncode, stdout, stderr)``."""
    env = dict(os.environ)
    # Permite lanzar el agente aunque el pipeline corra dentro de Claude Code.
    env.pop("CLAUDECODE", None)
    # Con una clave en el entorno (o en ``.env``), Claude Code factura por la API en vez de
    # usar la suscripción. El agente no gasta nunca de pago.
    for name in PAID_ENV:
        env.pop(name, None)
    # Con -p, los servidores de --mcp-config arrancan en segundo plano y el
    # primer turno podría empezar sin herramientas: que espere a conectarlos.
    env["MCP_CONNECTION_NONBLOCKING"] = "false"
    try:
        proc = subprocess.run(
            cmd,
            input=prompt,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=cwd,
            env=env,
            timeout=timeout,
        )
    except FileNotFoundError as e:
        raise AgentError("not_installed", f"No se pudo ejecutar Claude Code: {e}") from e
    except subprocess.TimeoutExpired as e:
        raise AgentError("timeout", f"claude -p superó {timeout:.0f} s") from e
    return proc.returncode, proc.stdout, proc.stderr


_JSON_OBJ = re.compile(r"\{.*\}", re.S)


def parse_answer(payload: dict) -> dict | None:
    """La respuesta estructurada del agente, del campo ``structured_output`` o del texto."""
    data = payload.get("structured_output")
    if isinstance(data, dict):
        return data
    text = payload.get("result") or ""
    m = _JSON_OBJ.search(text)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def usage_from(payload: dict, model: str) -> Usage:
    u = payload.get("usage") or {}
    cache_r = int(u.get("cache_read_input_tokens") or 0)
    cache_w = int(u.get("cache_creation_input_tokens") or 0)
    models = list((payload.get("modelUsage") or {}).keys())
    return Usage(
        runs=1,
        turns=int(payload.get("num_turns") or 0),
        input_tokens=int(u.get("input_tokens") or 0) + cache_r + cache_w,
        output_tokens=int(u.get("output_tokens") or 0),
        cache_read_tokens=cache_r,
        cost_usd=float(payload.get("total_cost_usd") or 0.0),
        duration_s=float(payload.get("duration_ms") or 0) / 1000,
        model=",".join(models) or model,
    )


# «You've hit your session limit», «Weekly limit reached», «Claude AI usage limit reached».
_LIMIT = re.compile(r"hit your\b.{0,20}\blimit|\b(?:session|weekly|usage|rate) limit|limit reached")


def _classify(text: str) -> str:
    t = text.lower()
    if any(k in t for k in ("not logged in", "/login", "invalid api key", "authentication")):
        return "auth"
    if _LIMIT.search(t):
        return "usage_limit"
    return "cli"


def run_claude(
    prompt: str,
    system: str,
    tools: list[str],
    cfg: dict,
    *,
    schema: dict,
    max_turns: int,
    images: list[str] | None = None,
    plans: list[str] | None = None,
    runner=None,
) -> tuple[dict, str, Usage, list[dict]]:
    """Una ejecución de ``claude -p``: ``(respuesta, estado, consumo, herramientas)``.

    ``estado``: ``ok``, ``max_turns`` o ``sin_json``; la respuesta es ``{}`` si no
    es ``ok``. Lanza :class:`AgentError` ante fallos de infraestructura.
    """
    vcfg = cfg.get("verifier", {})
    model = str(vcfg.get("model", "haiku"))
    timeout = float(vcfg.get("timeout_s", 420))
    runner = runner or subprocess_runner
    claude = find_claude(cfg) if runner is subprocess_runner else "claude"
    with tempfile.TemporaryDirectory(prefix="solar-agente-") as tmp:
        work = Path(tmp)
        tool_log = work / "tools.jsonl"
        (work / "mcp.json").write_text(
            json.dumps(mcp_config(tool_log, images or [], cfg, plans or [])), encoding="utf-8"
        )
        (work / "system.md").write_text(system, encoding="utf-8")
        cmd = build_command(claude, model, max_turns, work, tools, schema)
        t0 = time.perf_counter()
        code, out, err = runner(cmd, prompt, cwd=work, timeout=timeout)
        wall = time.perf_counter() - t0
        tool_calls = []
        if tool_log.exists():
            tool_calls = [
                json.loads(x) for x in tool_log.read_text(encoding="utf-8").splitlines() if x
            ]
    try:
        payload = json.loads(out)
    except (json.JSONDecodeError, TypeError):
        raise AgentError(_classify(f"{out}\n{err}"), (err or out or "sin salida")[:500]) from None
    if not isinstance(payload, dict):
        raise AgentError("cli", f"salida inesperada de claude -p: {str(out)[:200]}")
    usage = usage_from(payload, model)
    usage.duration_s = usage.duration_s or wall
    subtype = payload.get("subtype", "")
    if payload.get("is_error") and subtype == "success":
        raise AgentError(_classify(str(payload.get("result"))), str(payload.get("result"))[:500])
    status = "ok" if subtype == "success" else ("max_turns" if "max_turns" in subtype else subtype)
    answer = parse_answer(payload) if status == "ok" else None
    if status == "ok" and answer is None:
        status = "sin_json"
    return answer or {}, status, usage, tool_calls


def locate_with_agent(listing: Listing, cfg: dict, *, runner=None) -> dict:
    """Lanza el agente para un anuncio y devuelve su propuesta, sin validar.

    ``{method, source, ref_catastral, lat, lon, confidence, evidence, status,
    usage, model, tool_calls}``; ``ref_catastral`` es None si se abstiene o
    agota los turnos.
    """
    vcfg = cfg.get("verifier", {})
    tools = auto_tools(cfg)
    answer, status, usage, tool_calls = run_claude(
        build_prompt(listing),
        system_prompt(tools),
        tools,
        cfg,
        schema=ANSWER_SCHEMA,
        max_turns=int(vcfg.get("max_turns", 12)),
        images=listing.images,
        plans=listing.plans,
        runner=runner,
    )
    ref = answer.get("ref_catastral")
    return {
        "method": "agente",
        "source": f"agente Claude Code ({vcfg.get('model', 'haiku')})",
        "ref_catastral": str(ref).strip() if ref else None,
        "lat": answer.get("lat"),
        "lon": answer.get("lon"),
        "confidence": answer.get("confianza"),
        "evidence": [str(e) for e in answer.get("evidencias") or []][:12],
        "status": status,
        "usage": usage.summary(),
        "model": usage.model,
        "tool_calls": tool_calls,
        "_usage": usage,
    }


class CluesSystem:
    """Sistema del benchmark: el flujo completo de producción.

    Ficha de pruebas; si no acepta ninguna, pistas del agente y otra vez la
    ficha. Como :class:`~solar_agent.bench.runner.EvidenceSystem`, usa los pesos
    ajustados en ``dev``: solo vale medirlo en ``test``.
    """

    uses_agent = True

    def __init__(self, model: str = "haiku", runner=None):
        self.model = model
        self.runner = runner
        self.name = f"pistas:{model}"

    def run(self, listing: Listing, cfg: dict) -> tuple[ParcelFacts, Trace]:
        from ..evidence import locate
        from .clues import municipality_names, propose_hints

        facts, trace = ParcelFacts(), Trace()
        args = (listing.text, listing.municipality, listing.province, cfg)
        res = locate(*args, area_m2=listing.surface_m2)
        names = municipality_names(cfg, listing.municipality, listing.province)
        if res["status"] != "aceptada" and names:
            acfg = {**cfg, "verifier": {**cfg.get("verifier", {}), "model": self.model}}
            out = propose_hints(listing, acfg, names, runner=self.runner)
            trace.usage.add(out["_usage"])
            trace.tool_calls += out["tool_calls"]
            trace.status = out["status"]
            trace.steps.append(
                {"type": "pistas", "accepted": out["accepted"], "rejected": out["rejected"]}
            )
            if out["hints"]:
                res = locate(*args, area_m2=listing.surface_m2, hints=out["hints"])
        refs = [r["ref"] for r in res["ranking"][:3]]
        if res["status"] == "aceptada":
            facts.ref_catastral = refs[0]
            facts.provenance["ref_catastral"] = "pistas" if trace.usage.runs else "pruebas"
        else:
            facts.candidates = refs
        trace.steps.append({"type": "pruebas", "status": res["status"], "top": res["ranking"][:3]})
        return facts, trace


class AgentSystem:
    """Sistema del benchmark: cascada determinista y, si no basta, el agente.

    Así se mide lo que el agente añade sobre las reglas y lo que consume en los
    casos difíciles, igual que en el pipeline. Su respuesta solo cuenta si pasa
    la validación determinista.
    """

    uses_agent = True

    def __init__(self, model: str = "haiku", runner=None):
        self.model = model
        self.runner = runner
        self.name = f"agente:{model}"

    def run(self, listing: Listing, cfg: dict) -> tuple[ParcelFacts, Trace]:
        from ..textparse import surface_m2_from_text
        from ..verification import validate_location
        from .extract import RulesV2

        facts, trace = RulesV2().run(listing, cfg)
        if facts.ref_catastral:
            trace.steps.append({"type": "route", "to": "cascada"})
            return facts, trace
        surface = listing.surface_m2 or surface_m2_from_text(listing.text)
        agent_listing = Listing(
            text=listing.text,
            municipality=listing.municipality,
            province=listing.province,
            surface_m2=surface,
            lat=listing.lat,
            lon=listing.lon,
            images=listing.images,
            plans=listing.plans,
        )
        acfg = {**cfg, "verifier": {**cfg.get("verifier", {}), "model": self.model}}
        found = locate_with_agent(agent_listing, acfg, runner=self.runner)
        trace.usage.add(found.pop("_usage"))
        trace.tool_calls += found.pop("tool_calls")
        trace.status = found["status"]
        step = {"type": "agent", **{k: found[k] for k in ("ref_catastral", "confidence")}}
        step["evidence"] = found["evidence"]
        if found["ref_catastral"]:
            val = validate_location(
                found["ref_catastral"],
                municipality=listing.municipality,
                surface_m2=surface,
                cfg=cfg,
                province=listing.province,
            )
            step.update(valid=val["ok"], reasons=val["reasons"])
            if val["ok"]:
                facts.ref_catastral = val["ref"]
                facts.lat, facts.lon = val.get("lat"), val.get("lon")
                facts.provenance["ref_catastral"] = "agente"
            else:
                trace.status = "rejected"
                facts.provenance["rechazada"] = val["ref"]
        trace.steps.append(step)
        return facts, trace
