"""Un lindero no es la finca, y el verbo «ha» no es una superficie (textos inventados)."""

from __future__ import annotations

import pytest

from solar_agent.geo.geolocate import parse_cadastral_refs
from solar_agent.textparse import (
    areas_from_text,
    neighbours_from_text,
    polygon_parcel_from_text,
    refs_from_text,
    surface_m2_from_text,
)


def _pairs(text: str) -> list[str]:
    return [f"{pol}/{par}" for pol, par, _ in polygon_parcel_from_text(text)]


@pytest.mark.parametrize(
    "text",
    [
        "Linda al norte con la parcela 12 del polígono 4",
        "LINDA POR EL SUR CON LA PARCELA DOCE DEL POLIGONO CUATRO",
        "Linda: norte, camino; sur, parcela 12 del polígono 4; este, parcela 13 del polígono 4",
        "Linderos: norte, camino; sur, parcelas 12 y 13 del polígono 4",
        "Límites: norte, camino; sur, parcelas 12 y 13 del polígono 4",
        "Lindando a poniente con la parcela 12 del polígono 4",
        "Finca lindante con la parcela 12 del polígono 4",
        "Colinda con la parcela 12 del polígono 4",
        "Finca colindante con la parcela 12 del polígono 4",
        "Parcelas colindantes con la parcela 12 del polígono 4",
        "Colindantes: parcela 12 del polígono 4 y camino",
        "Limita al este con la parcela 12 del polígono 4",
        "Confronta con la parcela 12 del polígono 4",
        "Olivar contiguo a la parcela 12 del polígono 4",
        "Olivar, al norte con camino y al sur con las parcelas 12 y 13 del polígono 4",
        "Olivar, al norte con camino y al sur con parcelas 12 y 13 del polígono 4",
        "Linda con DEHESA 4 PARCELA 12",
        "La finca lindaba con la parcela 12 del polígono 4",
        "Fincas colindantes: Norte, parcela 12 del polígono 4",
        # El polígono va delante del lindero y la parcela, dentro.
        "Polígono 4, linda con la parcela 12",
        # Varias frases seguidas.
        "Linda al norte con camino. Al sur con la parcela 12 del polígono 4. Por el este, "
        "parcela 13 del polígono 4. Y al oeste, la parcela 14 del polígono 4.",
        "LINDA: NORTE, CAMINO. SUR, PARCELA 12 DEL POLIGONO 4. ESTE, PARCELA 13 DEL POLIGONO 4.",
    ],
)
def test_una_parcela_dada_como_lindero_no_es_la_finca(text):
    assert _pairs(text) == []


@pytest.mark.parametrize(
    "side",
    [
        "Norte,", "Sur:", "Al norte,", "Por el sur,", "En el oeste,", "Hacia el levante,",
        "1º Norte,", "1º. Norte:", "2) Poniente,", "a) Mediodía,", "- Saliente,", "NORTE",
        "Norte, sur y este,", "Este y oeste,", "Norte y por el este,", "Sur Diego Ruiz,",
        "Al norte queda Juan Ruiz,", "Al este Juan Ruiz,",
        "Este,", "Este:", "ESTE", "Este con", "Este la", "Este queda la", "Este finca de Juan,",
        "Este [PERSONA],",
        "1.º Norte,", "1.ª Norte:", "1.º- Al sur,", "Primero: Norte,", "SEGUNDO.- SUR,", "iv) Norte,",
        "(ii) Al sur,", "IV. Norte,", "Dos) Oeste,", "Nº 1: Norte,",
    ],
)  # fmt: skip
def test_la_frase_que_empieza_por_rumbo_es_un_lindero(side):
    assert _pairs(f"{side} parcela 12 del polígono 4") == []
    assert _pairs(f"Linda con camino. {side} parcela 12 del polígono 4") == []
    assert _pairs(f"Linda con camino\n{side} parcela 12 del polígono 4") == []


