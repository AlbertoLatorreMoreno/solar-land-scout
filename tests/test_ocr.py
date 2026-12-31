"""La referencia impresa en las fotos: filtro, lectura, letras de control y peso en la ficha."""

from __future__ import annotations

import io
import random
import shutil
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import pytest
import requests
from test_evidence import GOLD, _locate, _muni, mundo  # noqa: F401  (``mundo`` es una fixture)

from solar_agent import evidence as ev
from solar_agent import verification as ver
from solar_agent.geo import ocr
from solar_agent.geo import plan_shape as ps
from solar_agent.geo.ocr import Printed
from solar_agent.models import Parcel

Image = pytest.importorskip("PIL.Image")
ImageDraw = pytest.importorskip("PIL.ImageDraw")
ImageFont = pytest.importorskip("PIL.ImageFont")

FULL = "29012A015000090000UI"  # control real
REF = FULL[:14]


# ── Letras de control ────────────────────────────────────────────────


@pytest.mark.parametrize("ref", [FULL, "9872023VH5797S0001WX"])  # rústica, y urbana con letras
def test_letras_de_control(ref):
    assert ocr.control_letters(ref) == ref[18:]


def test_una_cifra_cambiada_siempre_descuadra():
    for i, c in enumerate(FULL[:18]):
        for other in "0123456789":
            if c.isdigit() and other != c:
                bad = FULL[:i] + other + FULL[i + 1 : 18]
                assert ocr.control_letters(bad) != FULL[18:], bad


# ── Del texto a la referencia ────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "refs", "weak"),
    [
        (f"Referencia catastral: {FULL}", [REF], []),
        ("catastral; O9012A0I500009 0000UI,", [], []),  # la O es un 2: ni corregida cuadra
        ("catastral: 29O124015000090000U1.", [REF], []),  # O→0, 4→A y 1→I por su sitio
        ("Ref. SIGPAC 29012A01500009MR", [], []),  # 16 caracteres y no cuadra
        (f"Ref. SIGPAC {REF}{ocr.control_letters(REF + '0000')}", [REF], []),
        (f"catastral: {FULL}\nPoligono 15 Parceia 8", [REF], []),  # manda la comprobada
        ("catastral: 29012A015000080000UI", [], []),  # mal leída: ni siquiera como pista
        ("PARCELA CATASTRAL 29012A01500009 5", [], [REF]),
        ("Parcela 29012A0 1500009", [], [REF]),
        ("Potigono 15 Parceta 9 Tipo:", [], ["01500009"]),
        ("Ref. Catastral Pol 20 Par 149\nRef. Catastral Pol 20 Par 210", [], ["02000149", "02000210"]),
        ("Polígono 7 Parcels 4D", [], []),  # «4D» no se adivina
        ("Polígono 7 Paraje 12", [], []),
        ("SE VENDE 600 123 456", [], []),
    ],
)  # fmt: skip
def test_lo_que_se_saca_de_una_foto(text, refs, weak):
    assert ocr.parse(text) == Printed(tuple(refs), tuple(weak))


# ── De las fotos al texto ────────────────────────────────────────────


def _jpeg(im) -> bytes:
    out = io.BytesIO()
    im.save(out, "JPEG")
    return out.getvalue()


def _paper(tone=(255, 255, 255)) -> bytes:
    im = Image.new("RGB", (640, 480), tone)
    ImageDraw.Draw(im).rectangle((0, 380, 640, 480), fill=(120, 90, 40))  # la mesa
    return _jpeg(im)


def _field() -> bytes:
    rnd = random.Random(1)
    im = Image.new("RGB", (64, 48))
    im.putdata([(rnd.randint(60, 160), rnd.randint(90, 170), 40) for _ in range(64 * 48)])
    return _jpeg(im.resize((640, 480)))


@pytest.fixture
def photos(cfg, tmp_path, monkeypatch):
    """Un campo, un certificado y otro en sombra; apunta cuántas veces se usa Tesseract."""
    cfg["geolocate"]["enable_ocr"] = True
    state = {"read": 0, "text": f"Referencia catastral: {FULL}", "photos": []}

    def fake(data, exe, lang):
        state["read"] += 1
        return state["text"]

    monkeypatch.setattr(ocr, "find_tesseract", lambda cfg: "tesseract")
    monkeypatch.setattr(ocr, "_tesseract", fake)
    for name, data in (("a", _field()), ("b", _paper()), ("c", _paper((190, 192, 200)))):
        (tmp_path / f"{name}.jpg").write_bytes(data)
        state["photos"].append(str(tmp_path / f"{name}.jpg"))
    return state


