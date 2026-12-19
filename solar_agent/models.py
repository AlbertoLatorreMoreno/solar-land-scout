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


def source_label(src: str) -> str:
    """Nombre legible del portal de origen; genérico si se desconoce."""
    return SOURCE_LABELS.get((src or "").strip().lower(), (src or "el anuncio"))


def from_source_label(src: str) -> str:
    """«de Idealista», «del anuncio», «de la subasta (BOE)»… (sin «de el»)."""
    label = source_label(src)
    if label.startswith("el "):
        return "del " + label[3:]
    return "de " + label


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
    images: list = field(default_factory=list)  # URLs de fotos/planos (OCR/visión)
    # Precisión de lat/lon: "exacta" (parcela real), "aproximada" (municipio o
    # paraje) o "" (desconocida). Con "exacta" no se intenta afinar ubicación.
    coord_precision: str = ""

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
    score: float  # 0-100
    value: float | None = None
    unit: str = ""
    detail: str = ""
    hard_fail: bool = False  # si True, descarta la parcela
    source: str = ""  # procedencia del dato (oficial/OSM/...)
    meta: dict = field(default_factory=dict)  # datos extra para el dashboard


@dataclass
class ViabilityResult:
    """Resultado completo del análisis de una parcela."""

    parcel: Parcel
    criteria: list[CriterionScore] = field(default_factory=list)
    overall_score: float = 0.0
    verdict: str = ""  # VIABLE / REVISAR / DESCARTAR
    potential_mw: float | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        # No volcamos el texto largo del anuncio al JSON (puede ser enorme);
        # conservamos la referencia catastral, que sí es útil en la salida.
        d["parcel"].pop("description", None)
        d["parcel"].pop("images", None)
        d["parcel"]["size_ha"] = self.parcel.size_ha
        d["parcel"]["price_per_m2"] = self.parcel.price_per_m2
        return d
