"""Parcelas de un municipio desde el ATOM INSPIRE del Catastro (GML simulado)."""

from __future__ import annotations

import io
import time
import zipfile
from pathlib import Path

import pytest
import requests

from solar_agent.geo import catastro_atom as atom
from solar_agent.geo.municipios import PROVINCIA


def _parcel(ref, x0, y0, x1, y1):
    ring = f"{x0} {y0} {x1} {y0} {x1} {y1} {x0} {y1} {x0} {y0}"
    area = abs((x1 - x0) * (y1 - y0))
    return f"""<member><cp:CadastralParcel gml:id="ES.SDGC.CP.{ref}">
<cp:areaValue uom="m2">{area}</cp:areaValue><cp:geometry>
<gml:MultiSurface srsName="http://www.opengis.net/def/crs/EPSG/0/25830"><gml:surfaceMember>
<gml:Surface><gml:patches><gml:PolygonPatch><gml:exterior><gml:LinearRing>
<gml:posList srsDimension="2">{ring}</gml:posList></gml:LinearRing></gml:exterior>
</gml:PolygonPatch></gml:patches></gml:Surface></gml:surfaceMember></gml:MultiSurface>
</cp:geometry><cp:referencePoint><gml:Point><gml:pos>{(x0 + x1) / 2} {(y0 + y1) / 2}</gml:pos>
</gml:Point></cp:referencePoint></cp:CadastralParcel></member>"""


X, Y = atom.to_utm(37.0, -5.0, 30)  # un punto en el huso 30
GML = (
    "<FeatureCollection>"
    + "".join(
        [
            _parcel("41016A00400056", X, Y, X + 100, Y + 50),  # la parcela
            _parcel("41016A00409006", X + 100, Y - 50, X + 110, Y + 100),  # camino al este
            _parcel("41016A00400057", X, Y + 50, X + 100, Y + 120),  # vecina al norte
            _parcel("41020A01000001", X, Y - 80, X + 100, Y),  # otro término al sur
        ]
    )
    + "</FeatureCollection>"
)


def test_lee_parcelas_huso_y_superficie():
    zone, parcels = atom.parse_gml(GML)
    assert zone == 30 and len(parcels) == 4
    assert parcels["41016A00400056"].area_m2 == 5000
    assert atom.is_public_domain("41016A00409006") and not atom.is_public_domain("41016A00400056")


def test_linderos_por_geometria():
    zone, parcels = atom.parse_gml(GML)
    muni = atom.Municipality("41016", zone, parcels)
    got = {(n["rumbo"], n["tipo"]) for n in muni.neighbours("41016A00400056")}
    assert got == {("E", "dominio_publico"), ("N", "parcela"), ("S", "otro_termino")}


def test_parcelas_cerca_de_un_punto():
    zone, parcels = atom.parse_gml(GML)
    muni = atom.Municipality("41016", zone, parcels)
    near = muni.near(37.0, -5.0, 120)
    assert near[0][0].ref in {"41016A00400056", "41020A01000001"}
    assert all(d <= 120 for _, d in near)
    assert muni.near(37.5, -5.0, 500) == []


def test_municipio_sin_provincia_exige_nombre_exacto_y_unico(cfg, monkeypatch):
    index = {"29": {"29012": {"nombre": "ALORA"}}, "14": {"14007": {"nombre": "BAENA"}},
             "23": {"23001": {"nombre": "REPETIDO"}}, "18": {"18001": {"nombre": "REPETIDO"}}}  # fmt: skip
    monkeypatch.setattr(atom, "atom_municipalities", lambda cfg, p: index.get(p, {}))
    assert atom.find_municipality(cfg, "", "Baena") == "14007"
    assert atom.find_municipality(cfg, "", "Baen") is None
    assert atom.find_municipality(cfg, "", "Repetido") is None


