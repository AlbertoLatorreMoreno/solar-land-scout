"""La misma finca en varios anuncios: la parcela que da uno vale para los demás.

Es corriente que varias agencias, o varios portales, anuncien la misma finca. Una
oculta el punto y no da la referencia; otra trae el polígono y la parcela, o el plano.

Dos anuncios son de la misma finca si están en el mismo municipio y comparten una
superficie **exacta y no redonda**: 224.570 m² en los dos, o la de uno escrita en el
texto del otro (que suele dar la catastral y la registral). En ese caso las dos tienen
que parecerse: si no, uno vende el lote entero y el otro una de sus fincas, y sus planos
señalarían a la vecina. Dos parcelas cualesquiera
de más de 2 ha del mismo municipio miden lo mismo al metro en 2 de cada 100.000
parejas. Una cifra redonda no vale ni aunque coincida el precio: hay fincas distintas
de 30.000 m² y 160.000 €. Tampoco se cruzan si cada uno cita parcelas diferentes.

Los anuncios no se mezclan: cada uno se resuelve con lo suyo, porque el texto y los
planos de otro también meten ruido. Lo que se comparte es la parcela encontrada, si
ninguno lo contradice (:func:`solar_agent.verification.verify_result`).
"""

from __future__ import annotations

import re
from collections import defaultdict

from .geo.geolocate import wrong_control
from .geo.nomenclator import plain
from .models import Parcel
from .textparse import _without_borders, polygon_parcel_from_text, refs_from_text

ROUND = 100  # una superficie múltiplo de esto es una cifra redonda: no identifica nada
MIN_AREA_M2 = 1000
SAME_SIZE = 0.75  # la menor, entre la mayor: por debajo, uno anuncia una parte del otro

_AREA = re.compile(
    r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+|\d{4,8})(?:,\d+)?\s*(?:m2|m²|mts|metros)", re.I
)


def _exact(area: float | None) -> int | None:
    """La superficie en metros enteros, si es una cifra que identifica la finca."""
    n = round(area or 0)
    return n if n >= MIN_AREA_M2 and n % ROUND else None


def _areas(text: str) -> set[int]:
    return {int(m.replace(".", "")) for m in _AREA.findall(_without_borders(text or ""))}


def _cited(p: Parcel) -> set[str]:
    """Polígono y parcela (``PPPNNNNN``) de las fincas rústicas que cita el anuncio."""
    own = "" if wrong_control(p.ref_catastral) else p.ref_catastral  # mal copiada: no cuenta
    refs = [*refs_from_text(p.description), re.sub(r"\W", "", own).upper()]
    out = {r[6:14] for r in refs if re.match(r"\d{5}[A-Z]\d{8}", r)}
    named = polygon_parcel_from_text(p.description)
    return out | {f"{int(pol):03d}{int(par):05d}" for pol, par, sure in named if sure}


def same_land(a: Parcel, b: Parcel) -> bool:
    """¿Anuncian los dos la misma finca?"""
    if not a.municipality or plain(a.municipality) != plain(b.municipality):
        return False
    if a.province and b.province and plain(a.province) != plain(b.province):
        return False
    if not (a.size_m2 and b.size_m2) or min(a.size_m2, b.size_m2) < SAME_SIZE * max(
        a.size_m2, b.size_m2
    ):
        return False
    x, y = _exact(a.size_m2), _exact(b.size_m2)
    if not ((x and x == y) or x in _areas(b.description) or y in _areas(a.description)):
        return False
    mine, theirs = _cited(a), _cited(b)
    return not (mine and theirs) or bool(mine & theirs)


def find_twins(parcels: list[Parcel]) -> dict[int, list[Parcel]]:
    """``{id(anuncio): los otros anuncios de su misma finca}``; sin repetidos, no sale."""
    by_town: dict[str, list[Parcel]] = defaultdict(list)
    for p in parcels:
        by_town[plain(p.municipality)].append(p)
    out: dict[int, list[Parcel]] = defaultdict(list)
    for town in by_town.values():
        for i, a in enumerate(town):
            for b in town[i + 1 :]:
                if same_land(a, b):
                    out[id(a)].append(b)
                    out[id(b)].append(a)
    return dict(out)


def twins_note(p: Parcel, twins: list[Parcel]) -> str:
    """Aviso para la ficha: dónde más se anuncia y a qué precio."""

    def shown(q: Parcel) -> str:
        price = f" por {q.price_eur:,.0f} €".replace(",", ".") if q.price_eur else ""
        return f"{q.id}{price}"

    own = f" Este pide {p.price_eur:,.0f} €.".replace(",", ".") if p.price_eur else ""
    return f"🔁 La misma finca se anuncia también en {', '.join(map(shown, twins))}.{own}"
