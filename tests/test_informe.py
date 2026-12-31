"""Informes: la parcela que falla sigue saliendo y el CSV no ejecuta fórmulas (sin red)."""

from __future__ import annotations

import csv
import json
import logging
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from solar_agent import cli, report
from solar_agent.models import CriterionScore, Parcel, ViabilityResult

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "webapp"))
import build_data  # noqa: E402

_CSV = """id,title,lat,lon,size_m2,price_eur,municipality,precision
uno,Finca inventada uno,37.10,-4.50,80000,90000,Antequera,exacta
dos,Finca inventada dos,37.30,-4.70,150000,120000,Mollina,aproximada
tres,Finca inventada tres,36.90,-4.90,40000,50000,Teba,exacta
"""


_NOTAS = {"uno": (82.0, "VIABLE"), "dos": (55.0, "REVISAR"), "tres": (30.0, "DESCARTAR")}


def _run(tmp_path, monkeypatch, broken: set, error: Exception | None = None) -> Path:
    """Ejecuta la CLI con tres parcelas; las de ``broken`` fallan al analizarse."""
    monkeypatch.chdir(tmp_path)
    src = tmp_path / "tres.csv"
    src.write_text(_CSV, encoding="utf-8")

    def evaluate(parcel, cfg):
        if parcel.id in broken:
            raise error or RuntimeError("el servicio de pendientes\nno contesta")
        score, verdict = _NOTAS[parcel.id]
        return ViabilityResult(
            parcel=parcel,
            criteria=[CriterionScore("Superficie", 80.0)],
            overall_score=score,
            verdict=verdict,
            potential_mw=4.0,
        )

    monkeypatch.setattr(cli, "evaluate_parcel", evaluate)
    # La verificación busca en el Catastro y vuelve a puntuar: aquí no entra.
    monkeypatch.setattr(cli, "verify_candidates", lambda results, cfg, **kw: results)
    out = tmp_path / "out"
    cli.main(["--csv", str(src), "--out-dir", str(out), "--pause", "0"])
    return out


def _json(out: Path) -> dict:
    rows = json.loads((out / "results.json").read_text(encoding="utf-8"))
    return {r["parcel"]["id"]: r for r in rows}


def _csv_rows(path: Path) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_la_parcela_que_falla_sale_en_json_csv_e_informe(tmp_path, monkeypatch, capsys, caplog):
    with caplog.at_level(logging.INFO, logger="solar_agent"):
        out = _run(tmp_path, monkeypatch, {"dos"})
    reason = "RuntimeError: el servicio de pendientes no contesta"

    rows = _json(out)
    assert set(rows) == {"uno", "dos", "tres"}
    failed = rows["dos"]
    assert failed["verdict"] == "SIN ANALIZAR"
    assert failed["error"] == reason
    # Un fallo no es un dato: ni nota, ni potencia, ni criterios.
    assert failed["overall_score"] is None
    assert failed["potential_mw"] is None and failed["criteria"] == []
    assert rows["uno"]["error"] == "" and rows["uno"]["overall_score"] > 0

    table = _csv_rows(out / "results.csv")
    assert [r["title"] for r in table][-1] == "Finca inventada dos"  # al final del ranking
    last = table[-1]
    assert (last["verdict"], last["score"], last["motivo"]) == ("SIN ANALIZAR", "", reason)
    assert last["provisional"] == "" and last["Superficie"] == ""
    assert len(table) == 3 and all(r["motivo"] == "" for r in table[:-1])

    text = capsys.readouterr().out
    assert "SIN ANALIZAR" in text and "Finca inventada dos" in text and reason in text
    assert "Total: 3" in text and "Sin analizar: 1" in text
    assert "None" not in text
    assert "1 de 3 parcelas sin analizar" in caplog.text
    assert (out / "dashboard.html").exists()


def test_si_fallan_todas_tambien_salen_y_la_orden_acaba_en_error(tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit) as exc:
        _run(tmp_path, monkeypatch, {"uno", "dos", "tres"}, error=TimeoutError())
    assert "No se pudo evaluar ninguna parcela" in str(exc.value)
    rows = _json(tmp_path / "out")
    assert len(rows) == 3
    assert {r["error"] for r in rows.values()} == {"TimeoutError"}
    assert "Total: 3" in capsys.readouterr().out


def test_sin_fallos_no_se_habla_de_parcelas_sin_analizar(tmp_path, monkeypatch, capsys, caplog):
    with caplog.at_level(logging.INFO, logger="solar_agent"):
        out = _run(tmp_path, monkeypatch, set())
    assert "sin analizar" not in (capsys.readouterr().out + caplog.text).lower()
    assert [r["motivo"] for r in _csv_rows(out / "results.csv")] == ["", "", ""]


def test_los_datos_del_mapa_se_generan_con_una_parcela_sin_analizar(tmp_path, monkeypatch, capsys):
    out = _run(tmp_path, monkeypatch, {"dos"})
    monkeypatch.setattr(build_data, "DATA", str(tmp_path))
    props = build_data.build_properties(
        [str(out / "results.json")], str(tmp_path / "properties.local.js")
    )
    failed = next(p for p in props if p["id"] == "dos")
    assert (failed["verdict"], failed["score"]) == ("SIN ANALIZAR", None)
    assert (failed["lat"], failed["lon"]) == (37.30, -4.70)
    assert any("Sin analizar" in n for n in failed["notes"])
    assert "Sin analizar: 1 de 3" in capsys.readouterr().out