def test_si_el_servidor_no_contesta_no_se_insiste(cfg, monkeypatch):
    now, asked = [time.time()], []

    class Mudo:
        def get(self, url, timeout):
            asked.append(url)
            raise requests.ConnectTimeout("no contesta")

    monkeypatch.setattr(atom, "get_session", lambda cfg: Mudo())
    monkeypatch.setattr(atom.time, "time", lambda: now[0])
    assert atom.municipality_parcels(cfg, "14007") is None
    assert atom.find_municipality(cfg, "", "Baena") is None  # sin provincia: las ocho
    assert len(asked) == 1
    now[0] += atom._PAUSE_S + 1
    assert atom.atom_municipalities(cfg, "14") == {} and len(asked) == 2


def test_un_indice_con_error_no_para_los_demas(cfg, monkeypatch):
    class Resp:
        text = '<link href="https://x/29/29012-ALORA/A.ES.SDGC.CP.29012.zip"/>'

        def __init__(self, url):
            self.broken = "/14/" in url

        def raise_for_status(self):
            if self.broken:
                raise requests.HTTPError("500")

    session = type("S", (), {"get": lambda self, url, timeout: Resp(url)})()
    monkeypatch.setattr(atom, "get_session", lambda cfg: session)
    assert atom.atom_municipalities(cfg, "14") == {}
    assert atom.atom_municipalities(cfg, "29")["29012"]["nombre"] == "ALORA"


def test_codigo_de_municipio_por_nombre(cfg, monkeypatch):
    munis = {
        "41016": {"nombre": "BOLLULLOS DE LA MITACION", "url": "u1"},
        "41085": {"nombre": "LA RINCONADA", "url": "u2"},
        "21054": {"nombre": "LA PALMA DEL CONDADO", "url": "u3"},
    }
    monkeypatch.setattr(atom, "atom_municipalities", lambda cfg, prov: munis)
    assert atom.find_municipality(cfg, "Sevilla", "BOLLULLOS DE LA MITACION") == "41016"
    assert atom.find_municipality(cfg, "Sevilla", "SAN JOSE LA RINCONADA") == "41085"
    assert atom.find_municipality(cfg, "Huelva", "PALMA CDO LA") == "21054"
    assert atom.find_municipality(cfg, "Sevilla", "CARMONA") is None
    assert atom.find_municipality(cfg, "Madrid", "MADRID") is None


def test_vecinas_urbanas_no_son_otro_termino():
    gml = (
        "<FeatureCollection>"
        + _parcel("0011016VH6000N", X, Y, X + 50, Y + 50)
        + _parcel("0011017VH6000N", X + 50, Y, X + 100, Y + 50)
        + "</FeatureCollection>"
    )
    zone, parcels = atom.parse_gml(gml)
    muni = atom.Municipality("41016", zone, parcels)
    assert [(n["rumbo"], n["tipo"]) for n in muni.neighbours("0011016VH6000N")] == [
        ("E", "parcela")
    ]


def _indice_oficial(monkeypatch) -> dict[str, str]:
    """El índice ATOM con los nombres oficiales; devuelve ``{código: nombre}``."""
    index = {code: {} for code in atom.PROVINCE_CODES.values()}
    for n, (name, province) in enumerate(sorted(PROVINCIA.items())):
        prov = atom.PROVINCE_CODES[province]
        index[prov][f"{prov}{n:03d}"] = {"nombre": name, "url": "u"}
    monkeypatch.setattr(atom, "atom_municipalities", lambda cfg, p: index.get(p, {}))
    return {code: m["nombre"] for munis in index.values() for code, m in munis.items()}


