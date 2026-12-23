"""El entorno de la finca en un plano o una captura, comparado con cada finalista (sin red)."""

from __future__ import annotations

import io
import random

import pytest
import requests
from test_listing_signals import ELE, GOLD, X, Y, _box, _cad

from solar_agent import evidence as ev
from solar_agent import listing_signals as ls
from solar_agent.geo import catastro_atom as atom
from solar_agent.geo import plan_context as pc
from solar_agent.geo import plan_shape as ps
from solar_agent.models import Parcel
from solar_agent.verification import _by_evidence

Image = pytest.importorskip("PIL.Image")
ImageDraw = pytest.importorskip("PIL.ImageDraw")

TWIN = "41016A00700056"  # la misma L, a 2 km y con otros alrededores
FAR = 2000


def _around(dx: float, sheet: int, strips: tuple[tuple, ...]) -> list:
    """Parcelas desiguales alrededor de una L puesta en ``dx``: franjas ``(y, alto, anchos)``."""
    out = []
    for y, high, widths in strips:
        x = dx - 220.0
        for w in widths:
            out.append(_cad(f"41016A{sheet:03d}{100 + len(out):05d}", _box(x, y, w - 3, high)))
            x += w
    return out


@pytest.fixture
def muni():
    parcels = [_cad(GOLD, ELE), _cad(TWIN, [(FAR + x, y) for x, y in ELE])]
    parcels += _around(
        0, 4, ((115, 60, (70, 45, 120, 60, 90, 150)), (-95, 85, (110, 160, 50, 220)))
    )
    parcels += _around(FAR, 7, ((150, 90, (200, 170, 150)), (-60, 25, (50, 90, 240, 150))))
    parcels += [
        _cad(f"41016A005{100 + i:05d}", _box(6000 + 130 * i, 900, 90 + i, 50)) for i in range(40)
    ]
    return atom.Municipality("41016", 30, {p.ref: p for p in parcels})


@pytest.fixture
def mundo(monkeypatch, muni):
    monkeypatch.setattr(ev, "resolve_municipality", lambda cfg, p, m: ("41016", m))
    monkeypatch.setattr(ev, "municipality_parcels", lambda cfg, code: muni)
    monkeypatch.setattr(ev, "nga_search", lambda cfg, name, m: [])
    monkeypatch.setattr(ev, "nominatim_candidates", lambda cfg, q, limit=5: [])
    monkeypatch.setattr(ev, "cadastral_ref_details", lambda ref, cfg: None)
    return muni


VIEW = (X - 160, Y - 130, X + 300, Y + 230)  # lo que se ve en el plano
SIZE = (690, 540)


def _terrain(cfg, zone, box, size, layer=""):
    """Una «ortofoto» de un terreno inventado: árboles y caminos, siempre los mismos."""
    k = size[0] / (box[2] - box[0])
    im = Image.new("RGB", size, (150, 135, 105))
    d = ImageDraw.Draw(im)
    rnd = random.Random(7)
    for _ in range(2500):
        x, y, r = rnd.uniform(-400, 2600), rnd.uniform(-400, 500), rnd.uniform(4, 11)
        px, py = (X + x - box[0]) * k, (box[3] - Y - y) * k
        d.ellipse((px - r * k, py - r * k, px + r * k, py + r * k), fill=(60, 75, 40))
    return im


def _mark(im, box=VIEW, **style) -> bytes:
    k = im.width / (box[2] - box[0])
    pts = [((X + x - box[0]) * k, (box[3] - Y - y) * k) for x, y in ELE]
    ImageDraw.Draw(im).polygon(pts, **style)
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


def _map(muni) -> bytes:
    """Un mapa del Catastro con la finca rellena."""
    return _mark(pc.boundary_map(muni, VIEW, SIZE).convert("RGB"), fill=(255, 128, 128))


def _aerial() -> bytes:
    return _mark(_terrain(None, 30, VIEW, SIZE), fill=None, outline=(255, 0, 0), width=5)


def _save(path, data: bytes) -> str:
    path.write_bytes(data)
    return str(path)