@pytest.mark.parametrize(
    "text",
    [
        "Es la parcela 5 del polígono 4. Linda al norte con la parcela 12 del polígono 4.",
        "Linda: norte, parcela 12 del polígono 4; sur, camino. Es la parcela 5 del polígono 4.",
        "Polígono 4 parcela 5, linda al norte con la parcela 12",
        "Parcela 5 del polígono 4, que linda al sur con la parcela 12 del polígono 4",
        "Linda con la parcela B. Olivar, polígono 4 parcela 5",
        "Linda con las parcelas A y B. Olivar, polígono 4 parcela 5",
        "Linderos: norte, camino; sur, arroyo. Polígono 4 parcela 5",
        "Linda con parcelas urbanas. Polígono 4 parcela 5.",
        "Linda con la carretera\nPolígono 4 parcela 5",
        "linda con la carretera\r\nparcela 5 del polígono 4",
        "Linda con la parcela 12\nPolígono 4 parcela 5",
        "¡Linda con el pueblo! Polígono 4 parcela 5",
        "Linda con el río... Polígono 4 parcela 5",
        "Linda con el camino.Polígono 4 parcela 5",
        "Linda con la carretera, a 300 m., polígono 4 parcela 5",
        # Un rumbo que no es lindero.
        "Al norte de Antequera, polígono 4 parcela 5",
        "Al norte y al este del pueblo, polígono 4 parcela 5",
        "Orientación: Sur, polígono 4 parcela 5",
        "Orientación:\nSur, polígono 4 parcela 5",
        "Olivar en Antequera, al norte, polígono 4 parcela 5",
        "Almazara orientada al sur con parcela de 7 ha, polígono 4 parcela 5",
        "Orientación: Sur, con parcela 5 del polígono 4",
        "Casa con orientación sur, con parcela de 3.000 m2, polígono 4 parcela 5",
        "Finca situada al norte con parcela 5 del polígono 4",
        "Primera calidad, polígono 4 parcela 5",
        # «Linda» también es bonita.
        "Linda finca rústica en venta, polígono 4 parcela 5",
        "Finca La Linda, polígono 4 parcela 5",
    ],
)
def test_la_cita_de_la_finca_se_sigue_leyendo(text):
    assert _pairs(text) == ["4/5"]


@pytest.mark.parametrize(
    "text",
    [
        "Este terreno mide 3 ha, polígono 4 parcela 5",
        "Este terreno produce aceite, polígono 4 parcela 5",
        "Este olivar, polígono 4 parcela 5",
        "ESTE ALMENDRAL ESTA EN EL POLIGONO 4 PARCELA 5",
    ],
)
def test_este_delante_de_un_sustantivo_senala_la_finca(text):
    assert _pairs(text) == ["4/5"]
    assert _pairs(f"Linda: norte, camino; sur, arroyo. {text}") == ["4/5"]


@pytest.mark.parametrize(
    "neighbour",
    [
        "D. Juan Ruiz", "Dª. Ana Ruiz", "D.ª Ana Ruiz", "Dña. Ana Ruiz", "Dn. Juan Ruiz",
        "el Sr. Ruiz", "la Sra. Ruiz", "Hnos. Ruiz", "Hros. Ruiz", "Hdros. Ruiz", "Vda. Ruiz",
        "J. Ruiz", "J.M. Ruiz", "Juan R. Gil", "finca D. Juan Ruiz", "la Ctra. N-340", "la Ctra. N 340", "la ctra. A-92",
        "el Ayto. de Antequera", "la finca núm. 3 de Juan", "la Ctra. Nacional 340",
        "parcela 11, J. Ruiz", "parcela 11 A. Ruiz", "parcela 11 M. Ruiz", "finca 3, J. Ruiz",
        "parcelas 11 y 13, J. Ruiz", "parcela 11 y J. Ruiz", "parcela A, J. Ruiz", "J. B. Gómez",
        "camino y M. L. Gómez", "finca de J. B. Ruiz", "parcela nº 11, M. A. Gómez", "D. M. A. Gómez",
        "Mª. Ruiz", "Ana Mª. Ruiz", "Fco. Ruiz", "Juan Fco. Ruiz", "J.M.A. Huerta", "parcela 11 M. Huerta",
    ],
)  # fmt: skip
def test_estos_puntos_no_acaban_la_frase(neighbour):
    text = f"Linda con {neighbour}, parcela 12 del polígono 4"
    assert _pairs(text) == []
    if "ayto" not in text.lower():  # «AYTO. DE…», en mayúsculas, sí parece otra frase
        assert _pairs(text.upper()) == []


