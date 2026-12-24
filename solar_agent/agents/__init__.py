"""Del anuncio a la parcela catastral: reglas deterministas y agente verificador.

La extracción del texto es determinista (:mod:`solar_agent.textparse` y
:class:`~solar_agent.agents.extract.RulesV2`). Lo agéntico es la **verificación
de la ubicación**: Claude Code, con la suscripción del usuario, relaciona los
lugares que cita el anuncio con los nombres oficiales del Catastro
(:mod:`solar_agent.agents.clues`) y el código decide con esas pistas
(:mod:`solar_agent.evidence`). Ver ``docs/AGENTS.md``.

Todos los sistemas comparten la misma entrada (:class:`Listing`) y la misma
salida (:class:`ParcelFacts`), de modo que el benchmark los compara en igualdad
de condiciones:

====================  =====================================================
``rules``             expresiones regulares + Catastro (la versión 2.1.0)
``rules+catastro``    reglas mejoradas + datos oficiales del Catastro
``pruebas``           ficha de pruebas: acepta solo la parcela que destaca
``pistas:<modelo>``   ficha de pruebas y, si no basta, pistas del agente y otra vez la ficha
``agente:<modelo>``   cascada determinista y, si no basta, el agente de búsqueda
====================  =====================================================
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field


class AgentError(Exception):
    """Fallo de infraestructura del agente (no puntúa como fallo del sistema).

    ``kind``: ``not_installed`` (no se encuentra ``claude``), ``auth`` (sin
    sesión), ``timeout``, ``usage_limit``, ``catastro`` (el Catastro no contesta y
    sin él no puede buscar) o ``cli`` (otro error de Claude Code).
    """

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass
class Listing:
    """Lo que un usuario tiene de un terreno: el texto y dónde está, más o menos."""

    text: str
    municipality: str = ""
    province: str = ""
    # Opcionales: superficie del anuncio, punto aproximado y fotos.
    surface_m2: float | None = None
    lat: float | None = None
    lon: float | None = None
    images: list = field(default_factory=list)
    # Las que el portal marca como plano: se enseñan primero y a más tamaño.
    plans: list = field(default_factory=list)


@dataclass
class ParcelFacts:
    """Lo que el motor de puntuación necesita saber de la parcela."""

    is_rustic: bool | None = None
    surface_m2: float | None = None
    ref_catastral: str | None = None  # parcela localizada (14 caracteres)
    lat: float | None = None
    lon: float | None = None
    # De dónde sale cada dato: "texto", "catastro", "agente"…
    provenance: dict = field(default_factory=dict)
    # Si no responde: referencias que propone para revisar a mano, por orden.
    candidates: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Usage:
    """Consumo de una ejecución de Claude Code (``claude -p --output-format json``).

    Con la suscripción no se paga por token: ``cost_usd`` es el coste *nocional*
    que calcula Claude Code (lo que costaría por API), útil para comparar
    modelos, no un gasto real.
    """

    runs: int = 0  # invocaciones de claude -p
    turns: int = 0
    input_tokens: int = 0  # incluye lectura y escritura de caché
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: float = 0.0
    duration_s: float = 0.0
    model: str = ""

    def add(self, other: Usage) -> None:
        self.runs += other.runs
        self.turns += other.turns
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.cost_usd += other.cost_usd
        self.duration_s += other.duration_s
        self.model = other.model or self.model

    def summary(self) -> dict:
        return {
            "agent_runs": self.runs,
            "turns": self.turns,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cost_usd": round(self.cost_usd, 6),
            "agent_time_s": round(self.duration_s, 3),
        }


@dataclass
class Trace:
    """Lo que hizo un sistema para un caso: herramientas, agente y pasos."""

    usage: Usage = field(default_factory=Usage)
    tool_calls: list[dict] = field(default_factory=list)
    steps: list[dict] = field(default_factory=list)
    status: str = "ok"  # ok | max_turns | rejected | error
    error: str = ""

    @property
    def tool_latency_s(self) -> float:
        return sum(c.get("latency_s", 0.0) for c in self.tool_calls)

    def summary(self) -> dict:
        return {
            **self.usage.summary(),
            "tool_calls": len(self.tool_calls),
            "tool_latency_s": round(self.tool_latency_s, 3),
            "status": self.status,
        }