@pytest.mark.parametrize(
    ("province", "written", "options"),
    [
        ("Málaga", "Villanueva", ["VILLANUEVA DE ALGAIDAS", "VILLANUEVA DE LA CONCEPCION",
                                  "VILLANUEVA DE TAPIA", "VILLANUEVA DEL ROSARIO",
                                  "VILLANUEVA DEL TRABUCO"]),
        ("Málaga", "Alhaurín", ["ALHAURIN DE LA TORRE", "ALHAURIN EL GRANDE"]),
        ("Málaga", "Cuevas", ["CUEVAS BAJAS", "CUEVAS DE SAN MARCOS", "CUEVAS DEL BECERRO"]),
        ("Granada", "Huétor", ["HUETOR DE SANTILLAN", "HUETOR TAJAR", "HUETOR VEGA"]),
        ("", "Alhama", ["ALHAMA DE ALMERIA", "ALHAMA DE GRANADA"]),
    ],
)  # fmt: skip
def test_un_nombre_con_varias_opciones_no_elige_y_las_dice(
    cfg, monkeypatch, province, written, options
):
    _indice_oficial(monkeypatch)
    code, said = atom.resolve_municipality(cfg, province, written)
    assert code is None
    assert sorted(said.split(" / ")) == options


# Anuncios de fuera de Málaga que, buscados allí, acababan en otro pueblo.
CAMBIAZOS = [
    ("Ubrique", "UBRIQUE"),  # Jubrique
    ("Cartaya", "CARTAYA"),  # Cártama
    ("Estepa", "ESTEPA"),  # Estepona
    ("Tomares", "TOMARES"),  # Comares
    ("Láchar", "LACHAR"),  # Almáchar
    ("Arenas del Rey", "ARENAS DEL REY"),  # Arenas
    ("La Victoria", "LA VICTORIA"),  # Rincón de la Victoria
    ("Campillo de Arenas", "CAMPILLO DE ARENAS"),  # Arenas
    ("El Valle", "EL VALLE"),  # Valle de Abdalajís
    ("Villanueva del Rey", "VILLANUEVA DEL REY"),  # Villanueva de Algaidas
    ("Villaluenga", "VILLALUENGA DEL ROSARIO"),  # Villanueva del Rosario
]


@pytest.mark.parametrize(("written", "oficial"), CAMBIAZOS)
def test_el_parecido_de_letras_no_cambia_de_pueblo(cfg, monkeypatch, written, oficial):
    names = _indice_oficial(monkeypatch)
    assert atom.find_municipality(cfg, "Málaga", written) is None
    assert names[atom.find_municipality(cfg, PROVINCIA[oficial], written)] == oficial


@pytest.mark.parametrize(("written", "oficial"), CAMBIAZOS[:-1])  # todos nombres enteros
def test_el_nombre_oficial_entero_gana_a_un_nucleo(cfg, monkeypatch, written, oficial):
    _indice_oficial(monkeypatch)
    monkeypatch.setattr(atom, "settlement_municipalities", lambda *a: {"Ronda"})
    assert atom.find_municipality(cfg, "Málaga", written) is None


@pytest.mark.parametrize(
    ("written", "oficial"),
    [
        ("Estación de Cártama", "CARTAMA"),
        ("Cártama, Málaga", "CARTAMA"),
        ("Rincón", "RINCON DE LA VICTORIA"),
        ("Álora", "Álora"),  # ya es el oficial: se deja como viene
        ("Vélez-Málaga", "Vélez-Málaga"),
    ],
)
def test_devuelve_el_nombre_oficial(cfg, monkeypatch, written, oficial):
    """Con el del anuncio, el nomenclátor filtra por «ESTACION» y no encuentra nada."""
    _indice_oficial(monkeypatch)
    code, town = atom.resolve_municipality(cfg, "Málaga", written)
    assert code and town == oficial


@pytest.mark.parametrize("province", ["Huelva", ""])
def test_sin_la_enye_tambien_es_el_nombre_entero(cfg, monkeypatch, province):
    names = _indice_oficial(monkeypatch)
    assert names[atom.find_municipality(cfg, province, "Calanas")] == "CALAÑAS"


def test_pinar_no_es_pinar_con_enye(cfg, monkeypatch):
    names = _indice_oficial(monkeypatch)
    assert names[atom.find_municipality(cfg, "Granada", "Pinar")] == "EL PINAR"
    assert atom.find_municipality(cfg, "", "Pinar") is None