@pytest.mark.parametrize(
    "neighbour",
    [
        "el Ayto.", "la parcela D.", "la finca C.", "el lote A.", "la zona B.", "el sector B.", "el BBVA.",
        "la carretera a 300 m.", "Olivares Ruiz S.L.", "Olivares Ruiz S.A.",
        "Olivares Ruiz S.C.A.", "Hermanos Ruiz C.B.", "Olivares Ruiz, S. L.", "Agraria 2000, S.L.",
        "Olivares Ruiz S.A.T.", "un camino, 300 m.", "la parcela 11 B.", "las fincas A, B y C.",
        "la zona A, B y C.", "la calle Real 5 B.",
    ],
)  # fmt: skip
def test_estos_puntos_si_acaban_la_frase(neighbour):
    text = f"Linda con {neighbour} Olivar, polígono 4 parcela 5"
    assert _pairs(text) == ["4/5"]
    assert _pairs(text.upper()) == ["4/5"]


@pytest.mark.parametrize(
    "company",
    [
        "Aceites del Sur, S.A.", "Aceites del Sur S. A.", "Olivares del Norte, S. L.", "Inversiones Levante, S.L.",
        "Agraria del Poniente, S.C.A.", "Promociones Costa Este S.L.", "Grupo Costa-Sur, S.L.",
        "Rumbo al Sur, S.L.", "Campo y Sur, S.L.", "Finca 2000, S.L.", "la mercantil Finca 5, S.L.",
        "Inmobiliaria Parcela 7, S.L.", "Juan Ruiz (S.L.).", "Agrícola J.R. S.L.", "Olivares Ruiz, S.R.L.",
        "E.N.D.E.S.A.", "la C.H.G.", "R.E.N.F.E.", "la parcela 11 B.", "la finca 3 B.",
    ],
)  # fmt: skip
@pytest.mark.parametrize(
    "plot",
    [
        "Polígono 4 parcela 5", "Es la parcela 5 del polígono 4", "Se vende polígono 4 parcela 5",
        "Este olivar está en el polígono 4 parcela 5", "Tiene pozo, polígono 4 parcela 5",
        "La finca es la parcela 5 del polígono 4",
    ],
)  # fmt: skip
def test_la_frase_que_sigue_a_una_sociedad_o_a_una_letra_es_de_la_finca(company, plot):
    text = f"Linda: norte, camino; sur, {company} {plot}"
    assert _pairs(text) == ["4/5"]
    assert _pairs(text.upper()) == ["4/5"]


@pytest.mark.parametrize(
    "company", ["Aceites del Sur, S.A.", "Inversiones Levante, S.L.", "Promociones Costa Este S.L."]
)
def test_un_rumbo_dentro_del_nombre_de_la_sociedad_no_abre_un_lindero(company):
    text = f"Linda con {company} Vallado y con buen acceso, polígono 4 parcela 5"
    assert _pairs(text) == ["4/5"]
    assert _pairs(text.upper()) == ["4/5"]


@pytest.mark.parametrize(
    "neighbour",
    [
        "Olivares Ruiz, S.L.,", "Aceites del Sur, S.A.,", "Olivares Ruiz, S.L.;", "un olivar (Olivares Ruiz, S.L.),",
        "la C.H.G.,",
    ],
)  # fmt: skip
def test_una_sigla_seguida_de_coma_no_acaba_la_frase(neighbour):
    text = f"Linda con {neighbour} parcela 12 del polígono 4"
    assert _pairs(text) == []
    assert _pairs(text.upper()) == []