def test_solo_se_leen_los_papeles_y_una_vez(cfg, photos):
    assert ocr.printed_refs(photos["photos"], cfg) == Printed(refs=(REF,))
    assert photos["read"] == 2  # el del paisaje, no; el papel en sombra, sí
    assert ocr.printed_refs(photos["photos"], cfg).refs == (REF,) and photos["read"] == 2


def test_hay_un_tope_de_lecturas(cfg, photos, monkeypatch):
    monkeypatch.setattr(ocr, "MAX_READS", 1)
    ocr.printed_refs(photos["photos"], cfg)
    assert photos["read"] == 1


def test_apagado_no_lee(cfg, photos):
    cfg["geolocate"]["enable_ocr"] = False
    assert ocr.printed_refs(photos["photos"], cfg) == Printed() and not photos["read"]


def test_si_falta_tesseract_avisa_una_vez(cfg, tmp_path, monkeypatch, caplog):
    cfg["geolocate"]["enable_ocr"] = True
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(ocr, "_TYPICAL", ())
    ocr._warned.clear()
    for _ in range(3):
        assert ocr.printed_refs(["una.jpg"], cfg) == Printed()
    assert [r.levelname for r in caplog.records] == ["WARNING"]
    assert "Tesseract" in caplog.text and "enable_ocr" in caplog.text


def test_dos_fotos_que_fallan_a_la_vez_avisan_una_vez(monkeypatch):
    seen = []

    def slow(message):
        seen.append(message)
        time.sleep(0.05)

    monkeypatch.setattr(ocr.log, "warning", slow)
    with ThreadPoolExecutor(4) as ex:
        list(ex.map(ocr._warn_once, ["No se ha podido leer una foto inventada."] * 4))
    assert len(seen) == 1


def test_si_tesseract_falla_avisa_y_no_lo_guarda(cfg, photos, monkeypatch, caplog):
    good = ocr._tesseract

    def broken(data, exe, lang):
        raise OSError("Error opening data file eng.traineddata")

    ocr._warned.clear()
    monkeypatch.setattr(ocr, "_tesseract", broken)
    assert ocr.printed_refs(photos["photos"], cfg) == Printed()
    assert caplog.text.count("eng.traineddata") == 1
    monkeypatch.setattr(ocr, "_tesseract", good)
    assert ocr.printed_refs(photos["photos"], cfg).refs == (REF,)


def test_ni_se_baja_dos_veces_ni_se_insiste(cfg, monkeypatch):
    asked, now = [], [1000.0]

    def download(src, cfg):
        asked.append(src)
        if "no" in src:
            raise requests.HTTPError("403")
        return b"x", "jpeg"

    monkeypatch.setattr(ps, "_download", download)
    monkeypatch.setattr(ps, "_ASKED", type(ps._ASKED)())
    monkeypatch.setattr(ps.time, "time", lambda: now[0])
    for _ in range(2):
        assert ps.load_image("https://x.test/si", cfg) == (b"x", "jpeg")
        with pytest.raises(requests.HTTPError):
            ps.load_image("https://x.test/no", cfg)
    assert asked == ["https://x.test/si", "https://x.test/no"]
    now[0] += ps.RETRY_S + 1
    with pytest.raises(requests.HTTPError):
        ps.load_image("https://x.test/no", cfg)
    assert len(asked) == 3
    for i in range(ps.KEEP + 5):
        ps.load_image(f"https://x.test/{i}", cfg)
    assert len(ps._ASKED) == ps.KEEP


def test_al_primer_rechazo_no_se_leen_mas_fotos(cfg, photos, monkeypatch):
    asked = []

    def refuse(src, cfg):
        asked.append(src)
        raise requests.HTTPError("403")

    monkeypatch.setattr(ocr, "load_image", refuse)
    assert ocr.printed_refs(["https://x.test/1", "https://x.test/2"], cfg) == Printed()
    assert asked == ["https://x.test/1"]


@pytest.mark.skipif(not ocr.find_tesseract({}), reason="sin Tesseract")
def test_lee_un_certificado_de_verdad(cfg, tmp_path):
    cfg["geolocate"]["enable_ocr"] = True
    im = Image.new("RGB", (640, 480), "white")
    font = ImageFont.load_default(12)
    ImageDraw.Draw(im).text((60, 80), f"Referencia catastral: {FULL}", fill="black", font=font)
    im.save(tmp_path / "c.png")
    assert ocr.printed_refs([str(tmp_path / "c.png")], cfg).refs == (REF,)


# ── En la ficha ──────────────────────────────────────────────────────

TWIN, SMALL = "41016A00400099", "41016A00400105"  # misma superficie que la buena; 15 áreas
AD = "Finca rústica de 50 áreas en Los Pozuelos."


