"""Un lindero no es la finca, y el verbo «ha» no es una superficie (textos inventados)."""

from __future__ import annotations

import pytest

from solar_agent.textparse import polygon_parcel_from_text, surface_m2_from_text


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
        "parcelas 11 y 13, J. Ruiz", "parcela 11 y J. Ruiz", "parcela A, J. Ruiz", "S. A. Gómez",
        "camino y S. L. Gómez", "finca de C. B. Ruiz", "parcela nº 11, S. A. Gómez", "D. S. A. Gómez",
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
        "Inmobiliaria Parcela 7, S.L.", "Juan Ruiz (S.L.)", "Agrícola J.R. S.L.", "Olivares Ruiz, S.R.L.",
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
@pytest.mark.parametrize("owner", ["S. A. Gómez", "S.L. Gómez", "C. B. Huerta", "J.M.A. Ruiz"])
def test_tras_el_rumbo_del_lindero_las_iniciales_son_de_una_persona(side, owner):
    text = f"Linda: norte, camino{side} {owner}, parcela 12 del polígono 4"
    assert _pairs(text) == []
    assert _pairs(text.upper()) == []


@pytest.mark.parametrize(
    "owner",
    ["parcela 11, J. Ruiz", "finca 3, J. Ruiz", "parcela 11 A. Ruiz", "C. B. Ruiz", "S. A. Gómez"],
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