@pytest.mark.parametrize(
    "side", ["; sur,", " y sur,", ". Sur:", "; al sur", "; a poniente,", "; lindero sur,", "\nSur,"]
)
@pytest.mark.parametrize("owner", ["M. A. Gómez", "J.L. Gómez", "J. B. Huerta", "J.M.A. Ruiz"])
def test_tras_el_rumbo_del_lindero_las_iniciales_son_de_una_persona(side, owner):
    text = f"Linda: norte, camino{side} {owner}, parcela 12 del polígono 4"
    assert _pairs(text) == []
    assert _pairs(text.upper()) == []


@pytest.mark.parametrize(
    "owner",
    ["parcela 11, J. Ruiz", "finca 3, J. Ruiz", "parcela 11 A. Ruiz", "J. B. Ruiz", "M. A. Gómez"],
)
def test_el_titular_con_iniciales_no_corta_la_lista_de_linderos(owner):
    text = f"Linda: Norte, {owner}; sur, parcela 12 del polígono 4"
    assert _pairs(text) == []
    assert _pairs(text.upper()) == []
    assert _pairs(f"{text}. Es la parcela 5 del polígono 4") == ["4/5"]


def test_los_dos_puntos_al_final_del_renglon_abren_una_lista_hasta_la_linea_en_blanco():
    neighbours = "Linda con:\n- Parcela 12 del polígono 4.\n- Camino. Polígono 4, parcela 13"
    assert _pairs(neighbours) == []
    assert _pairs(f"{neighbours}\n\nPolígono 4 parcela 5") == ["4/5"]
    assert _pairs("Linda con camino\nDatos catastrales:\nPolígono 4 parcela 5") == ["4/5"]


def test_varias_parcelas_en_venta_que_lindan_entre_si():
    for text in (
        "Dos parcelas colindantes, polígono 4 parcelas 5 y 6",
        "Olivares (no colindantes) en parcelas 5 y 6 del polígono 4",
        "Orientación: Sur, con parcelas 5 y 6 del polígono 4",
    ):
        assert _pairs(text) == ["4/5", "4/6"]


@pytest.mark.parametrize(
    "text",
    [
        "En 1998 ha cambiado de dueño",
        "En 2008 ha pasado a ser regadío",
        "En 2008 ha plantado olivos",
        "En 2010 ha vuelto a cultivarse",
        "La parcela 5 ha sido segregada",
        "La parcela 5 ha vallado su linde",
        "La finca 4 ha mejorado mucho",
        "La A-45 ha urbanizado la zona",
        "El vecino nº 2 ha cercado su olivar",
        "El vecino número 2 ha cercado su olivar",
        "De los herederos, uno ha muerto",
        "En 2019 ha de ser inscrita",
    ],
)
def test_el_verbo_ha_no_es_superficie(text):
    assert surface_m2_from_text(text) is None


@pytest.mark.parametrize(
    ("text", "ha"),
    [
        ("Finca de 4 ha", 4),
        ("Superficie: 4,5 Ha.", 4.5),
        ("4 has de olivar", 4),
        ("Superficie de la finca 25 ha, con cortijo de 200 m2", 25),
        ("Se vende la finca 12 ha de regadío", 12),
        ("La parcela 5 ha en venta", 5),
        ("Terreno de 4 ha vallado y con pozo", 4),
        ("Olivar de 10 ha dividido en dos bancales, con casa de 120 m2", 10),
        ("Terreno de 10 ha clasificado como no urbanizable, con casa de 120 m2", 10),
        ("Olivar de 6 ha localizado en Ronda, con caseta de 30 m2", 6),
        ("4 ha plantadas de almendros", 4),
        ("4 ha prado y monte", 4),
        ("4 ha. Vallado", 4),
        ("En 2008 ha de monte", 2008),
        ("En 1998 ha cambiado de dueño. Tiene 4 ha.", 4),
    ],
)
def test_las_hectareas_se_siguen_leyendo(text, ha):
    assert surface_m2_from_text(text) == pytest.approx(ha * 10_000)


# ── Sociedades, carreteras y «linda» como adjetivo ───────────────────