def _csv_of(tmp_path, **parcel) -> dict:
    data = {"id": "x", "title": "Finca inventada", "lat": 37.0, "lon": -4.5, **parcel}
    path = tmp_path / "r.csv"
    report.write_csv([ViabilityResult(parcel=Parcel(**data), verdict="REVISAR")], str(path))
    return _csv_rows(path)[0]


@pytest.mark.parametrize("start", ["=", "+", "-", "@", "\t", "\r", "\n"])
def test_el_csv_no_ejecuta_los_textos_que_parecen_formulas(tmp_path, start):
    text = f"{start}HYPERLINK(1)"
    row = _csv_of(tmp_path, title=text, municipality=text, url=text, ref_catastral=text)
    for column in ("title", "municipality", "url", "ref_catastral"):
        assert row[column] == "'" + text


@pytest.mark.parametrize(
    "title",
    [
        "Olivar;=1+1;",  # Excel en español parte la línea por «;» y esto abre celda
        "Olivar; =1+1",
        'Olivar;"=1+1";',
        "Olivar\n@SUM(1)",
    ],
)
def test_el_csv_tampoco_abre_formulas_en_medio_de_un_texto(tmp_path, title):
    _csv_of(tmp_path, title=title)
    text = (tmp_path / "r.csv").read_text(encoding="utf-8-sig")
    # Como lo trocearía un Excel con «;» de separador.
    cells = [c.lstrip(' "') for line in text.splitlines() for c in line.split(";")]
    assert not [c for c in cells if c.startswith(("=", "+", "-", "@", "\t"))]


def test_el_csv_deja_como_estaban_los_numeros_negativos_y_los_textos_normales(tmp_path):
    title = "Finca a 3 km - regadío; 2 ha (ref=7)"
    row = _csv_of(tmp_path, title=title, lon=-4.5, lat=-0.5)
    assert (row["title"], row["lat"], row["lon"]) == (title, "-0.5", "-4.5")


def test_la_parcela_sin_analizar_no_tapa_un_analisis_bueno_anterior(tmp_path, monkeypatch):
    out = _run(tmp_path, monkeypatch, set())
    good = _json(out)["dos"]
    (out / "results.json").rename(out / "results_antes.json")
    _run(tmp_path, monkeypatch, {"dos"})  # segunda pasada: «dos» falla
    merged = build_data.load_results([str(out / "results*.json")])
    dos = next(r for r in merged if r["parcel"]["id"] == "dos")
    assert (dos["verdict"], dos["overall_score"]) == (good["verdict"], good["overall_score"])
    assert len(merged) == 3


def _results_file(path: Path, score: float | None, error: str = "", old: bool = False) -> str:
    row = {"parcel": {"id": "x"}, "overall_score": score, "error": error}
    if old:  # las salidas anteriores a este cambio no traen «error»
        del row["error"]
    path.write_text(json.dumps([row]), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize(
    "first, second, winner",
    [
        ((None, "fallo"), (70.0, ""), 70.0),
        ((70.0, ""), (None, "fallo"), 70.0),
        ((70.0, ""), (40.0, ""), 70.0),  # entre dos análisis sigue ganando el primero
        ((None, "uno"), (None, "otro"), None),
    ],
)
def test_al_juntar_resultados_un_fallo_no_tapa_un_analisis(tmp_path, first, second, winner):
    paths = [
        _results_file(tmp_path / "a.json", *first),
        _results_file(tmp_path / "b.json", *second),
    ]
    [row] = build_data.load_results(paths)
    assert row["overall_score"] == winner
    if winner is None:
        assert row["error"] == "uno"


def test_un_fallo_tampoco_tapa_un_analisis_de_una_version_anterior(tmp_path):
    paths = [
        _results_file(tmp_path / "a.json", None, "fallo"),
        _results_file(tmp_path / "b.json", 70.0, old=True),
    ]
    [row] = build_data.load_results(paths)
    assert row["overall_score"] == 70.0


def _header(tmp_path, props: list[dict]) -> str:
    """El trozo de app.js que pinta la cabecera, ejecutado con esas parcelas."""
    app = (Path(build_data.HERE) / "js" / "app.js").read_text(encoding="utf-8")
    header = app.split("Cabecera: estadísticas ───────── */")[1].split("/* ───────── Mapa")[0]
    script = tmp_path / "cabecera.js"
    script.write_text(
        "const el = {}; const document = { getElementById: () => el };\n"
        "const fmtNum = (v) => v == null ? '—' : String(Math.round(v));\n"
        f"const PROPS = {json.dumps(props)};\n{header}\nrenderStats();\n"
        "process.stdout.write(el.innerHTML);\n",
        encoding="utf-8",
    )
    return subprocess.run(
        ["node", str(script)], capture_output=True, encoding="utf-8", check=True
    ).stdout


@pytest.mark.skipif(not shutil.which("node"), reason="hace falta node")
def test_la_cabecera_del_mapa_no_cuenta_la_parcela_sin_analizar_como_un_cero(tmp_path):
    failed = {"verdict": "SIN ANALIZAR", "score": None}
    html = _header(tmp_path, [{"verdict": "VIABLE", "score": 96.5}, failed])
    assert "<b>97</b><span>score medio</span>" in html  # 96,5 redondeado, no la media con un 0
    assert "<b>2</b><span>terrenos</span>" in html
    # Sin ninguna nota no hay media: un guion, no un cero.
    assert "<b>—</b><span>score medio</span>" in _header(tmp_path, [failed])
