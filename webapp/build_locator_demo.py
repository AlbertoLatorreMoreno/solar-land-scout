"""Genera el ejemplo de la pestaña «Localizador» de la web (``data/locator.js``).

El municipio, las parcelas y los anuncios son INVENTADOS: los datos del Catastro no se
pueden republicar y los anuncios son de sus portales. Lo que no es inventado es la
decisión: la toma el motor de verdad (``solar_agent.evidence.locate``), con los pesos
que usa siempre. El agente de Claude Code no interviene aquí.

Uso (desde la raíz del proyecto, sin red)::

    python webapp/build_locator_demo.py

Un test vuelve a generarlo y falla si lo publicado ya no es lo que decide el motor.
"""

from __future__ import annotations

import json
import math
import random
import re
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from solar_agent import evidence as ev  # noqa: E402
from solar_agent.config import load_config  # noqa: E402
from solar_agent.geo import catastro_atom as atom  # noqa: E402
from solar_agent.geo.nomenclator import plain  # noqa: E402

OUT = ROOT / "webapp" / "data" / "locator.js"
TOWN, PROVINCE, CODE = "Villaltiva de la Encina", "Provincia inventada", "99999"
PLACES = ["Cañada del Búho", "Los Jarales", "Haza Redonda", "El Tomillar", "Cerro Albar",
          "Las Pedrizas", "La Umbría", "Majada Vieja", "Los Barrancones", "El Retamal",
          "Pozo Amargo", "La Solanilla"]  # fmt: skip
WAYS = ["Camino de las Ánimas", "Camino del Molinillo", "Camino de Valdeparra", "Camino Hondo"]
CROPS = ["OLIVOS SECANO", "LABOR SECANO", "PASTOS", "ALMENDROS SECANO"]
X0, Y0, ZONE = 400_000.0, 4_100_000.0, 30
WIDTH, HEIGHT, COLS, PER_POLYGON, ROWS = 2000, 1210, 3, 60, 6  # metros y parcelas

# Lo que resta: ``explain`` solo dice lo que hay a favor.
_AGAINST = {
    "superficie": "mide {area}, y el anuncio dice {said}",
    "linde": "no linda con ningún camino",
    "vecino": "no toca el camino que nombra el anuncio",
    "cultivo": "otro cultivo: {crop}",
    "construida_no": "tiene construcciones y el anuncio no las nombra",
    "paraje": "está en otro paraje",
    "distancia": "lejos del paraje que nombra el anuncio",
}


def _bend(x: float, y: float) -> tuple[float, float]:
    """Ondula la cuadrícula: con lindes rectos no parecería un parcelario."""
    dx = 55 * math.sin(y / 610) + 22 * math.sin(x / 390 + y / 270)
    dy = 48 * math.sin(x / 730) + 20 * math.sin(y / 350 - x / 310)
    return x + dx, y + dy


def _ring(x0: float, y0: float, x1: float, y1: float, step: float) -> list[tuple[float, float]]:
    out = []
    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
    for (ax, ay), (bx, by) in zip(corners, corners[1:], strict=False):
        n = max(1, math.ceil(math.hypot(bx - ax, by - ay) / step))
        out += [_bend(ax + (bx - ax) * i / n, ay + (by - ay) * i / n) for i in range(n)]
    return [(X0 + x, Y0 + y) for x, y in [*out, out[0]]]


def _area(ring) -> float:
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:], strict=False))) / 2