ROADS = [
    "la Ctra. A 92", "la Ctra. A-92", "la Ctra. A92", "la Ctra. N-IV", "la Ctra. N IV", "la N IV",
    "la Ctra. A-92N", "la Ctra. A-92M", "la Ctra. N-340a", "la Ctra. CA-P-2011", "la Ctra. MA-9001",
    "la Ctra. MA 9001", "la Ctra. A 92, km 5", "la Ctra. A 92 Km. 5", "la Ctra. Nacional N-340",
    "la Ctra. Nacional IV",
]  # fmt: skip
COMPANIES = [
    "S.L.", "S.A.", "S.C.", "C.B.", "S.L.U.", "S.A.U.", "S.A.T.", "S.C.A.", "S.L.L.", "S.L.P.",
    "S.R.L.", "S. Coop.", "S. Coop. And.", "S. L.", "S. L. U.", "S. A. T.",
]  # fmt: skip


@pytest.mark.parametrize("road", ROADS)
def test_un_codigo_de_carretera_no_corta_el_lindero(road):
    for text in (
        f"Linda con {road}, parcela 12 del polígono 4",
        f"Linda: norte, {road} y al sur con la parcela 12 del polígono 4",
    ):
        assert _pairs(text) == []
        assert _pairs(text.upper()) == []
    text = f"Linda con {road}. Olivar, polígono 4 parcela 5"
    assert _pairs(text) == ["4/5"]
    assert _pairs(text.upper()) == ["4/5"]


@pytest.mark.parametrize(
    "distance",
    ["A 300 m del pueblo", "A 5 km de Ronda", "A 1,5 km", "A 1.500 metros", "A 10 minutos"],
)
def test_una_distancia_no_es_una_carretera(distance):
    text = f"Linda con la carretera. {distance}, polígono 4 parcela 5"
    assert _pairs(text) == ["4/5"]
    assert _pairs(text.upper()) == ["4/5"]


@pytest.mark.parametrize("company", COMPANIES)
@pytest.mark.parametrize(
    "rest", [" y al sur con la", ", la", "; sur,", " (", " - ", "), "]
)  # fmt: skip
def test_la_sigla_de_una_sociedad_no_corta_el_lindero(company, rest):
    text = f"Linda al norte con Olivares Ruiz, {company}{rest} parcela 12 del polígono 4"
    assert _pairs(text) == []
    assert _pairs(text.upper()) == []


@pytest.mark.parametrize("company", COMPANIES)
def test_tras_una_sociedad_la_mayuscula_empieza_otra_frase(company):
    for text in (
        f"Linda con Olivares Ruiz, {company} Olivar, polígono 4 parcela 5",
        f"Linda con Olivares Ruiz, {company}\nPolígono 4 parcela 5",
    ):
        assert _pairs(text) == ["4/5"]
        assert _pairs(text.upper()) == ["4/5"]


def test_un_tramo_en_mayusculas_no_es_una_carretera():
    text = "Polígono 4 parcelas 94 a 97"
    assert _pairs(text) == []
    assert _pairs(text.upper()) == []


@pytest.mark.parametrize(
    "text",
    [
        "Finca con linda vista, polígono 4 parcela 5",
        "Finca con lindas vistas, polígono 4 parcela 5",
        "Linda parcela, polígono 4 parcela 5",
        "Linda parcela de 3 ha, polígono 4 parcela 5",
        "Linda casa en el campo, polígono 4 parcela 5",
        "Linda propiedad, polígono 4 parcela 5",
        "Olivar sin linderos, polígono 4 parcela 5",
        "Olivar sin linderos definidos, polígono 4 parcela 5",
        "Olivar sin lindes, polígono 4 parcela 5",
        "Olivar con linderos sin definir, polígono 4 parcela 5",
        "Este polígono 4 parcela 5 es de regadío",
    ],
)
def test_no_todo_linda_es_un_lindero(text):
    assert _pairs(text) == ["4/5"]
    assert _pairs(text.upper()) == ["4/5"]