@pytest.fixture
def seen(mundo, monkeypatch):  # noqa: F811
    """Dos parcelas iguales de grandes: solo la foto dice cuál es."""
    mundo.update(muni=_muni(twin=True), anchors=[])
    state = {"printed": Printed(), "images": None}

    def fake(images, cfg):
        state["images"] = images
        return state["printed"]

    monkeypatch.setattr(ev, "printed_refs", fake)
    return state


def test_la_referencia_de_una_foto_decide(cfg, seen):
    assert _locate(AD, cfg)["status"] == "ambigua"
    seen["printed"] = Printed(refs=(TWIN,))
    res = _locate(AD, cfg, plans=["p"], photos=["f"])
    top = res["ranking"][0]
    assert res["status"] == "aceptada" and top["ref"] == TWIN and top["direct"] == "impresa"
    assert seen["images"] == ["p", "f"] and "una foto del anuncio" in ev.explain(top)[0]


def test_la_de_una_vecina_no_pasa_si_la_superficie_no_cuadra(cfg, seen):
    seen["printed"] = Printed(refs=(SMALL,))
    assert _locate(AD, cfg)["status"] == "ambigua"


def test_lo_que_solo_dice_una_foto_necesita_el_apoyo_del_anuncio():
    """La finca de al lado comparte el paraje: la distinguen lo que mide y dónde está."""

    def status(direct, rare=200, **levels):  # ``rare``: cuántas del municipio dan lo mismo
        c = ev.Candidate("A", 1_000.0, direct=direct, levels={"paraje": "dentro", **levels})
        counts = {f: Counter({lv: rare, "otro": 5_000 - rare}) for f, lv in c.levels.items()}
        return ev.decide(ev.Dossier("ok", [c], zone=5_000, zone_counts=counts))["status"]

    far = {"superficie": ">50%", "zona": "<=1000"}  # cerca, pero mide otra cosa
    assert status("impresa", **far) == status("debil", **far) == "ambigua"
    assert status("explicita", **far) == "aceptada"  # si lo dice el texto, sí
    assert status("impresa", superficie="<=25%") == "aceptada"
    assert status("impresa", superficie=">50%", punto="dentro") == "aceptada"  # una de varias
    assert status("impresa") == "ambigua"  # el anuncio no da ni superficie ni punto
    # Un paraje con pocas parcelas tampoco basta si la finca mide otra cosa o no se sabe.
    assert status("", rare=5, **far) == status("impresa", rare=5, **far) == "ambigua"
    assert status("", rare=5) == status("", rare=5, superficie="<=50%") == "ambigua"
    # Lo que ya se aceptaba sin la foto se sigue aceptando con ella.
    same = {"superficie": "<=10%"}
    assert status("", rare=5, **same) == status("impresa", rare=5, **same) == "aceptada"


def test_la_de_otro_municipio_no_cuenta(cfg, seen):
    before = _locate(AD, cfg)
    seen["printed"] = Printed(refs=("29012A00400056",), weak=())
    assert _locate(AD, cfg) == before


def test_sin_letras_de_control_pesa_menos(cfg, seen):
    seen["printed"] = Printed(refs=(GOLD,))
    sure = _locate(AD, cfg)["ranking"][0]
    seen["printed"] = Printed(weak=("00400056",))
    weak = _locate(AD, cfg)["ranking"][0]
    assert weak["ref"] == sure["ref"] == GOLD and weak["direct"] == "debil"
    assert weak["p"] < sure["p"]
    # Si hay una comprobada, la dudosa no cuenta: suele ser la misma, mal leída.
    seen["printed"] = Printed(refs=(GOLD,), weak=("00400099",))
    assert _locate(AD, cfg)["ranking"][0] == sure


def test_si_el_texto_cita_su_parcela_no_se_miran_las_fotos(cfg, seen):
    seen["printed"] = Printed(refs=(TWIN,))
    res = _locate("Polígono 4, parcela 56, de 50 áreas.", cfg, photos=["f"])
    assert res["status"] == "aceptada" and res["ranking"][0]["ref"] == GOLD
    assert seen["images"] is None


def test_lo_leido_no_cambia_las_pistas_que_se_pasan(cfg, seen):
    seen["printed"] = Printed(refs=(TWIN,))
    hints = ev.Hints(refs=["41016A00400100"])
    _locate(AD, cfg, hints=hints)
    assert hints.refs == ["41016A00400100"]


def test_la_cascada_no_da_por_buena_la_de_una_foto(cfg):
    p = Parcel("1", "Finca", 37.0, -5.0, municipality="B", images=["f"], plans=["p"])
    assert ver._cascade(p, cfg) is None