def _locate(cfg, **kw):
    return ev.locate("Finca rústica en venta.", "Bollullos", "Sevilla", cfg, area_m2=7950, **kw)


# ── Comparar ─────────────────────────────────────────────────────────


def test_en_un_mapa_lo_dicen_las_lindes(cfg, muni, tmp_path):
    plans = ps.read_plans([_save(tmp_path / "m.png", _map(muni))], cfg)
    scenes = pc.Scenes(muni, plans, [], cfg)
    assert {GOLD, TWIN} <= set(scenes.scores[0])
    assert scenes.scores[0][GOLD] > 0.7 and scenes.levels()[TWIN] == "no"
    assert scenes.online  # con un mapa no se pide ninguna ortofoto


def test_en_una_captura_lo_dice_la_ortofoto(cfg, muni, tmp_path, monkeypatch):
    plans = ps.read_plans([_save(tmp_path / "a.png", _aerial())], cfg)
    assert pc.Scenes(muni, plans, [], cfg).levels() == {}  # sin red no suma ni resta
    monkeypatch.setattr(pc, "orthophoto", _terrain)
    levels = pc.Scenes(muni, plans, [], cfg).levels()
    assert levels[GOLD] == "si" and levels[TWIN] == "no"


def test_si_el_ign_no_contesta_no_se_insiste(cfg, muni, tmp_path, monkeypatch):
    calls = []

    def down(*args, **kw):
        calls.append(1)
        raise requests.ConnectionError("caído")

    monkeypatch.setattr(pc, "orthophoto", down)
    plans = ps.read_plans([_save(tmp_path / "a.png", _aerial())], cfg)
    scenes = pc.Scenes(muni, plans, [], cfg)
    first = len(calls)
    scenes.look([r for r in muni.parcels if r not in scenes.scores[0]])
    assert first <= 4 and len(calls) == first  # los que ya estaban en marcha, y ninguno más


def test_un_plano_que_no_encaja_con_nada_no_resta(cfg, muni, tmp_path):
    im = Image.new("RGB", SIZE, "white")  # un croquis con otras líneas
    for i in range(9):
        ImageDraw.Draw(im).line([(80 * i, 0), (690 - 60 * i, 540)], fill=(90, 90, 90), width=3)
    plans = ps.read_plans([_save(tmp_path / "c.png", _mark(im, fill=(255, 128, 128)))], cfg)
    scenes = pc.Scenes(muni, plans, [], cfg)
    assert scenes.shapes and scenes.levels() == {}  # la forma sigue contando


# ── Capturas en la galería ───────────────────────────────────────────


def _landscape() -> bytes:
    """Una foto de campo con algo de color vivo suelto y con una forma cualquiera."""
    im = _terrain(None, 30, (X + 5000, Y, X + 5460, Y + 360), SIZE)
    return _mark(im, fill=(230, 40, 30))


def test_una_captura_de_la_galeria_cuenta_si_el_entorno_la_confirma(
    cfg, muni, tmp_path, monkeypatch
):
    monkeypatch.setattr(pc, "orthophoto", _terrain)
    field = _save(tmp_path / "campo.png", _landscape())
    shot = _save(tmp_path / "captura.png", _aerial())
    found = ps.captures([field, shot], cfg)
    assert [p.src for p in found] == [field, shot]  # por la marca sola no se distinguen
    assert [p.src for p in pc.Scenes(muni, [], found, cfg).plans] == [shot]


def test_el_color_repartido_por_la_foto_no_es_una_marca(cfg, tmp_path):
    im = _terrain(None, 30, VIEW, SIZE)
    for i in range(12):
        ImageDraw.Draw(im).ellipse((50 * i, 10, 50 * i + 40, 50), fill=(230, 40, 30))
    assert ps.captures([_save(tmp_path / "f.png", _mark(im, fill=(230, 40, 30)))], cfg) == []


def test_si_el_portal_rechaza_una_foto_no_se_piden_mas(cfg, monkeypatch):
    asked = []

    def refuse(src, cfg):
        asked.append(src)
        raise requests.HTTPError("403")

    monkeypatch.setattr(ps, "load_image", refuse)
    assert ps.captures(["https://x.test/1", "https://x.test/2"], cfg) == []
    assert asked == ["https://x.test/1"]