def test_una_errata_no_se_adivina(cfg, monkeypatch):
    _indice_oficial(monkeypatch)
    assert atom.find_municipality(cfg, "Málaga", "Antequerra") is None


def _zip(text: str = GML) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("A.ES.SDGC.CP.41016.cadastralparcel.gml", text)
    return buf.getvalue()


def _servidor(monkeypatch, *contents: bytes) -> list[str]:
    """Sirve un zip en cada petición (el último se repite); devuelve lo pedido."""
    asked = []

    class Server:
        def get(self, url, timeout):
            asked.append(url)
            body = contents[min(len(asked), len(contents)) - 1]
            return type("R", (), {"content": body, "raise_for_status": lambda self: None})()

    index = {"41016": {"nombre": "BOLLULLOS DE LA MITACION", "url": "u"}}
    monkeypatch.setattr(atom, "atom_municipalities", lambda cfg, p: index)
    monkeypatch.setattr(atom, "get_session", lambda cfg: Server())
    return asked


def _saved(cfg) -> list[str]:
    return sorted(p.name for p in (Path(cfg["apis"]["cache_dir"]) / "atom").iterdir())


ROTO = _zip()[:200]  # cortado a medias
DANADO = _zip().replace(b"<cp:areaValue", b"<cp:areaXXXXX", 1)  # no cuadra el CRC
NAME = "A.ES.SDGC.CP.41016.zip"


SIN_PARCELAS = _zip().replace(b"cadastralparcel.gml", b"cadastralparcel.xml")


@pytest.mark.parametrize("broken", [ROTO, DANADO, SIN_PARCELAS], ids=["cortado", "crc", "vacio"])
def test_un_zip_roto_en_disco_se_baja_otra_vez(cfg, monkeypatch, broken):
    asked = _servidor(monkeypatch, _zip())
    atom._zip_path(cfg, "41016").write_bytes(broken)
    assert len(atom.municipality_parcels(cfg, "41016").parcels) == 4
    assert len(asked) == 1 and _saved(cfg) == [NAME]


def test_un_zip_roto_solo_se_vuelve_a_pedir_una_vez(cfg, monkeypatch):
    asked = _servidor(monkeypatch, ROTO)
    atom._zip_path(cfg, "41016").write_bytes(ROTO)
    assert atom.municipality_parcels(cfg, "41016") is None
    assert len(asked) == 1 and _saved(cfg) == []


@pytest.mark.parametrize("broken", [ROTO, DANADO, b"<html>mantenimiento</html>"])
def test_una_descarga_rota_no_se_guarda(cfg, monkeypatch, broken):
    _servidor(monkeypatch, broken)
    assert atom.municipality_parcels(cfg, "41016") is None
    assert _saved(cfg) == []


def test_un_corte_al_escribir_no_deja_un_zip_a_medias(cfg, monkeypatch):
    _servidor(monkeypatch, _zip())
    write = Path.write_bytes

    def cut(self, data):
        write(self, data[:200])
        raise OSError("disco lleno")

    monkeypatch.setattr(Path, "write_bytes", cut)
    with pytest.raises(OSError, match="disco lleno"):
        atom.municipality_parcels(cfg, "41016")
    assert _saved(cfg) == []


def test_si_otro_lo_esta_leyendo_vale_el_que_hay(cfg, monkeypatch):
    """En Windows no se puede renombrar encima de un fichero abierto."""
    _servidor(monkeypatch, _zip())

    def busy(src, dst):
        Path(dst).write_bytes(_zip())  # el que ha dejado el otro
        raise PermissionError("en uso")

    monkeypatch.setattr(atom.os, "replace", busy)
    assert len(atom.municipality_parcels(cfg, "41016").parcels) == 4
    assert _saved(cfg) == [NAME]


