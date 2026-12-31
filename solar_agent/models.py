"""Modelos de datos del agente."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

# Nombre legible del portal de origen (para mensajes y avisos). El anuncio
# puede venir de varios sitios; nunca asumir "Idealista".
SOURCE_LABELS = {
    "idealista": "Idealista",
    "fotocasa": "Fotocasa",
    "pisos.com": "pisos.com",
    "milanuncios": "Milanuncios",
    "subastas-boe": "la subasta (BOE)",
    "demo": "el ejemplo",
    "manual": "el anuncio",
    "": "el anuncio",
}

# Valores admitidos para la precisión de la coordenada de entrada.
PRECISION_EXACT = "exacta"
PRECISION_APPROX = "aproximada"
_PRECISION_ALIASES = {
    "exacta": PRECISION_EXACT,
    "exacto": PRECISION_EXACT,
    "exact": PRECISION_EXACT,
    "verificada": PRECISION_EXACT,
    "catastro": PRECISION_EXACT,
    "aproximada": PRECISION_APPROX,
    "aproximado": PRECISION_APPROX,
    "approx": PRECISION_APPROX,
    "approximate": PRECISION_APPROX,
    "municipio": PRECISION_APPROX,
    "paraje": PRECISION_APPROX,
}


# Criterios en el orden en que se evalúan (cabecera estable del CSV).
CRITERIA_NAMES = [
    "Superficie",
    "Pendiente",
    "Irradiación",
    "Conexión a red",
    "Espacios protegidos",
    "Acceso / núcleos",
    "Inundabilidad",
]
# Lo único que no depende del punto: la superficie del anuncio. Con ubicación
# aproximada, el resto de criterios puntúa y avisa, pero no descarta.
POINT_INDEPENDENT = {"Superficie"}


# Orden del ranking: primero el veredicto y, dentro de cada uno, la puntuación.
# Una parcela descartada por una regla dura (p. ej. dentro de Red Natura) puede
# tener buena media ponderada, pero nunca debe aparecer por encima de una viable.
VERDICT_ORDER = {"VIABLE": 0, "REVISAR": 1, "DESCARTAR": 2}
# La que ha fallado al analizarse: no es un veredicto, va al final y sin nota.
NOT_ANALYZED = "SIN ANALIZAR"
# Así empieza la duda de una subasta que no vende la finca entera: verificarla no la quita.
PARTIAL_SALE = "solo se vende"


def rank_key(result) -> tuple:
    """Clave de ordenación de ``ViabilityResult``: veredicto y luego puntuación."""
    return (VERDICT_ORDER.get(result.verdict, 3), -(result.overall_score or 0.0))


def source_label(src: str) -> str:
    """Nombre legible del portal de origen; genérico si se desconoce."""
    return SOURCE_LABELS.get((src or "").strip().lower(), (src or "el anuncio"))


def from_source_label(src: str) -> str:
    """«de Idealista», «del anuncio», «de la subasta (BOE)»… (sin «de el»)."""
    label = source_label(src)
    if label.startswith("el "):
        return "del " + label[3:]
    return "de " + label


# Lo que el portal dice del punto de su mapa (no es la precisión de ``lat``/``lon``
# para puntuar: un punto «exacto» lo pone quien anuncia y puede estar mal).
_POINT_ALIASES = {
    **dict.fromkeys(("exacto", "exacta", "exact"), "exacto"),
    **dict.fromkeys(("oculto", "oculta", "hidden", "zona", "aproximado"), "oculto"),
}


def normalize_point(value: str | None) -> str:
    """``exacto``, ``oculto`` o '' si el anuncio no dice nada de su punto."""
    return _POINT_ALIASES.get((value or "").strip().lower(), "")


def normalize_precision(value: str | None) -> str:
    """Normaliza la precisión declarada de la coordenada ('' si se desconoce)."""
    return _PRECISION_ALIASES.get((value or "").strip().lower(), "")


@dataclass
class Parcel:
    """Una parcela / terreno candidato."""

    id: str
    title: str
    lat: float
    lon: float
    size_m2: float | None = None  # superficie del terreno
    price_eur: float | None = None
    municipality: str = ""
    url: str = ""
    source: str = ""  # "idealista", "manual", ...
    # Datos del anuncio para geolocalizar la parcela real (Catastro):
    description: str = ""  # texto de la ficha (puede traer RC)
    ref_catastral: str = ""  # referencia catastral si se conoce
    images: list = field(default_factory=list)  # URLs o rutas de las fotos
    plans: list = field(default_factory=list)  # las que el portal marca como plano
    # Si ``lat``/``lon`` son el punto del mapa del anuncio: "exacto" u "oculto".
    point_kind: str = ""
    # Precisión de lat/lon: "exacta" (parcela real), "aproximada" (municipio o
    # paraje) o "" (desconocida). Solo "exacta" permite descartar por los
    # criterios que dependen del punto; lo demás da un veredicto provisional.
    coord_precision: str = ""
    # Clase catastral si se conoce ("RU" rústica, "UR" urbana). Lo urbano se
    # descarta: el proyecto solo criba suelo rústico.
    catastro_class: str = ""
    # Por qué la parcela de ``ref_catastral`` puede no ser lo que se vende (otro
    # municipio, otra superficie). Con duda, el veredicto es provisional aunque la
    # coordenada sea exacta. ``listed_m2`` es la superficie que da el anuncio cuando
    # ``size_m2`` es ya la oficial (0 si no da ninguna).
    doubt: str = ""
    listed_m2: float | None = None
    province: str = ""  # la del anuncio, si la da

    @property
    def size_ha(self) -> float | None:
        return self.size_m2 / 10000.0 if self.size_m2 else None

    @property
    def price_per_m2(self) -> float | None:
        if self.price_eur and self.size_m2:
            return self.price_eur / self.size_m2
        return None


@dataclass
class CriterionScore:
    """Resultado de un criterio individual de viabilidad."""

    name: str
    score: float | None  # 0-100; None = no puntúa y su peso se reparte entre los demás
    value: float | None = None
    unit: str = ""
    detail: str = ""
    hard_fail: bool = False  # si True, descarta la parcela
    needs_review: bool = False  # si True, por alta que sea la nota no pasa de REVISAR
    # Con ubicación aproximada, un criterio que dependa del punto no descarta:
    # se marca aquí que descartaría si esa ubicación fuera la real.
    would_discard: bool = False
    source: str = ""  # procedencia del dato (oficial/OSM/...)
    meta: dict = field(default_factory=dict)  # datos extra para el dashboard


@dataclass
class ViabilityResult:
    """Resultado completo del análisis de una parcela."""

    parcel: Parcel
    criteria: list[CriterionScore] = field(default_factory=list)
    overall_score: float | None = 0.0  # None = sin analizar
    verdict: str = ""  # VIABLE / REVISAR / DESCARTAR / NOT_ANALYZED
    potential_mw: float | None = None
    notes: list[str] = field(default_factory=list)
    # Veredicto provisional: la coordenada no es la de la parcela real, así
    # que los criterios que dependen del punto no han podido descartar.
    provisional: bool = False
    # Candidato a verificación de ubicación: ["N1"], ["N2"] o ["N1", "N2"]
    # (doble candidato: bueno con y sin los criterios de ubicación).
    candidate: list[str] = field(default_factory=list)
    # Resultado de la verificación (cascada determinista o agente): estado,
    # referencia catastral, evidencias, comprobaciones y consumo.
    verification: dict = field(default_factory=dict)
    error: str = ""  # por qué no se pudo analizar

    @classmethod
    def not_analyzed(cls, parcel: Parcel, exc: Exception) -> ViabilityResult:
        """La parcela cuyo análisis ha fallado: sale en los informes, con el motivo."""
        message = " ".join(str(exc).split())
        reason = f"{type(exc).__name__}: {message}" if message else type(exc).__name__
        return cls(
            parcel=parcel,
            overall_score=None,
            verdict=NOT_ANALYZED,
            notes=[f"Sin analizar: {reason}"],
            error=reason,
        )

    def to_dict(self) -> dict:
        d = asdict(self)
        # No volcamos el texto largo del anuncio al JSON (puede ser enorme);
        # conservamos la referencia catastral, que sí es útil en la salida.
        d["parcel"].pop("description", None)
        d["parcel"].pop("images", None)
        d["parcel"].pop("plans", None)
        d["parcel"]["size_ha"] = self.parcel.size_ha
        d["parcel"]["price_per_m2"] = self.parcel.price_per_m2
        return d