@pytest.mark.parametrize(
    "text",
    [
        "Linda parcela 12 del polígono 4",
        "Linda parcela nº 12 del polígono 4",
        "Linda parcela doce del polígono cuatro",
        "Linda finca con la parcela 12 del polígono 4",
        "Finca con linda vista que linda con la parcela 12 del polígono 4",
    ],
)
def test_linda_con_numero_o_con_con_si_es_un_lindero(text):
    assert _pairs(text) == []
    assert _pairs(text.upper()) == []


# ── Otras fórmulas de vecindad, y superficies y referencias del vecino ─


@pytest.mark.parametrize(
    "text",
    [
        "N: parcela 12 del polígono 4; S: camino; E: arroyo",
        "Olivar. N.- camino; S.- parcela 12 del polígono 4",
        "N: camino.\nS: parcela 12 del polígono 4",
        "Frente, camino; derecha entrando, parcela 12 del polígono 4; fondo, río",
        "Frente: camino; fondo: parcela 12 del polígono 4",
    ],
)
def test_otras_formas_de_dar_los_linderos(text):
    assert _pairs(text) == [] and neighbours_from_text(text) == [("4", "12")]
    assert _pairs(f"Polígono 4 parcela 5. {text}") == ["4/5"]


@pytest.mark.parametrize(
    "said",
    [
        "junto a", "limítrofe con", "vecina de", "pegada a", "frente a", "cerca de", "con acceso por",
        "con entrada por", "con pozo situado en", "con servidumbre de paso sobre", "se segrega de",
    ],
)  # fmt: skip
def test_la_parcela_que_solo_situa_la_finca_no_es_la_finca(said):
    text = f"Olivar {said} la parcela 12 del polígono 4"
    assert _pairs(text) == [] and neighbours_from_text(text) == []  # tampoco es un lindero seguro
    assert _pairs(f"Parcela 5 del polígono 4, {text}, con luz") == ["4/5"]


@pytest.mark.parametrize(
    "text",
    [
        "Antiguo polígono 9 parcela 12, hoy polígono 4 parcela 5",
        "Antes parcela 12 del polígono 9, ahora parcela 5 del polígono 4",
        "Coordenadas N: 37.02, O: 4.56, polígono 4 parcela 5",
        "50 m de frente y 100 de fondo, polígono 4 parcela 5",
        "Junto a la carretera A-92, parcela 5 del polígono 4",
        "Acceso a la parcela 5 del polígono 4 por camino",
        "Procedente de la parcela 5 del polígono 4",  # el Catastro puede no haberla dividido aún
    ],
)
def test_estas_formulas_no_quitan_la_cita_de_la_finca(text):
    assert _pairs(text) == ["4/5"]


@pytest.mark.parametrize(
    ("text", "m2"),
    [
        ("Olivar. Linda al norte con finca de 180.688 m2", None),
        ("Olivar de 30.512 m2 pegado a la finca de 50.500 m2", 30_512),
        ("Procede de una finca de 50 ha. La parcela en venta tiene 2 ha", 20_000),
        ("Finca matriz: 50 ha. Finca en venta: 2 ha", 20_000),
        ("Resto de la finca de 50 ha. Superficie: 2 ha", 20_000),
        ("Olivar procedente de la finca La Loma con una superficie de 2 ha", 20_000),
        ("Superficie resto de treinta mil doscientos metros cuadrados", 30_200),
    ],
)
def test_la_superficie_del_vecino_o_de_la_matriz_no_es_la_de_la_finca(text, m2):
    assert surface_m2_from_text(text) == m2
    assert areas_from_text(text) == ([m2] if m2 else [])


@pytest.mark.parametrize("read", [refs_from_text, parse_cadastral_refs])
def test_la_referencia_del_vecino_no_es_la_de_la_finca(read):
    assert read("Linda al norte con la finca 14021A00500012.") == []
    assert read("Olivar junto a la parcela 14021A00500012.") == []
    assert read("Ref. 14021A00500013. Linda con la 14021A00500012.") == ["14021A00500013"]