def build_town(seed: int = 1) -> tuple[atom.Municipality, dict[str, dict], dict[str, tuple]]:
    """Doce polígonos con un camino entre filas: parcelas, fichas del «Catastro» y lindes."""
    rnd = random.Random(seed)
    parcels, cat, boxes = {}, {}, {}

    def add(ref, box, names, crops=(), buildings=()):
        ring = _ring(*box, step=60)
        local = [(x - X0, y - Y0) for x, y in ring]  # más preciso que con las coordenadas enteras
        xs, ys = [p[0] for p in ring], [p[1] for p in ring]
        parcels[ref] = atom.CadParcel(
            ref, round(_area(local)), [ring], sum(xs[:-1]) / len(xs[:-1]),
            sum(ys[:-1]) / len(ys[:-1]), (min(xs), min(ys), max(xs), max(ys)),
        )  # fmt: skip
        cat[ref] = {"paraje": names[0], "names": list(names), "crops": list(crops),
                    "buildings": list(buildings)}  # fmt: skip
        boxes[ref] = box

    for pol in range(1, len(PLACES) + 1):
        px, py = (pol - 1) % COLS * WIDTH, (pol - 1) // COLS * HEIGHT
        cuts = [0, *sorted(rnd.uniform(0.08, 0.92) for _ in range(ROWS - 1)), 1]
        cuts = [(c + i / ROWS) / 2 for i, c in enumerate(cuts)]
        n = 0
        for a, b in zip(cuts, cuts[1:], strict=False):
            shares, x = [rnd.lognormvariate(0, 0.6) for _ in range(PER_POLYGON // ROWS)], px
            for share in shares:
                n, end = n + 1, x + WIDTH * share / sum(shares)
                add(f"{CODE}A{pol:03d}{n:05d}", (x, py + 1200 * a, end, py + 1200 * b),
                    [PLACES[pol - 1].upper()], [rnd.choice(CROPS)],
                    ["ALMACEN"] if rnd.random() < 0.12 else [])  # fmt: skip
                x = end
        if px == 0:
            way = (0, py + 1200, WIDTH * COLS, py + HEIGHT)
            add(f"{CODE}A{pol:03d}09001", way, [WAYS[(pol - 1) // COLS].upper()])
    return atom.Municipality(CODE, ZONE, parcels), cat, boxes


def _place_point(i: int) -> tuple[float, float]:
    x, y = _bend(i % COLS * WIDTH + WIDTH / 2, i // COLS * HEIGHT + HEIGHT / 2)
    return X0 + x, Y0 + y


@contextmanager
def invented(muni, cat):
    """El motor de verdad, con el municipio inventado en lugar del Catastro y la red."""

    def gazetteer(cfg, name, m):
        found = [i for i, p in enumerate(PLACES) if plain(p) in plain(name)]
        points = [(i, atom.from_utm(*_place_point(i), ZONE)) for i in found]
        return [{"nombre": PLACES[i], "lat": lat, "lon": lon} for i, (lat, lon) in points]

    fakes = {
        "resolve_municipality": lambda cfg, province, m: (CODE, TOWN),
        "municipality_parcels": lambda cfg, code: muni,
        "cat_municipality": lambda cfg, code: cat,
        "cat_details": lambda ref, cfg: cat.get(ref),
        "cadastral_ref_details": lambda ref, cfg: None,
        "nominatim_candidates": lambda cfg, q, limit=5: [],
        "nga_search": gazetteer,
    }
    with mock.patch.multiple(ev, **fakes):
        yield


def _m2(x: float) -> str:
    return f"{x:,.0f} m²".replace(",", ".")


def _said_area(m2: int) -> str:
    return f"{m2 // 10_000} ha, {m2 % 10_000 // 100} a y {m2 % 100} ca"


def _label(ref: str) -> str:
    return f"Polígono {int(ref[6:9])} · parcela {int(ref[9:])}"


def _pick(muni, cat) -> str:
    """La finca que se vende: un olivar sin nave del polígono 1 que toca el camino."""
    way = f"{CODE}A00109001"
    return next(
        r for r in sorted(muni.touching(way))
        if r[6:9] == "001" and r != way and "OLIVOS" in cat[r]["crops"][0]
        and not cat[r]["buildings"] and 15_000 < muni.parcels[r].area_m2 < 60_000
    )  # fmt: skip


def _read(text: str, m2: float | None, point) -> list[str]:
    """Lo que las reglas sacan del anuncio, para enseñarlo."""
    clues = ev.read_clues(text, TOWN, m2)
    out = [f"polígono {pol}, parcela {par}" for pol, par, _ in clues.direct]
    out += [f"paraje: {t}" for t in clues.toponyms]
    if clues.area_m2:
        out.append(f"superficie: {_m2(clues.area_m2)}")
    if clues.crops:
        out.append("cultivo: " + ", ".join(sorted(clues.crops)))
    if clues.borders_public:
        out.append("linda con un camino")
    return out + (["punto aproximado del portal"] if point else [])


def _candidate(row: dict, cat, said: float | None) -> dict:
    pros = [re.sub(r" \(×[\d.]+\)$", "", e) for e in ev.explain(row)]
    cons = [
        _AGAINST[f].format(area=_m2(row["area_m2"]), said=_m2(said or 0),
                           crop=", ".join(cat[row["ref"]]["crops"]).lower())
        for f, ratio in sorted(row["ratios"].items(), key=lambda t: t[1])
        if ratio < 0.67 and f in _AGAINST
    ]  # fmt: skip
    return {"ref": row["ref"], "label": _label(row["ref"]), "area": _m2(row["area_m2"]),
            "pros": pros[:4], "cons": cons[:3]}  # fmt: skip


def build(seed: int = 1) -> dict:
    muni, cat, boxes = build_town(seed)
    gold = _pick(muni, cat)
    p = muni.parcels[gold]
    m2, number = p.area_m2, int(gold[9:])
    missing = 345
    assert f"{CODE}A001{missing:05d}" not in muni.parcels
    full = (
        "Se vende olivar de secano en el paraje Cañada del Búho. {cite}Superficie: "
        + _said_area(m2)
        + ". Linda al norte con el Camino de las Ánimas."
    )
    vague = (
        f"Se vende finca rústica en el paraje Cañada del Búho, de unas {round(m2 / 1e4)} hectáreas."  # noqa: E501
    )
    near = atom.from_utm(p.x + 300, p.y - 400, ZONE)  # el portal no da el punto bueno
    cases = [
        ("cita", "Cita su parcela", full.format(cite=f"Polígono 1, parcela {number}. "), None),
        ("sin-cita", "No la cita, pero da la superficie exacta", full.format(cite=""), near),
        ("no-existe", "Cita una parcela que no existe",
         full.format(cite=f"Polígono 1, parcela {missing}. "), near),
        ("vago", "Solo dice el paraje", vague, None),
    ]  # fmt: skip

    cfg = load_config()
    out = {}
    with tempfile.TemporaryDirectory() as tmp, invented(muni, cat):
        cfg["apis"] = {**cfg["apis"], "cache_dir": tmp, "catastro_cat_dir": ""}
        for key, title, text, point in cases:
            where = {"area_m2": m2, "point": point, "point_kind": "oculto"} if point else {}
            res = ev.locate(text, TOWN, PROVINCE, cfg, **where)
            said = ev.read_clues(text, TOWN, where.get("area_m2")).area_m2
            out[key] = {
                "key": key, "title": title, "text": text,
                "read": _read(text, where.get("area_m2"), point),
                "accepted": res["status"] == "aceptada",
                "candidates": [_candidate(r, cat, said) for r in res["ranking"][:3]],
            }  # fmt: skip
            if point:
                x, y = atom.to_utm(*point, ZONE)
                out[key]["point"] = _xy(x, y)

        blind = ev.locate(full.format(cite=""), TOWN, PROVINCE, cfg, area_m2=m2)
        assert blind["status"] == "ambigua"  # sin el punto del portal no se decide

    # Las explicaciones solo valen si el motor ha decidido esto.
    first = {k: c["candidates"][0]["ref"] for k, c in out.items()}
    assert [c["accepted"] for c in out.values()] == [True, True, False, False]
    assert first["cita"] == first["sin-cita"] == first["no-existe"] == gold
    alike = sum(
        r[6:9] == "001"
        and int(r[9:]) < 9000
        and abs(q.area_m2 / (round(m2 / 1e4) * 1e4) - 1) <= 0.25
        for r, q in muni.parcels.items()
    )
    shown = any(c["ref"] == gold for c in out["vago"]["candidates"])
    out["cita"]["why"] = (
        "Da su polígono y su parcela, y la superficie, el paraje y el camino lo confirman."  # noqa: E501
    )
    out["sin-cita"]["why"] = (
        "Decide que una mide lo mismo al metro y está a menos de 1 km del punto del portal. El "
        "paraje y el camino lo refuerzan, pero sin ese punto no se elegiría: en otro sitio puede "
        "haber una igual por azar."
    )
    out["no-existe"]["why"] = (
        "Es el anuncio anterior con una cita que no está en el Catastro. Las pruebas siguen "
        "señalando a la misma, pero algo no cuadra: puede ser una errata u otra finca. Se propone "
        "y decide una persona."
    )
    out["vago"]["why"] = (
        f"En ese paraje hay {alike} parcelas de tamaño parecido y nada las distingue. Se proponen "
        f"tres y no se elige ninguna: {'la buena es una de ellas' if shown else 'la buena no está entre ellas'}, "  # noqa: E501
        "pero con este texto nadie podría saberlo."
    )
    return {
        "town": TOWN,
        "count": sum(int(r[9:]) < 9000 for r in muni.parcels),
        "size": [WIDTH * COLS // 10, len(WAYS) * HEIGHT // 10],
        "gold": gold,
        "parcels": {r: _path(b) for r, b in boxes.items() if int(r[9:]) < 9000},
        "ways": [_path(b) for r, b in boxes.items() if int(r[9:]) >= 9000],
        "places": [[n, *_xy(*_place_point(i))] for i, n in enumerate(PLACES)],
        "cases": list(out.values()),
    }


def _xy(x: float, y: float) -> list[int]:
    """Metros → unidades del dibujo (1 = 10 m), con el norte arriba."""
    return [round((x - X0) / 10), round((len(WAYS) * HEIGHT - (y - Y0)) / 10)]


def _path(box) -> str:
    points = [_xy(x, y) for x, y in _ring(*box, step=160)[:-1]]
    return "M" + "L".join(f"{x} {y}" for x, y in points) + "Z"


def render(data: dict) -> str:
    return (
        "// Ejemplo INVENTADO del localizador: municipio, parcelas y anuncios. La decisión es la\n"
        "// del motor de verdad. Generado por webapp/build_locator_demo.py\n"
        f"window.LOCATOR_DEMO = {json.dumps(data, ensure_ascii=False, separators=(',', ':'))};\n"
    )


def main() -> int:
    data = build()
    OUT.write_text(render(data), encoding="utf-8", newline="\n")
    for c in data["cases"]:
        print(f"{'ACEPTADA' if c['accepted'] else 'EN DUDA ':8}  {c['title']}")
    print(f"{OUT.relative_to(ROOT)}: {OUT.stat().st_size / 1024:.0f} KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