# ── En la ficha ──────────────────────────────────────────────────────


def test_el_entorno_decide_entre_dos_fincas_de_la_misma_forma(cfg, mundo, tmp_path, monkeypatch):
    monkeypatch.setattr(pc, "orthophoto", _terrain)
    for kw in (
        {"plans": [_save(tmp_path / "m.png", _map(mundo))]},
        {"plans": [_save(tmp_path / "a.png", _aerial())]},
        {"photos": [_save(tmp_path / "g.png", _aerial())]},
    ):
        cfg["verifier"]["plan_context"] = False
        assert _locate(cfg, **kw)["status"] == "ambigua"
        cfg["verifier"]["plan_context"] = True
        res = _locate(cfg, **kw)
        top = res["ranking"][0]
        assert res["status"] == "aceptada" and top["ref"] == GOLD
        assert top["levels"]["entorno"] == "si" and any("rodea" in t for t in ev.explain(top))


def test_lo_que_acierta_por_azar_no_se_cuenta_entre_las_finalistas():
    """Son pocas y elegidas por parecidas: contarlas daría una frecuencia inventada."""
    w = ev.default_weights()
    m, u = ls.WEIGHTS_M["entorno"], ls.WEIGHTS_U["entorno"]
    assert ev._ratio("entorno", "si", {}, w) == pytest.approx(m["si"] / u["si"])
    assert sum(m.values()) == pytest.approx(1) and sum(u.values()) == pytest.approx(1)


def test_la_verificacion_pasa_la_galeria_sin_los_planos(cfg, monkeypatch):
    cfg["verifier"]["evidence"] = True
    seen = {}
    monkeypatch.setattr(ev, "locate", lambda *a, **kw: seen.update(kw) or {"status": "ambigua"})
    p = Parcel("1", "Finca", 37.0, -5.0, municipality="B", plans=["p"], images=["p", "f"])
    assert _by_evidence(p, cfg) and seen["plans"] == ["p"] and seen["photos"] == ["f"]


# ── El recorte de la mancha ──────────────────────────────────────────


def _slow_inner(mask, w, h):
    """Lo mismo que ``_inner_blob``, píxel a píxel."""

    def flood(starts, inside):
        seen, todo = set(), [p for p in starts if p in inside]
        while todo:
            p = todo.pop()
            if p not in seen:
                seen.add(p)
                x, y = p
                todo += [q for q in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)) if q in inside]
        return seen

    every = {(x, y) for x in range(w) for y in range(h)}
    edge = {(x, y) for x, y in every if x in (0, w - 1) or y in (0, h - 1)}
    filled = every - flood(edge, every - mask)
    filled -= flood(edge, filled)
    best = set()
    while filled:
        blob = flood([min(filled)], filled)
        filled -= blob
        thick = any(
            all((x + i, y + j) in blob for i in range(-2, 3) for j in range(-2, 3)) for x, y in blob
        )
        best = blob if thick and len(blob) > len(best) else best
    return best


@pytest.mark.parametrize("seed", range(6))
def test_la_mancha_es_la_misma_que_pixel_a_pixel(seed):
    rnd = random.Random(seed)
    w, h = 64 + seed, 50  # también anchos que no son múltiplos de 8
    im = Image.new("L", (w, h))
    d = ImageDraw.Draw(im)
    for _ in range(9):
        x, y, s = rnd.randrange(w), rnd.randrange(h), rnd.randrange(4, 26)
        shape = rnd.choice((d.ellipse, d.rectangle))
        shape((x, y, x + s, y + rnd.randrange(4, 26)), outline=255, fill=rnd.choice((None, 255)))
    on = {(x, y) for x in range(w) for y in range(h) if im.getpixel((x, y))}
    want, got = _slow_inner(on, w, h), ps._inner_blob(im)
    if len(want) < 60 or len(want) > 0.7 * w * h:
        assert got is None
    else:
        same = {(x, y) for x in range(w) for y in range(h) if got.getpixel((x, y))}
        assert len(same) == len(want)