def test_un_nucleo_de_dos_municipios_los_dice(cfg, monkeypatch):
    _indice_oficial(monkeypatch)
    monkeypatch.setattr(atom, "settlement_municipalities", lambda *a: {"Ronda", "Mijas"})
    assert atom.resolve_municipality(cfg, "Málaga", "La Estación") == (None, "Mijas / Ronda")


# Los de la gerencia de Jerez, que el ATOM de Cádiz no trae.
GERENCIA_JEREZ = {
    "ALGAR", "ARCOS DE LA FRONTERA", "BORNOS", "ESPERA", "JEREZ DE LA FRONTERA",
    "PRADO DEL REY", "SAN JOSE DEL VALLE", "VILLAMARTIN",
}  # fmt: skip


def _indice_incompleto(monkeypatch, *, sin=(), caidas=()) -> dict[str, str]:
    """El índice oficial sin los municipios ``sin`` ni las provincias ``caidas``."""
    names = _indice_oficial(monkeypatch)
    whole = atom.atom_municipalities
    monkeypatch.setattr(
        atom,
        "atom_municipalities",
        lambda cfg, p: (
            {}
            if p in caidas
            else {c: m for c, m in whole(cfg, p).items() if m["nombre"] not in sin}
        ),
    )
    return names


@pytest.mark.parametrize("province", ["Cádiz", ""])
def test_un_municipio_que_no_esta_en_el_indice_sigue_contando(cfg, monkeypatch, province):
    _indice_incompleto(monkeypatch, sin=GERENCIA_JEREZ)
    homes = {"Jerez de la Frontera", "Medina Sidonia"}
    monkeypatch.setattr(atom, "settlement_municipalities", lambda *a: homes)
    assert atom.resolve_municipality(cfg, province, "Los Olivillos") == (
        None,
        "Jerez de la Frontera / Medina Sidonia",
    )


def test_con_un_indice_caido_no_se_elige_el_municipio_que_queda(cfg, monkeypatch):
    _indice_incompleto(monkeypatch, caidas=("29",))
    monkeypatch.setattr(atom, "settlement_municipalities", lambda *a: {"Ronda", "Baena"})
    assert atom.resolve_municipality(cfg, "", "Los Olivillos") == (None, "Baena / Ronda")


def test_la_provincia_separa_dos_nucleos_iguales(cfg, monkeypatch):
    names = _indice_incompleto(monkeypatch, sin=GERENCIA_JEREZ)
    homes = {"Jerez de la Frontera", "Ronda"}
    monkeypatch.setattr(atom, "settlement_municipalities", lambda *a: homes)
    code, town = atom.resolve_municipality(cfg, "Málaga", "Los Olivillos")
    assert (names[code], town) == ("RONDA", "Ronda")
    assert atom.resolve_municipality(cfg, "Cádiz", "Los Olivillos") == (None, "Los Olivillos")


def test_el_municipio_de_un_nucleo_se_busca_por_la_lista_oficial(cfg, monkeypatch):
    names = _indice_oficial(monkeypatch)
    monkeypatch.setattr(atom, "settlement_municipalities", lambda *a: {"Los Blázquez", ""})
    code, town = atom.resolve_municipality(cfg, "Córdoba", "Los Olivillos")
    assert (names[code], town) == ("BLAZQUEZ", "Los Blázquez")


@pytest.mark.parametrize(
    ("written", "options"),
    [
        ("Ronda / Arriate", "ARRIATE / RONDA"),
        ("Alhaurín el Grande / Coín", "ALHAURIN EL GRANDE / COIN"),
    ],
)
def test_dos_municipios_enteros_con_barra_no_se_eligen(cfg, monkeypatch, written, options):
    _indice_oficial(monkeypatch)
    assert atom.resolve_municipality(cfg, "Málaga", written) == (None, options)


@pytest.mark.parametrize("written", ["Ronda / Málaga", "Málaga / Ronda", "El Chorro / Ronda"])
def test_con_barra_la_provincia_y_el_paraje_no_son_otra_opcion(cfg, monkeypatch, written):
    names = _indice_oficial(monkeypatch)
    assert names[atom.find_municipality(cfg, "Málaga", written)] == "RONDA"


@pytest.mark.parametrize(
    ("province", "written", "town"),
    [
        # El nomenclátor se filtra por la palabra más larga: «RIOTINTO» no está en «Río-Tinto».
        ("Huelva", "La Granada de Río-Tinto", "La Granada de Río-Tinto"),
        ("Málaga", "VelezMalaga", "VELEZ MALAGA"),
    ],
)
def test_el_nombre_devuelto_sirve_para_el_nomenclator(cfg, monkeypatch, province, written, town):
    _indice_oficial(monkeypatch)
    code, said = atom.resolve_municipality(cfg, province, written)
    assert code and said == town


def test_un_byte_cambiado_en_las_cabeceras_no_deja_el_municipio_roto(cfg, monkeypatch):
    good = _zip(_parcel("41016A00400056", X, Y, X + 100, Y + 50))
    _servidor(monkeypatch, good)
    path = atom._zip_path(cfg, "41016")
    failed = {}
    # Las dos cabeceras y el directorio; a los datos ya los guarda el CRC.
    for i in [*range(good.find(b"<")), *range(good.find(b"PK\x01\x02"), len(good))]:
        for flip in (0x01, 0x80, 0xFF):
            path.write_bytes(good[:i] + bytes([good[i] ^ flip]) + good[i + 1 :])
            atom._load.cache_clear()
            try:
                if atom.municipality_parcels(cfg, "41016") is None:
                    failed[(i, flip)] = "sin parcelas"
            except Exception as e:  # noqa: BLE001
                failed[(i, flip)] = type(e).__name__
    assert not failed, f"{len(failed)} fallan, p. ej. {list(failed.items())[:5]}"


def test_un_fallo_al_leer_el_disco_no_borra_el_zip(cfg, monkeypatch):
    asked = _servidor(monkeypatch, _zip())
    atom._zip_path(cfg, "41016").write_bytes(_zip())
    atom._load.cache_clear()

    def busy(self):
        raise PermissionError("en uso")

    monkeypatch.setattr(Path, "read_bytes", busy)
    with pytest.raises(PermissionError):
        atom.municipality_parcels(cfg, "41016")
    assert asked == [] and _saved(cfg) == [NAME]


def test_el_nucleo_de_el_pinar_no_duda_con_pinar_con_enye(cfg, monkeypatch):
    names = _indice_oficial(monkeypatch)
    monkeypatch.setattr(atom, "settlement_municipalities", lambda *a: {"El Pinar"})
    code, town = atom.resolve_municipality(cfg, "Granada", "Pinos del Valle")
    assert (names.get(code), town) == ("EL PINAR", "El Pinar")


def test_los_municipios_de_la_gerencia_de_jerez(cfg, monkeypatch):
    """Ocho municipios de Cádiz están en otro índice, con códigos que empiezan por 53."""
    index = {
        "11": {"11014": {"nombre": "CONIL DE LA FRONTERA", "url": ""}},
        "53": {"53006": {"nombre": "ARCOS DE LA FRONTERA", "url": ""}},
    }
    asked = []
    monkeypatch.setattr(
        atom, "atom_municipalities", lambda cfg, p: asked.append(p) or index.get(p, {})
    )
    assert atom.find_municipality(cfg, "Cádiz", "Conil de la Frontera") == "11014"
    assert asked == ["11"]  # el segundo índice, solo si hace falta
    assert atom.find_municipality(cfg, "Cádiz", "Arcos de la Frontera") == "53006"
    assert atom.find_municipality(cfg, "", "Arcos de la Frontera") == "53006"
    assert atom.find_municipality(cfg, "Málaga", "Arcos de la Frontera") is None
