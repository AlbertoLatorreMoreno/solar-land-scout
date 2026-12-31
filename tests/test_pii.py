"""Anonimización de descripciones registrales (NIF, titulares, colindantes)."""

from __future__ import annotations

import random
import time

import pytest

from solar_agent.pii import contains_pii, redact

# Con el formato del BOE; las personas, el N.I.F. y el número de finca son inventados.
BOE_TEXT = (
    "FINCA DE BAENA Nº: 12345 RUSTICA: Olivar al sitio de TALEGON, que mide una hectárea, "
    "treinta y seis áreas, setenta y una centiáreas. Linda: norte, MANUEL PRADOS Y TOMAS "
    "RIVAS; sur, JULIAN MORA; este, TOMAS RIVAS; oeste, ARROYO. REFERENCIA CATASTRAL: "
    "No se acredita. TITULARIDADES Nombre: JUAN Apellidos: LOPEZ BAENA N.I.F.: 12.345.678-Z "
    "Titular de: 100% PLENO DOMINIO"
)


def test_quita_nif_titulares_y_colindantes():
    out = redact(BOE_TEXT)
    for leaked in ("12.345.678-Z", "JUAN", "LOPEZ BAENA", "MANUEL", "RIVAS", "JULIAN MORA"):
        assert leaked not in out
    assert not contains_pii(out)


def test_conserva_lo_util_para_localizar():
    out = redact(BOE_TEXT)
    for kept in ("TALEGON", "treinta y seis áreas", "oeste, ARROYO", "12345", "100% PLENO DOMINIO"):
        assert kept in out


def test_linderos_geograficos_y_propietarios():
    out = redact(
        "Linda al norte con finca de JUAN PEREZ LOPEZ, al sur con camino de Benamargosa, "
        "al este con parcela 244 y al oeste con Dña. María Ruiz. Ref. 29094A00800243."
    )
    assert "JUAN PEREZ" not in out and "María Ruiz" not in out
    assert "camino de Benamargosa" in out and "parcela 244" in out
    assert "29094A00800243" in out  # la referencia catastral no es un dato personal


def test_linderos_en_mayusculas_sin_puntuacion():
    # Los textos del BOE en mayúsculas suelen omitir la coma antes de cada
    # dirección: «…GARCIA LOPEZ SUR, FINCA DE…». Nombres inventados.
    out = redact(
        "RUSTICA: SUERTE DE TIERRA POBLADA DE OLIVOS, AL SITIO DE LOS POZUELOS. SUPERFICIE: "
        "49 AREAS. LINDA: NORTE, FINCA DE PEDRO GARCIA LOPEZ SUR, FINCA DE ANA RUIZ MARTIN "
        "ESTE, CARRETERA DE SEVILLA A BOLLULLOS OESTE, CAMINO DE LOS POZUELOS."
    )
    for leaked in ("PEDRO", "GARCIA", "ANA RUIZ", "MARTIN"):
        assert leaked not in out
    for kept in (
        "ESTE, CARRETERA DE SEVILLA A BOLLULLOS",
        "OESTE, CAMINO DE LOS POZUELOS",
        "AL SITIO DE LOS POZUELOS",
        "49 AREAS",
    ):
        assert kept in out


def test_don_en_mayusculas_corta_en_la_direccion():
    out = redact(
        "LINDA: AL NORTE, CON TIERRAS DEL CORTIJO DE LOS ALMENDRILLOS AL SUR, CON SUERTE DE "
        "DON LUIS PRIETO AL ESTE, CON EL CAMINO DE LOS PALACIOS Y AL OESTE, CON DON JOSE "
        "MARIA SOTO."
    )
    for leaked in ("LUIS", "PRIETO", "JOSE", "SOTO"):
        assert leaked not in out
    assert "CORTIJO DE LOS ALMENDRILLOS" in out
    assert "AL ESTE, CON EL CAMINO DE LOS PALACIOS" in out


def test_otra_de_y_limite_de_termino():
    out = redact(
        "LINDA: NORTE, CON FINCA DE DON JUAN VEGA ROMERO SUR, CON LA JUNTA DE LOS TERMINOS "
        "DE CHICLANA Y PUERTO REAL ESTE, FINCA DE LUIS BLANCO Y OESTE, OTRA DE PEDRO BLANCO."
    )
    for leaked in ("JUAN", "VEGA", "ROMERO", "LUIS", "PEDRO", "BLANCO"):
        assert leaked not in out
    assert "JUNTA DE LOS TERMINOS DE CHICLANA Y PUERTO REAL" in out


def test_linderos_separados_por_puntos_y_sin_linda():
    out = redact(
        "RUSTICA. NORTE, CAMINO DE LAS CUMBRES. ESTE, CAMINO DE CASTILLEJA. OESTE, FINCA DE "
        "JOSE GOMEZ HERRERA, SEPARADA POR EL ARROYO DE CASTILLEJA. Inscrita al tomo 10."
    )
    assert "JOSE" not in out and "HERRERA" not in out
    assert "CAMINO DE LAS CUMBRES" in out and "ARROYO DE CASTILLEJA" in out
    assert "Inscrita al tomo 10" in out


def test_don_seguido_de_minuscula():
    out = redact("Linda: izquierda, con Don pedro Gil Mora y la calle Parras.")
    assert "pedro" not in out and "Gil Mora" not in out


def test_finca_de_en_minusculas_no_es_un_nombre():
    out = redact("Linda: norte, finca de regadío; sur, camino del Pozo.")
    assert "finca de regadío" in out and "camino del Pozo" in out


def test_telefono_email_y_nie():
    out = redact("Contacto 612 345 678, ana@example.com, NIE X1234567L")
    assert "612" not in out and "example.com" not in out and "X1234567L" not in out


def test_texto_vacio():
    assert redact("") == ""
    assert redact(None) == ""


@pytest.mark.parametrize(
    "phone",
    [
        "655 12 34 56",
        "952 12 34 56",
        "95 212 34 56",
        "655.12.34.56",
        "655-12-34-56",
        "95.212.34.56",
        "95-212-34-56",
        "952 123 456",
        "952123456",
        "952 123456",
        "95 2123456",
        "655 - 12 - 34 - 56",
        "+34 655 12 34 56",
        "+34 95 212 34 56",
        "+34-655-123-456",
        "+34.655.12.34.56",
        "+34655123456",
        "(+34) 655 12 34 56",
        "0034 655 12 34 56",
        "(952) 12 34 56",
    ],
)
def test_telefonos_en_sus_formatos(phone):
    text = f"Finca de olivar. Informes: {phone}. Agua propia."
    assert contains_pii(text)
    assert redact(text) == "Finca de olivar. Informes: [TELEFONO]. Agua propia."


def test_varios_telefonos_seguidos():
    out = redact("Tlf 655123456,952123456 / 95 212 34 56-655 12 34 56")
    assert out == "Tlf [TELEFONO],[TELEFONO] / [TELEFONO]-[TELEFONO]"


@pytest.mark.parametrize(
    "nif",
    [
        "12345678z",
        "12.345.678-z",
        "12345678-z",
        "1234567l",
        "x1234567l",
        "y-1234567-x",
        "X1234567l",
        "X 1234567l",
        "b12345674",
        "DNI 12345678 z",
        "N.I.F.: 12.345.678 - z",
        "NIE x 1234567 l",
    ],
)
def test_nif_y_nie_en_minuscula(nif):
    text = f"El vendedor aporta {nif} en la visita."
    assert contains_pii(text)
    out = redact(text)
    assert "[NIF]" in out and "345" not in out and "en la visita" in out


@pytest.mark.parametrize(
    ("text", "leaked"),
    [
        ("Inscrita a favor de JUAN PÉREZ GARCÍA.", ["JUAN", "PÉREZ", "GARCÍA"]),
        ("Propiedad de María López Ruiz.", ["María", "López", "Ruiz"]),
        ("Preguntar por Carmen Ruiz.", ["Carmen", "Ruiz"]),
        ("PREGUNTAR POR CARMEN RUIZ", ["CARMEN", "RUIZ"]),
        ("Interesados contactar con Antonio Moreno Gil", ["Antonio", "Moreno", "Gil"]),
        ("Ponerse en contacto con Lucía Ortega.", ["Lucía", "Ortega"]),
        ("Persona de contacto: Pablo Serrano", ["Pablo", "Serrano"]),
        ("Contacto:Rosa Campos, tardes.", ["Rosa", "Campos"]),
        ("Llamar a Manuel.", ["Manuel"]),
        ("Preguntar por el Sr. Requena.", ["Requena"]),
        ("Pertenece a Elena Vidal Soto.", ["Elena", "Vidal", "Soto"]),
        ("La titular Elena Vidal Soto vende.", ["Elena", "Vidal", "Soto"]),
        ("Titular registral: Elena Vidal Soto.", ["Elena", "Vidal", "Soto"]),
        ("Inscrita a nombre de Carmen de la Torre Luque.", ["Carmen", "Torre", "Luque"]),
        ("A favor de Juan Pérez y María López Ruiz.", ["Juan", "Pérez", "María", "Ruiz"]),
        ("A favor de Juan Pérez y de María López Ruiz.", ["Juan", "María", "López", "Ruiz"]),
        ("A favor de Don Juan Pérez y María López Ruiz.", ["Juan", "María", "Ruiz"]),
        ("A favor de Juan Pérez, María López y Ana Gil.", ["Juan", "María", "Ana", "Gil"]),
        ("Propiedad de Ana Pérez-Lozano.", ["Ana", "Pérez", "Lozano"]),
        ("A favor de los esposos Luis Mora y Eva Sanz.", ["Luis", "Mora", "Eva", "Sanz"]),
        ("Preguntar por Mª Carmen J. Ruiz.", ["Carmen", "Ruiz"]),
    ],
)
def test_nombres_sin_don_ni_titular(text, leaked):
    assert contains_pii(text)
    out = redact(text)
    assert "[PERSONA]" in out
    for word in leaked:
        assert word not in out


@pytest.mark.parametrize(
    "text",
    [
        "Referencia catastral 29094A008002430000XX, polígono 8, parcela 243.",
        "Ref. 29 094 A 900 00612 0000 XX y 9872023VH5797S0001WX.",
        "Superficie 12.500 m2 (1,25 ha), 67-52-31 en secano.",
        "Precio 650.000 € negociables. Antes 1.250.000 a convenir, desde 900000 y 1500000 e IVA.",
        "Valor 1.655.123.456 en 1998.",
        "Superficie total 1500000m y 1.234.567 m² de monte.",
        "Subasta del 24-12-2026 al 13/01/2027, expediente 612/2026.",
        "Coordenadas 36.912345678, -4.712345678.",
        "Se vende en el paraje Cortijo de Juan Pérez, junto al Llano de María López.",
        "Linda: norte, cortijo de Juan Pérez; sur, camino de Antonio Moreno.",
        "Propiedad de olivos centenarios. Propiedad de Gran Valor.",
        "PROPIEDAD DE SECANO. PARTICULAR PROPIETARIO VENDE URGENTE.",
        "TITULAR DE PLENO DOMINIO. LLAMAR A PARTIR DE LAS 18 HORAS.",
        "EN CONTACTO CON LA NATURALEZA. PREGUNTAR POR EL PRECIO.",
        "Contactar con Inmobiliaria Los Olivos o preguntar por la finca.",
        "Servidumbre a favor de la finca colindante y de la Confederación Hidrográfica.",
        "La parcela pertenece a Ronda.",
        "Entre 650.000-700.000 € o de 600 000 - 750 000; superficie 700.000-900.000 m2.",
        "Se venden las parcelas 612-613-614 y las parcelas 701 702 703.",
        "La finca pertenece a Alhaurín de la Torre, perteneciente a Villanueva del Trabuco.",
        "Finca del Registro de la Propiedad de Alhama de Granada.",
        "REGISTRO DE LA PROPIEDAD DE ANTEQUERA. Registro dela Propiedad de Archidona.",
        "TITULAR DE LA NUDA PROPIEDAD. PERTENECIENTE A LA COMARCA DE GUADALTEBA.",
    ],
)
def test_no_tapa_de_mas(text):
    assert redact(text) == text
    assert not contains_pii(text)


def test_contains_pii_detecta_lo_que_redact_tapa():
    texts = [
        BOE_TEXT,
        "Titular: Juan Gil. Contacto: Ana Ruiz 655 12 34 56 ana@example.com 12345678z",
        "Titular:",
        "Linda: norte, Mengano; sur, finca de PEDRO SOL; este, Fulano y Zutano.",
        "Una finca muy linda y tranquila, ideal.",
        "Linda con Mengano.Linda Zutano",
        "Titular: Sol Nombre: ",
        "Titular:ZNombre: ",
        "Propiedad de Don Juan de la Cruz y Doña Ana. Preguntar por Eva.",
    ]
    for text in texts:
        assert contains_pii(text)
        assert not contains_pii(redact(text))
        assert redact(redact(text)) == redact(text)


def test_hermanos_enumerados_y_lo_que_les_sigue():
    out = redact("ADJUDICADAS A LUIS GIL Y HERMANOS SANZ MORA Y LAS SOCIEDADES DE ÉSTOS.")
    assert "GIL" not in out and "SANZ" not in out and "MORA" not in out
    assert "Y LAS SOCIEDADES DE ÉSTOS" in out


def test_el_pueblo_tras_la_coma_no_es_otra_persona():
    out = redact("Propiedad de Juan Gil, Villanueva de Algaidas, Alhaurín de la Torre.")
    assert out == "Propiedad de [PERSONA], Villanueva de Algaidas, Alhaurín de la Torre."


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        (
            "Preguntar por Carmen\nParaje Los Llanos\nPolígono 8, parcela 243",
            "\nParaje Los Llanos\nPolígono 8, parcela 243",
        ),
        ("Preguntar por Carmen Ruiz\nLos Llanos", "\nLos Llanos"),
        ("A favor de Juan Pérez\r\nLos Llanos", "\r\nLos Llanos"),
        ("PROPIEDAD DE JUAN PEREZ PARAJE LOS LLANOS", " PARAJE LOS LLANOS"),
        ("PROPIEDAD DE JUAN PEREZ PAGO DE LOS LLANOS", " PAGO DE LOS LLANOS"),
        ("PROPIEDAD DE JUAN PEREZ PARTIDO LOS LLANOS", " PARTIDO LOS LLANOS"),
        ("PROPIEDAD DE JUAN PEREZ SITA EN LOS LLANOS", " SITA EN LOS LLANOS"),
        ("Propiedad de Juan Pérez Paraje Los Llanos", " Paraje Los Llanos"),
        ("PROPIEDAD DE JUAN PEREZ PJE. LOS LLANOS", " PJE. LOS LLANOS"),
        ("PROPIEDAD DE JUAN PEREZ POLIGONO 8 PARCELA 243", " POLIGONO 8 PARCELA 243"),
        ("PROPIEDAD DE JUAN PEREZ POL. 8 PARC. 243", " POL. 8 PARC. 243"),
        ("PROPIEDAD DE JUAN PEREZ POL 8 PARCELAS 243 Y 244", " POL 8 PARCELAS 243 Y 244"),
        ("PROPIEDAD DE JUAN PEREZ REF. 29094A008002430000XX", " REF. 29094A008002430000XX"),
        ("Don Juan Pérez\nParaje Los Llanos", "\nParaje Los Llanos"),
    ],
)
def test_tras_el_nombre_el_paraje_se_conserva(text, kept):
    out = redact(text)
    assert "[PERSONA]" in out and out.endswith("[PERSONA]" + kept)


@pytest.mark.parametrize(
    "text",
    [
        "Contacto\nParaje Los Llanos, polígono 8",
        "Contacto\nAntequera (Málaga)",
        "Anunciante\nVillanueva de Algaidas",
        "Vendedor\nLos Llanos",
        "Finca en contacto con Embalse del Guadalhorce.",
        "Parcela en contacto con Villanueva de Algaidas.",
        "FINCA EN CONTACTO CON PANTANO DE IZNAJAR.",
        "Preguntar por Paraje Los Llanos.",
    ],
)
def test_frase_de_contacto_sin_persona(text):
    assert redact(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "Contacto:\nRosa Campos",
        "Inscrita a favor de\nRosa Campos",
        "Preguntar por\nRosa Campos",
        "Contacto\nSr. Rosa Campos",
        "Ponerse en contacto con Rosa Campos",
        "Póngase en contacto con Rosa Campos",
        "Contacto\nDon Luis Gil y Rosa Campos",
        "Ponte en contacto con Rosa Campos",
    ],
)
def test_nombre_tras_salto_de_linea_o_en_contacto(text):
    out = redact(text)
    assert "Rosa" not in out and "Campos" not in out


@pytest.mark.parametrize(
    "amount",
    [
        "1.250.000e",
        "1250000e",
        "1.250.000h",
        "12.500.000e",
        "12.000.000m",
        "950.000e",
        "1500000m",
    ],
)
def test_cifra_redonda_con_unidad_no_es_nif(amount):
    text = f"Precio {amount} negociables."
    assert redact(text) == text


@pytest.mark.parametrize("nif", ["1234570e", "12345686e", "12.345.682-h", "1234576m"])
def test_nif_en_minuscula_con_letra_de_unidad(nif):
    assert redact(f"Aporta {nif} hoy.") == "Aporta [NIF] hoy."


@pytest.mark.parametrize(
    "text",
    [
        "DNI nº 12345678 z",
        "con dni número 12345678 z",
        "DNI n.º 12345678 z",
        "D.N.I. núm. 12.345.678 - z",
        "NIF numero: 12345678 z",
        "NIE N° x 1234567 l",
    ],
)
def test_nif_tras_la_palabra_numero(text):
    assert contains_pii(text)
    out = redact(text)
    assert out.endswith("[NIF]") and "345" not in out


@pytest.mark.parametrize(
    "text",
    [
        "Se venden las parcelas 612-13-14-15.",
        "Polígonos 612-13-14-15.",
    ],
)
def test_listas_de_parcelas_no_son_telefonos(text):
    assert redact(text) == text


# Lo que se conservaba por las palabras de alrededor se tapa desde que se decidió no mirarlas.
@pytest.mark.parametrize(
    ("text", "out"),
    [
        ("Expediente 712-24-12-26.", "Expediente [TELEFONO]."),
        ("Expte. nº: 712-24-12-26.", "Expte. nº: [TELEFONO]."),
        ("Expediente número 712-24-12-26.", "Expediente número [TELEFONO]."),
        ("Cabida 12345678h.", "Cabida [NIF]."),
        ("Superficie 12000000m.", "Superficie [NIF]."),
        ("Tasada en 655.123.456 pesetas.", "Tasada en [TELEFONO] pesetas."),
        ("Parcela 92 0004001 del polígono 110.", "Parcela [TELEFONO] del polígono 110."),
    ],
)
def test_se_tapa_diga_lo_que_diga_al_lado(text, out):
    assert redact(text) == out


@pytest.mark.parametrize(
    "text",
    [
        "Vendo parcela 655 12 34 56",
        "Vendo parcela. 655-12-34-56",
        "Ref. 655 12 34 56",
        "Expediente aparte, +34-655-12-34-56",
        "Tlf 952 12-34-56",
    ],
)
def test_telefono_junto_a_parcela_o_referencia(text):
    assert "[TELEFONO]" in redact(text)


@pytest.mark.parametrize(
    ("text", "leaked"),
    [
        ("En favor de Juan Pérez García.", ["Juan", "García"]),
        ("La propiedad es de María López Ruiz.", ["María", "López", "Ruiz"]),
        ("A favor de PÉREZ GARCÍA, JUAN.", ["PÉREZ", "GARCÍA", "JUAN"]),
        ("A FAVOR DE PEREZ GARCIA, MARIA JOSE, CON DNI.", ["PEREZ", "MARIA", "JOSE"]),
        ("A favor de Pérez García, Juan y López Ruiz, Ana.", ["Juan", "López", "Ana"]),
        ("A favor de Pérez García, María de los Ángeles.", ["Pérez", "María", "Ángeles"]),
        ("Persona de contacto\nCarmen Ruiz", ["Carmen", "Ruiz"]),
        ("A favor de Juan Pérez García y su esposa María Ruiz.", ["Juan", "María", "Ruiz"]),
        ("A favor de Juan Pérez y su marido, Luis Mora.", ["Juan", "Luis", "Mora"]),
        ("A favor de Juan Pérez, casado con María Ruiz.", ["Juan", "María", "Ruiz"]),
        ("A favor de Juan Pérez, Antonio Moreno y Ana Gil.", ["Juan", "Antonio", "Moreno", "Gil"]),
        ("Propiedad de Luis Mora, y su hija Eva Mora.", ["Luis", "Mora", "Eva"]),
        ("Preguntar por Pol Serrano.", ["Pol", "Serrano"]),
    ],
)
def test_mas_formas_de_nombrar(text, leaked):
    out = redact(text)
    for word in leaked:
        assert word not in out
    assert not contains_pii(out)


@pytest.mark.parametrize(
    "tail",
    [
        ", Antequera.",
        ", San Juan del Puerto.",
        ", Santiago de Compostela.",
        ", Santiago de la Espada.",
        ", Villanueva de Algaidas.",
        ", Los Llanos.",
        " y su finca Los Llanos.",
    ],
)
def test_tras_dos_apellidos_un_lugar_no_es_el_nombre_de_pila(tail):
    assert redact("A FAVOR DE PEREZ GARCIA" + tail) == "A FAVOR DE [PERSONA]" + tail


@pytest.mark.parametrize(
    "text",
    [
        "Venta de parcelas 655123456",
        "Se venden parcelas 952123456",
        "Se venden parcelas 655 123 456",
        "Se venden parcelas 655.123.456",
        "Se venden parcelas 655-123-456",
        "Se venden parcelas 655 12 34 56",
        "Se venden parcelas 655-12-34-56",
        "Se venden parcelas 952 123456",
        "Se venden parcelas\n655123456",
        "Se venden las parcelas\n655 123 456",
        "Se venden las parcelas 655123456",
        "Polígono 8, parcelas 655123456",
        "Polígono 8, parcelas\n655 123 456",
        "Polígono 8, parcela 243, 655 123 456",
        "Polígono 8, parcela 243 - 655 12 34 56",
        "Polígono 8, parcela 612 655 123 456",
        "Vendo parcela 952 12-34-56",
        "Parcelas en polígono industrial, parcelas 655 123 456",
        # En singular no hay lista separada por espacios.
        "Polígono 8, parcela 655 12 34 56",
        "Polígono 8, parcela 655 12-34-56",
        "Se venden parcelas. Pol. 8 parc. 655 123 456",
        "Vendo parcela 612 655 123 456",
    ],
)
def test_telefono_detras_de_parcelas(text):
    assert contains_pii(text)
    out = redact(text)
    assert out.endswith("[TELEFONO]") and "456" not in out and "34" not in out


@pytest.mark.parametrize(
    "text",
    [
        "Polígono 8, parcelas 612 - 613 - 614",
        "Polígono 8, parcelas 612–613–614",
        "Polígono 8, parcelas 612–13–14–15",
        "Polígono 8, parcelas 612 - 13 - 14 - 15",
        "Polígono 8, parcelas 612 13 14 15",
        "Polígono 8, parcela 612-13-14-15",
        "Pol. 8 parc. 612-13-14-15",
        "Polígono 8\nParcelas 612-613-614",
        "Polígono nº 8, parcelas: 612-613-614-615-616-617.",
        "Parcelas 88 y 612-13-14-15",
        "Parcelas 88, 90 y 612-613-614.",
        "Parcelas 612 - 613 - 614 del polígono 8",
        "Polígono 8, parcelas números 612-613-614",
        "Polígono 8, parcelas n.º 612-613-614",
    ],
)
def test_listas_de_parcelas_con_cualquier_guion(text):
    assert redact(text) == text.replace("–", "-")  # el guion largo sale normalizado
    assert not contains_pii(text)


@pytest.mark.parametrize(
    "text",
    [
        "Superficie 1.234.567m de monte",
        "Superficie de 1234567m",
        "Precio: 1.250.500e",
        "Cabida total de 12.345.678h",
    ],
)
def test_superficie_o_precio_con_unidad_pegada(text):
    assert redact(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "PROPIEDAD DE RIEGO",
        "GRAN PROPIEDAD DE CAMPO EN ANTEQUERA",
        "PREGUNTAR POR CONDICIONES",
        "CONTACTAR CON PROPIETARIO",
        "Vendedor Motivado",
        "PROPIEDAD PRIVADA DE CAZA",
        "TRATO CON DUEÑO ABSTENERSE AGENCIAS",
        "DUEÑO DIRECTAMENTE",
    ],
)
def test_palabras_corrientes_en_mayusculas(text):
    assert redact(text) == text


@pytest.mark.parametrize(
    ("text", "leaked"),
    [
        ("Propiedad de María del Campo.", ["María", "Campo"]),
        ("Propiedad de Ana Riego.", ["Ana", "Riego"]),
        ("Dueño: Juan Pérez", ["Juan", "Pérez"]),
        ("El dueño es Juan Pérez.", ["Juan", "Pérez"]),
        ("Su titular es Juan Pérez.", ["Juan", "Pérez"]),
        ("Propiedad privada de Juan Pérez.", ["Juan", "Pérez"]),
        ('A favor de "Juan Pérez".', ["Juan", "Pérez"]),
        ("A favor de «Juan Pérez».", ["Juan", "Pérez"]),
        ("Pertenece a María del Carmen Ruiz.", ["María", "Carmen", "Ruiz"]),
        ("El titular es\nJuan Pérez", ["Juan", "Pérez"]),
        ("A favor de Campo Ruiz, Juan.", ["Campo", "Ruiz", "Juan"]),
        ("A favor de Campo, Juan.", ["Campo", "Juan"]),
    ],
)
def test_otras_frases_de_propiedad(text, leaked):
    assert contains_pii(text)
    out = redact(text)
    for word in leaked:
        assert word not in out
    assert not contains_pii(out)


@pytest.mark.parametrize(
    "text",
    [
        "Propiedad privada de secano.",
        "El dueño vende. Dueño directo.",
        "El titular es la Junta de Andalucía.",
        "Pertenece a Santiago de Compostela.",
    ],
)
def test_otras_frases_sin_persona(text):
    assert redact(text) == text


@pytest.mark.parametrize("phone", ["655·12·34·56", "655/123456", "952/12 34 56"])
def test_telefonos_con_punto_medio_o_barra(phone):
    assert redact(f"Informes: {phone}.") == "Informes: [TELEFONO]."


# Lo decidido tras el primer intento: nueve cifras son un teléfono con cualquier agrupación y
# separador, diga lo que diga el texto de alrededor. Números inventados.


@pytest.mark.parametrize(
    "text",
    [
        "Se venden las parcelas 655 12 34 56",
        "Las parcelas 952 123 456",
        "Polígono 8, parcelas 95 212 34 56",
        "Polígono 8 (parcelas) 655-12-34-56",
        "Expediente 712-24-12-26",
        "Parcela 612 12-05-30",
        "Parcela 92 0004001",
        "Tasada en 655.123.456",
        "Informes: 6 55 12 34 56",
        "Informes: 65512 3456",
        "Informes: 655 1 2 3 4 5 6",
        "Informes: 655/12/34/56",
        "Informes: 655_123_456",
        "Informes: 655 . 123 . 456",
        "Informes: 655 123\n456",
        "Informes: +34 (952) 12 34 56",
        "Informes: (95) 212 34 56",
        "Informes: 0034655123456",
        "Informes: +34 612 613 614",
        "Parcelas 612-613-615",
        "Parcelas 612-13-14-16",
        "Parcelas 614-613-612",
    ],
)
def test_nueve_cifras_son_un_telefono(text):
    assert contains_pii(text)
    out = redact(text)
    assert out.endswith("[TELEFONO]") and not contains_pii(out)
    assert not any(c.isdigit() for c in out.split("[TELEFONO]")[0][-4:])


@pytest.mark.parametrize(
    "dash", ["\u2010", "\u2011", "\u2012", "\u2013", "\u2014", "\u2015", "\u2212"]
)
def test_telefono_con_otros_guiones_y_espacio_duro(dash):
    assert redact(f"Informes: 655{dash}12{dash}34{dash}56.") == "Informes: [TELEFONO]."
    assert redact("Informes: +34\u00a0655\u00a012\u00a034\u00a056.") == "Informes: [TELEFONO]."


def test_dos_telefonos_y_el_dato_que_les_sigue():
    assert redact("655 12 34 56 952 12 34 56") == "[TELEFONO] [TELEFONO]"
    assert redact("Tlf 655 123 456.24 horas") == "Tlf [TELEFONO].24 horas"
    assert redact("Tlf 655 - 123 - 456 10-14 h") == "Tlf [TELEFONO] 10-14 h"
    assert redact("Parcela 243 - 655 12 34 56") == "Parcela 243 - [TELEFONO]"
    assert redact("Parcelas 612-613-614 655 12 34 56") == "Parcelas 612-613-614 [TELEFONO]"


@pytest.mark.parametrize(
    "text",
    [
        "Polígono 8 (parcelas 612-13-14-15)",
        "Parcelas 612-13-14-15, polígono 8",
        "Parcelas 701 702 703, polígono 8",
        "701 702 703",
        "Teléfono 612-613-614",
        "Parcelas 612-13-14-15-16-17",
        "Parcelas 697-98-99-700",
        "Parcelas 612/613/614",
        "Parcelas 612, 615 y 620",
    ],
)
def test_numeros_seguidos_son_una_lista(text):
    assert redact(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "Subasta el 9/01/2027 12:00.",
        "Visitas el 8-12-2026 18 h.",
        "Firmado el 6.07.2026 13:00.",
        "Polígono 8, parcela 612. 125 000 m2.",
        "Precio 650 500 - 750 500 €.",
        "Entre 650.000-700.000 2 parcelas.",
        "Precio 1.655.123.456 en 1998.",
        "Ref. 29 094 A 008 00612 0000 XX.",
    ],
)
def test_fechas_importes_y_referencias_no_son_telefonos(text):
    assert redact(text) == text


@pytest.mark.parametrize(
    "name",
    [
        "D.Antonio Moreno",
        "D. Antonio Moreno",
        "D.ANTONIO MORENO",
        "D.ª Ana Gil",
        "Dª. Carmen Ruiz",
        "Dª.Carmen Ruiz",
        "DªAna Gil",
        "D.ª.Ana Gil",
        "Dña.María López",
        "DÑA. MARÍA LÓPEZ",
        "Dña María López",
        "Dn. Luis Mora",
        "Dn.Luis Mora",
        "Don Luis Mora",
        "DonLuis Mora",
        "DoñaEva Sanz",
        "DOÑA EVA SANZ",
        "Sr. Requena",
        "Sr.Requena",
        "Sra. Vidal Soto",
        "Sra.Vidal Soto",
        "Sr. D. Juan Gil",
        "Sr.D.Juan Gil",
        "D./Dª. Ana Gil",
        "Don. Juan Gil",
        "DOÑA. MARÍA GIL",
        "Doña.María Gil",
        "Sr. De la Torre",
        "D. J. García",
        "D.J.M. García",
        "D.\u00a0Antonio Moreno",
        "Don Àlex Puig",
        "Don A\u0300lex Puig",
    ],
)
def test_el_tratamiento_se_tapa_con_el_nombre(name):
    text = f"Vende {name}, sin cargas."
    assert contains_pii(text)
    assert redact(text) == "Vende [PERSONA], sin cargas."


@pytest.mark.parametrize(
    ("text", "out"),
    [
        ("Titular: D. Juan Gil Mora.", "Titular: [PERSONA]."),
        ("Nombre: J. Gil Mora.", "Nombre: [PERSONA]."),
        ("Titular:Dña.María Gil; 100%", "Titular: [PERSONA]; 100%"),
        ("Propiedad de Àngels Puig.", "Propiedad de [PERSONA]."),
        ("A favor de Núria Ferrer\u00a0Òdena.", "A favor de [PERSONA]."),
        ("Propiedad de Mari\u0301a Lo\u0301pez.", "Propiedad de [PERSONA]."),
    ],
)
def test_nombres_tras_campo_con_iniciales_o_acentos(text, out):
    assert redact(text) == out
    assert not contains_pii(out)


@pytest.mark.parametrize(
    "text",
    [
        "Vino con D.O. Málaga.",
        "Copia del D.N.I. Se entrega.",
        "copia del d.n.i. se entrega.",
        "Junto al C.D. Antequera.",
        "Paraje Ntra. Sra. de Gracia.",
        "PARAJE NTRA. SRA. DE LA FUENSANTA.",
        "PARAJE NTRA.SRA. DE LA FUENSANTA.",
        "Dondequiera que mire hay olivos.",
        "Se entregará el D.I.A. Si lo pide, antes.",
        "Conviene leer su D.I.A./P.R.L. antes de firmar.",
        "Se informa a los Sres. consumidores.",
        "Estimado Sr. comprador, hay agua.",
        "PROPIEDAD EN NTRA SRA DEL SOCORRO.",
        "Aceites del Sur SRL. Venta de aceite.",
        "Olivar\u00a0de 2 ha \u2013 secano, pari\u0301ente del arroyo.",
    ],
)
def test_abreviaturas_que_no_son_un_tratamiento(text):
    assert not contains_pii(text)


def test_una_letra_suelta_no_se_lleva_el_poligono():
    out = redact("Titular: herederos de la finca letra B. Polígono 8, parcela 243.")
    assert out == "Titular: [PERSONA]. Polígono 8, parcela 243."


@pytest.mark.parametrize(
    ("text", "out"),
    [
        ("Tlf 655 123 456.100 m del pueblo.", "Tlf [TELEFONO].100 m del pueblo."),
        ("Tlf 655123456.100 m del pueblo.", "Tlf [TELEFONO].100 m del pueblo."),
        ("Parcela 243.655 123 456", "Parcela 243.[TELEFONO]"),
    ],
)
def test_telefono_pegado_a_un_punto_sin_espacio(text, out):
    assert redact(text) == out


@pytest.mark.parametrize(
    "text",
    ["De 650.000 - 700.000 €.", "De 650.000/700.000 €.", "Son 1.650.000.000 pesetas."],
)
def test_los_millares_siguen_enteros(text):
    assert redact(text) == text


# La lista de parcelas solo la forman números de parcela (cinco cifras como mucho), y solo
# conserva lo que cae dentro de ella.


@pytest.mark.parametrize(
    ("text", "out"),
    [
        ("Tel. 952123456 / 952123457", "Tel. [TELEFONO] / [TELEFONO]"),
        ("Tel. 952123456 952123457", "Tel. [TELEFONO] [TELEFONO]"),
        ("Tel. 952123456/57", "Tel. [TELEFONO]/57"),
        ("Tel. 952123456-57", "Tel. [TELEFONO]-57"),
        ("Tel. 952123456 - 7", "Tel. [TELEFONO] - 7"),
        ("Llamar al 655123456 7 días", "Llamar al [TELEFONO] 7 días"),
        ("Llamar al 655123456 - 7 días", "Llamar al [TELEFONO] - 7 días"),
        ("Llamar al 655123459 60 olivos", "Llamar al [TELEFONO] 60 olivos"),
        ("Informes: 65512347 8", "Informes: [TELEFONO]"),
        ("Informes: 6551234 35", "Informes: [TELEFONO]"),
        ("Tel. 952 123 456/457/458", "Tel. [TELEFONO]/457/458"),
        ("Parcelas 612 613 614 615 12 34 56", "Parcelas 612 613 614 [TELEFONO]"),
        ("Parcelas 653 654 655 123 456", "Parcelas 653 654 [TELEFONO]"),
        ("Parcelas 612 613 614 655 123 456", "Parcelas 612 613 614 [TELEFONO]"),
    ],
)
def test_un_telefono_no_se_esconde_en_una_lista(text, out):
    assert contains_pii(text)
    assert redact(text) == out


@pytest.mark.parametrize(
    ("text", "out"),
    [
        ("Polígono 8, parcela 243.655123456", "Polígono 8, parcela 243.[TELEFONO]"),
        ("Polígono 8, parcela 243.655.123.456", "Polígono 8, parcela 243.[TELEFONO]"),
        ("Polígono 8, parcela 243.655-12-34-56", "Polígono 8, parcela 243.[TELEFONO]"),
        ("Polígono 8, parcela 243.655-123-456", "Polígono 8, parcela 243.[TELEFONO]"),
        ("Polígono 8, parcela 243.655.12.34.56", "Polígono 8, parcela 243.[TELEFONO]"),
        ("Tel.1.655123456", "Tel.1.[TELEFONO]"),
        ("655.123.456.952.123.456", "[TELEFONO].[TELEFONO]"),
        ("Tlf 655-12-34-56.100 m del pueblo.", "Tlf [TELEFONO].100 m del pueblo."),
    ],
)
def test_telefono_tras_un_punto_no_es_un_importe(text, out):
    assert contains_pii(text)
    assert redact(text) == out


@pytest.mark.parametrize(
    "text",
    [
        "Entre 6.500-12.000.000 pesetas.",
        "De 1.650 - 999.000 €.",
        "Valor 1.655.123.456,50 pesetas.",
        "Situada en 36.912345678; -4.712345678",
    ],
)
def test_importes_y_coordenadas_con_punto(text):
    assert redact(text) == text


@pytest.mark.parametrize(
    "phone", ["655|12|34|56", "655*123*456", "655'123'456", "[952] 123456", "655    123    456"]
)
def test_telefonos_con_separadores_raros(phone):
    assert redact(f"Informes: {phone}.") == "Informes: [TELEFONO]."


@pytest.mark.parametrize(
    ("text", "out"),
    [
        ("D. Fco. Javier García López", "[PERSONA]"),
        ("D.ª M.ª Carmen Ruiz López", "[PERSONA]"),
        ("D. José M.ª García López", "[PERSONA]"),
        ("Dª Mª. Carmen Ruiz", "[PERSONA]"),
        ("D. Fco.Javier García", "[PERSONA]"),
        ("DOÑA M.ª DOLORES RUIZ", "[PERSONA]"),
        ("Sr. Glez. Ruiz", "[PERSONA]"),
        ("D. J. Mª. Ruiz", "[PERSONA]"),
        ("a favor de Fco. Javier García López y Ana Ruiz", "a favor de [PERSONA]"),
        ("Propiedad de M.ª Carmen Ruiz.", "Propiedad de [PERSONA]."),
        ("Preguntar por Ma. José Gil.", "Preguntar por [PERSONA]."),
        ("A favor de García López, Fco. Javier.", "A favor de [PERSONA]."),
        ("A favor de García López, M.ª del Carmen.", "A favor de [PERSONA]."),
        ("A favor de García López, J. Antonio.", "A favor de [PERSONA]."),
        ("Titular: D. Fco. Javier García López.", "Titular: [PERSONA]."),
        ("Titular: Fco. Javier García López.", "Titular: [PERSONA]."),
        ("Titular: José M.ª García López.", "Titular: [PERSONA]."),
        ("Titular: Juan M. García López.", "Titular: [PERSONA]."),
    ],
)
def test_nombre_de_pila_abreviado(text, out):
    assert contains_pii(text)
    assert redact(text) == out
    assert not contains_pii(out)


@pytest.mark.parametrize(
    "text",
    [
        "a favor de ANTONIO SIERRA RUIZ",
        "D. Antonio de la Calle Ruiz",
        "Propiedad de Ana del Río Pérez",
        "D. Antonio Sierra",
        "Preguntar por Eva Arroyo.",
    ],
)
def test_apellido_que_tambien_es_palabra_de_terreno(text):
    out = redact(text)
    for word in ("SIERRA", "RUIZ", "Calle", "Ruiz", "Río", "Pérez", "Sierra", "Arroyo"):
        assert word not in out


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("PROPIEDAD DE JUAN PEREZ ARROYO DE LA MIEL", " ARROYO DE LA MIEL"),
        ("Propiedad de Juan Pérez Sierra de Yeguas", " Sierra de Yeguas"),
        ("Don Juan Pérez, calle Real 5", ", calle Real 5"),
    ],
)
def test_tras_el_nombre_el_terreno_se_conserva(text, kept):
    out = redact(text)
    assert out.endswith("[PERSONA]" + kept)


@pytest.mark.parametrize(
    ("text", "leaked"),
    [
        ("a favor de JUAN PÉREZ GARCÍA (50%) y MARÍA LÓPEZ RUIZ (50%)", ["JUAN", "MARÍA", "RUIZ"]),
        ("A favor de Juan Pérez (DNI 12345678Z) y María López.", ["Juan", "María", "López"]),
        ("Preguntar por Carmen Ruiz o por Luis Mora", ["Carmen", "Luis", "Mora"]),
        ("Preguntar por Carmen Ruiz o Luis Mora", ["Carmen", "Luis", "Mora"]),
        ("Preguntar por Carmen/Luis Ruiz", ["Carmen", "Luis", "Ruiz"]),
        ("Contacto: Carmen Ruiz / Luis", ["Carmen", "Luis"]),
    ],
)
def test_segunda_persona_tras_parentesis_barra_u_o(text, leaked):
    out = redact(text)
    for word in leaked:
        assert word not in out
    assert not contains_pii(out)


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("Preguntar por Carmen o por las tardes.", " o por las tardes."),
        ("Contacto: Juan Gil / Antequera.", " / Antequera."),
        ("A favor de Juan Gil (parcela 243) y otros.", " (parcela 243) y otros."),
        ("A favor de Juan Gil o Inmobiliaria Sol.", " o Inmobiliaria Sol."),
    ],
)
def test_tras_o_y_barra_no_todo_es_una_persona(text, kept):
    assert redact(text).endswith("[PERSONA]" + kept)


@pytest.mark.parametrize(
    ("text", "out"),
    [
        ("D.ª Mª. del Carmen Ruiz", "[PERSONA]"),
        ("D. Juan Fco. de la Torre Gil", "[PERSONA]"),
        ("Titular: Mª. de los Ángeles Ruiz.", "Titular: [PERSONA]."),
        ("Titular: Juan M. de la Torre.", "Titular: [PERSONA]."),
        ("Propiedad de Fco. y Mª. Dolores Gil Ruiz.", "Propiedad de [PERSONA]."),
        ("a favor de SIERRA RUIZ, ANTONIO", "a favor de [PERSONA]"),
        ("a favor de Juan Pérez (mitad indivisa) y María Ruiz", "a favor de [PERSONA]"),
        ("Preguntar por Carmen o Nerea.", "Preguntar por [PERSONA]."),
        (
            "Titular: Ana Mª. Polígono 8, parcela 243.",
            "Titular: [PERSONA]. Polígono 8, parcela 243.",
        ),
        ("Titular: José M. Superficie 2 ha.", "Titular: [PERSONA]. Superficie 2 ha."),
    ],
)
def test_abreviaturas_y_apellidos_en_otras_posiciones(text, out):
    assert redact(text) == out
    assert not contains_pii(out)


@pytest.mark.parametrize(
    "text",
    [
        "Precio 750'000 - 800'000 €.",
        "Coordenadas 36.912345678 -4.712345678",
        "Propiedad de Sierra de Yeguas.",
    ],
)
def test_importes_coordenadas_y_lugares_intactos(text):
    assert redact(text) == text


@pytest.mark.parametrize(
    ("text", "out"),
    [
        ("D. MªCarmen Ruiz", "[PERSONA]"),
        ("D. M.ªCarmen Ruiz", "[PERSONA]"),
        ("Propiedad de MªDolores Gil.", "Propiedad de [PERSONA]."),
        ("D. Mªcarmen Ruiz", "[PERSONA]"),
    ],
)
def test_abreviatura_pegada_al_nombre(text, out):
    assert redact(text) == out


def test_la_parte_entre_parentesis_no_se_lleva_la_parcela():
    out = redact("A favor de Juan Pérez (50% de la parcela 243) y Ana Gil.")
    assert out.startswith("A favor de [PERSONA] (50% de la parcela 243)")


@pytest.mark.parametrize("short", ["Vte.", "Franc.", "Manl.", "Joaq.", "Anto."])
def test_otras_abreviaturas_de_nombre(short):
    assert redact(f"D. {short} García Gil") == "[PERSONA]"


# Las cifras de una referencia catastral no completan un teléfono con el número de delante.
# Referencias y parcelas inventadas.


@pytest.mark.parametrize(
    "text",
    [
        "Polígono 9 Parcela 72 9872023VH5797S0001WX",
        "Polígono 9, parcela 72 - 9872023VH5797S0001WX",
        "C/ Real 72 9872023VH5797S0001WX",
        "C/ Real 72 9872023vh5797s0001wx",
        "Parcela 72 9872023 VH5797S 0001 WX",
        "Parcela 72 9872023VH5797S",
        "Polígono 9 parcela 72 0001203UF6500S",
        "Parcela 6789 29067A81200243",
        "29067A81200243 9 ha",
        "29067A812002430001WX 9 ha",
        "Ref. 29 067 A 812 00243 9 ha",
    ],
)
def test_la_referencia_catastral_no_completa_un_telefono(text):
    assert redact(text) == text
    assert not contains_pii(text)


@pytest.mark.parametrize(
    ("text", "out"),
    [
        ("9872023VH5797S 655 12 34 56", "9872023VH5797S [TELEFONO]"),
        ("655 12 34 56 9872023VH5797S", "[TELEFONO] 9872023VH5797S"),
        ("CP 29001 y 952 123456", "CP 29001 y [TELEFONO]"),
        ("Tel655123456", "Tel[TELEFONO]"),
    ],
)
def test_junto_a_una_referencia_el_telefono_se_tapa(text, out):
    assert redact(text) == out


# El polígono delante de una lista de parcelas no es el principio de un teléfono.


@pytest.mark.parametrize(
    "text",
    [
        "Finca rústica en Pol. 8/1612-1613-1614, Ronda, 85.000 €",
        "polígono 9/1204-1205-1206",
        "Pol. 7/1099-1100-1101",
        "Pol. 8 - 1612/1613/1614",
        "Pol. 80/612-13-14-15",
        "Parcelas 80 612-13-14-15",
        "Pol. 8 1612 1613 1614",
        "Pol. 9/1204-1205",
        "Pol. 8 1612 1613",
        "Pol. 8/1612-13-14",
        "Pol. 9/45-46-47-48",
        "Pol. 8 - 45 - 46 - 47 - 48 - 49",
    ],
)
def test_el_poligono_delante_de_una_lista_se_conserva(text):
    assert redact(text) == text
    assert not contains_pii(text)


@pytest.mark.parametrize(
    "text",
    [
        "Informes: 952 123-124",
        "Informes: 952-123-124",
        "Informes: 655 12 13 14",
        "Informes: 9 1234 1236",
        "Informes: 952 27434/5",
        "Informes: 952 1234-35",
        "Informes: 95-212 13 14",
        "Informes: 655 12 13 14",
        "Informes: 74 6107 8 87",
        "Informes: 6 2823610 - 1",
        "Informes: 7.738649/50",
    ],
)
def test_un_grupo_corto_delante_no_basta_para_ser_una_lista(text):
    assert redact(text) == "Informes: [TELEFONO]"


@pytest.mark.parametrize(
    "text",
    [
        "Se vende por 1.250.500e",
        "Finca de 1.234.567m",
        "Parcela rústica de 1234567m",
        "En venta por 1.250.500e",
    ],
)
def test_importe_o_medida_tras_vende_o_finca(text):
    assert redact(text) == text


@pytest.mark.parametrize(
    "phone",
    ["655#12#34#56", "655...12...34...56", "655…12…34…56", "655\u200b12\u200b34\u200b56"],
)
def test_mas_separadores_de_telefono(phone):
    assert contains_pii(f"Informes: {phone}.")
    assert redact(f"Informes: {phone}.") == "Informes: [TELEFONO]."


@pytest.mark.parametrize(
    "link", ["wa.me/34655123456", "https://api.whatsapp.com/send?phone=34655123456"]
)
def test_telefono_en_un_enlace_de_whatsapp(link):
    assert "655123456" not in redact(link)
    assert redact(link).endswith("[TELEFONO]")


@pytest.mark.parametrize(
    "name",
    [
        "D.juan pérez",
        "don juan pérez gil",
        "Da. Carmen Ruiz",
        "D.a Carmen Ruiz",
        "D.º Juan Pérez",
        "Dº. Juan Pérez",
    ],
)
def test_mas_formas_de_tratamiento(name):
    text = f"Vende {name}, sin cargas."
    assert contains_pii(text)
    assert redact(text) == "Vende [PERSONA], sin cargas."


@pytest.mark.parametrize(
    "text",
    [
        "Afectada por el D.P.H. Guadalquivir.",
        "Junto al D.P.M.T. Málaga.",
        "Según la D.G. Catastro.",
        "Informe de la D.G. de Carreteras.",
        "Informe de la D.G. del Catastro.",
    ],
)
def test_organismos_con_d_no_son_personas(text):
    assert redact(text) == text


@pytest.mark.parametrize("short", ["Mª ", "Mª. ", "M.ª ", "Fco. "])
def test_muchas_abreviaturas_seguidas_no_cuelgan(short):
    text = "Titular: " + short * 22 + ": x"
    start = time.perf_counter()
    redact(text)
    assert time.perf_counter() - start < 1


@pytest.mark.parametrize(
    "text",
    [
        "Polígono 9 Parcela 72 0001203,000120300UF65E",
        "Parcela 72 9872023,9872024VH5797S",
        "Parcela 72 0001203, 0001204,000120500UF65E",
    ],
)
def test_referencias_abreviadas_en_fila_se_conservan(text):
    assert redact(text) == text
    assert not contains_pii(text)


def test_un_telefono_delante_de_una_referencia_no_es_parte_de_ella():
    assert redact("Tel. 95 2123456, 9872023VH5797S") == "Tel. [TELEFONO], 9872023VH5797S"


@pytest.mark.parametrize("text", ["C/ Real 5, 2º Dº Málaga.", "Piso 1º Dº Exterior."])
def test_dº_de_derecha_no_es_un_tratamiento(text):
    assert redact(text) == text


@pytest.mark.parametrize("name", ["D.G. Aguado Ruiz", "D.P.M. García Gil", "D.G. Medina"])
def test_iniciales_que_no_son_un_organismo(name):
    assert redact(f"Vende {name}, sin cargas.") == "Vende [PERSONA], sin cargas."


# Las reglas decididas para teléfonos, NIF y nombres. Todo inventado.


@pytest.mark.parametrize(
    "phone",
    [
        "34655123456",
        "34655 12 34 56",
        "3465 512 34 56",
        "+34 (655) 12.34/56",
        "655. 12. 34. 56",
        "655 (12) 34 56",
        "655--12--34--56",
        "655 -/ 12 .- 34 () 56",
        "(655) (123) (456)",
        "655 - / 123 - / 456",
        "+34 . - 655 123 456",
        "655\u202f123\u202f456",
    ],
)
def test_telefono_con_separadores_mezclados_o_34_sin_mas(phone):
    text = f"Informes: {phone}, tardes."
    assert contains_pii(text)
    assert redact(text) == "Informes: [TELEFONO], tardes."


@pytest.mark.parametrize(
    "text",
    [
        "655,12,34,56",
        "655:12:34:56",
        "655+12+34+56",
        "612 613 614 615",
        "Pol. 9 45 46 47 48",
        "Polígono 9 45 46 47 48",
        "Polígono nº 9 45 46 47 48 y otras",
        "Pol. 712 1201 1202",
        "Precio 750 000/850 000 €",
        "Precio 750 000/850 500 €",
        "Precio 750 000-850 500 euros",
        "Precio 850 000/750 000 €",
        "Precio 750 000/850 000",
        "Precio 750 000 / 850 000 / 950 000 €",
        "Precio 8 500 - 10 500",
        "Precio 750.000/850.000 €",
        "Precio 655 123 456 €",
        "Precio 655.123.456 euros",
        "Precio 655123456€",
        "Precio 650 000 700 000 €",
        "Precio 650 000 (125 €/m2)",
        "Superficie 8500/12500 m2",
        "Superficie 612 345 678 ha",
        "Superficie 612 345 678 hectáreas",
        "Parcela 612 125 000 m2",
        "Parcela 612. 125 000 m²",
        "Parcela 612 125 000,50 m²",
        "Parcela 612 12-05-30 ha",
        "Superficie de la 612 12-05-30 has.",
        "Pol. 612 34 1 250 500 m2",
        "Pol. 612 34 1.250.500 m2",
        "Coordenadas 36,912345678 -4,712345678",
    ],
)
def test_lo_que_no_es_un_telefono(text):
    assert redact(text) == text
    assert not contains_pii(text)


@pytest.mark.parametrize(
    ("text", "out"),
    [
        ("Tel. 655 123 456 500 m2 de olivar", "Tel. [TELEFONO] 500 m2 de olivar"),
        ("Tel. 655 12 34 56 500 m2 de olivar", "Tel. [TELEFONO] 500 m2 de olivar"),
        ("Tel. 655 123 456 125 000 €", "Tel. [TELEFONO] 125 000 €"),
        ("Tel. 655 123 456 - 85 000 €", "Tel. [TELEFONO] - 85 000 €"),
        ("Tel. 655 123 456 / 850 000 €", "Tel. [TELEFONO] / 850 000 €"),
        ("Tel. 655 123 400 / 85.000 €", "Tel. [TELEFONO] / 85.000 €"),
        ("Tel. 655123456 2 ha", "Tel. [TELEFONO] 2 ha"),
        ("Tel. 655123456 Hectáreas: 12", "Tel. [TELEFONO] Hectáreas: 12"),
        ("Tel. 655 123 456\nHa sido rebajada", "Tel. [TELEFONO]\nHa sido rebajada"),
        ("Precio 850.000 - 655 12 34 56", "Precio 850.000 - [TELEFONO]"),
        ("Precio 950.000 655 123 456", "Precio 950.000 [TELEFONO]"),
        ("Superficie 8500 - 655 12 34 56", "Superficie 8500 - [TELEFONO]"),
        ("Pol. 8, parcela 612 - 655 123 456", "Pol. 8, parcela 612 - [TELEFONO]"),
        ("Pol. 8, parcela 612 - 655-123-456", "Pol. 8, parcela 612 - [TELEFONO]"),
        ("Tel. 655-123 124 125", "Tel. [TELEFONO] 125"),
        ("Polígono 9 655 12 34 56", "Polígono 9 [TELEFONO]"),
        ("Tel. 95 2123456 y tardes", "Tel. [TELEFONO] y tardes"),
        ("Tel. 97 3523261 y tardes", "Tel. [TELEFONO] y tardes"),
        ("Tel. 6(55)123(456)", "Tel. [TELEFONO]"),
        ("Superficie 8500\n29010 Ronda", "Superficie 8500\n29010 Ronda"),
    ],
)
def test_telefono_junto_a_un_importe_o_una_parcela(text, out):
    assert redact(text) == out
    assert not contains_pii(out)


@pytest.mark.parametrize(
    "nif",
    [
        "12345678z",
        "12345678 z",
        "12345678 b",
        "12 345 678-Z",
        "12 345 678 z",
        "12-345-678-Z",
        "12.345.678.Z",
        "12345678e",
        "12.345.678-e",
        "1.234.567l",
        "1.234.567 L",
        "1 234 567 L",
        "X-1.234.567-L",
        "X 1 234 567 L",
        "x 1234567 l",
        "y 1234567 x",
        "z1234567r",
    ],
)
def test_nif_en_todos_sus_formatos(nif):
    text = f"Se vende por {nif} en la visita."
    assert contains_pii(text)
    assert redact(text) == "Se vende por [NIF] en la visita."


@pytest.mark.parametrize("label", ["DNI", "NIF", "dni"])
def test_nif_pegado_a_su_rotulo(label):
    assert redact(f"{label}12345678Z") == f"{label}[NIF]"


@pytest.mark.parametrize(
    "text",
    [
        "Precio rebajado 1.345.600e",
        "Terreno 1.234.567m",
        "Superficie 12.345.700m",
        "Finca de 12.345.700h",
        "Expediente 1234567X",
        "Desde 900000 y 1500000m",
        "Entre 900.000 y 1.345.700e",
        "Precio 25.000.000 a convenir",
        "Parcelas 12 345 678 y 900",
    ],
)
def test_importes_y_medidas_que_no_son_un_nif(text):
    assert redact(text) == text
    assert not contains_pii(text)


def test_la_letra_de_control_separa_el_nif_de_la_unidad():
    # 1.234.570 % 23 da la «E»; 1.234.571, la «T».
    assert redact("Aporta 1.234.570e") == "Aporta [NIF]"
    assert redact("Cuesta 1.234.571e") == "Cuesta 1.234.571e"


@pytest.mark.parametrize(
    ("text", "out"),
    [
        ("A FAVOR DE JUAN PEREZ CASADO CON MARIA RUIZ.", "A FAVOR DE [PERSONA]."),
        ("A FAVOR DE JUAN PEREZ, CASADO CON DOÑA MARIA RUIZ.", "A FAVOR DE [PERSONA]."),
        (
            "A FAVOR DE JUAN PEREZ CASADO EN GANANCIALES CON MARIA RUIZ.",
            "A FAVOR DE [PERSONA].",
        ),
        (
            "D. JUAN PEREZ CASADO CON MARIA RUIZ, vende.",
            "[PERSONA] CASADO CON [PERSONA], vende.",
        ),
        ("Preguntar por Juan Casado con cita.", "Preguntar por [PERSONA] con cita."),
        ("Vende D .Antonio Ruiz.", "Vende [PERSONA]."),
        ("Vende D . Antonio Ruiz.", "Vende [PERSONA]."),
        ("Vende Dña .María Ruiz.", "Vende [PERSONA]."),
        ("Vende Dª .María Ruiz.", "Vende [PERSONA]."),
        ("Vende D .ª María Ruiz.", "Vende [PERSONA]."),
        ("Vende Sr .Requena.", "Vende [PERSONA]."),
        ("Vende DOÑAMARIA RUIZ.", "Vende [PERSONA]."),
        ("Vende DONJUAN RUIZ.", "Vende [PERSONA]."),
        ("Lote D.Rústica, parcela 243.", "Lote D.Rústica, parcela 243."),
        ("Junto a DOÑANA y Doñana.", "Junto a DOÑANA y Doñana."),
    ],
)
def test_conyuge_y_tratamientos_sin_espacio_o_con_el_punto_suelto(text, out):
    assert redact(text) == out
    assert not contains_pii(out)


# Un importe o una superficie con millares y, detrás, otro número que es otro dato.


@pytest.mark.parametrize(
    "text",
    [
        "Precio 650.000. 300 olivos",
        "Precio 9.500.000 (12 parcelas)",
        "Superficie 65.000 (1200 olivos)",
        "Precio 750 000 (120 500 m2)",
        "Precio 750 525 (120 500 m2)",
        "Precio: 650.000 - 300 olivos",
        "Superficie 612.345 - 678",
        "Precio 650.000\n300 olivos",
        "Precio 612.500\n300 olivos",
        "Precio 650.000 / 300 olivos",
        "Precio 650.000 300 olivos",
        "Precio 1.650.000. 300 olivos",
        "Precio 750 000. 300 olivos",
        "Precio 750 000 (300 olivos)",
        "Precio 650000 (300 olivos)",
        "Superficie 85000. 1200 olivos",
        "Superficie 8.500-12.500",
        "Superficie 8.500 - 12.500 metros",
        "Superficie 8500/12500 metros",
        "Parcela 612 - 125.000",
        "Parcela 612 (125.000)",
        "Parcela 612 125.000 metros",
        "Precio 750'000 (300 olivos)",
        "Precio 9.500.500 12 parcelas",
        "Precio 95.500 1200 olivos",
        "Precio 95 000 1200 olivos",
        "Precio 65000 1200 olivos",
        "Superficie 65432 (1200 olivos)",
        "Superficie 654321. 300 olivos",
        "Precio: 750.000.- 300 olivos",
        "Parcela 612. 125.430",
        "Parcela 612 (125.430)",
        "Parcela 612 - 125.430 metros",
        "Parcela 612 125.000,5 ha",
        "Finca de 860.486/597 olivos",
        "Finca de 900 000/870.000 olivos",
        "Finca de 940455 / 700 000 metros",
        "Precio 7238745 - 51.900 €",
        "Precio 8 128 100-24.900 parcelas",
        "Finca de 99 235 - 9.280 olivos",
    ],
)
def test_un_importe_no_se_junta_con_el_numero_siguiente(text):
    assert redact(text) == text
    assert not contains_pii(text)


@pytest.mark.parametrize(
    ("text", "out"),
    [
        ("Tel. 655.123 - 456", "Tel. [TELEFONO]"),
        ("Teléfono: 650.000 - 300", "Teléfono: [TELEFONO]"),
        ("Llamar al 655 100 - 456", "Llamar al [TELEFONO]"),
        ("Tel. 655 123 456 000", "Tel. [TELEFONO] 000"),
        ("Móvil 655.123. 456", "Móvil [TELEFONO]"),
        ("Vendo olivar 840.000 059", "Vendo olivar [TELEFONO]"),
        ("Vendo olivar 655.123 456", "Vendo olivar [TELEFONO]"),
        ("Vendo olivar 655.123-456", "Vendo olivar [TELEFONO]"),
        ("Vendo olivar 655 123 - 456", "Vendo olivar [TELEFONO]"),
        ("Vendo olivar 95.212 - 34 - 56", "Vendo olivar [TELEFONO]"),
        ("Vendo olivar (952) 123.000", "Vendo olivar [TELEFONO]"),
        ("Vendo olivar 952 - 123.456", "Vendo olivar [TELEFONO]"),
        ("Vendo olivar 655 - 12 - 34 - 56 500 m2", "Vendo olivar [TELEFONO] 500 m2"),
        ("Precio 650.000. 655 12 34 56", "Precio 650.000. [TELEFONO]"),
        ("Precio 650.000 (655 123 456)", "Precio 650.000 ([TELEFONO])"),
        ("Precio 650.000 - 655.123.456", "Precio 650.000 - [TELEFONO]"),
        ("Precio 650 000. 655 123 456", "Precio 650 000. [TELEFONO]"),
    ],
)
def test_el_telefono_partido_no_es_un_importe(text, out):
    assert contains_pii(text)
    assert redact(text) == out


@pytest.mark.parametrize(
    ("text", "out"),
    [
        (
            "TELEFONO 655123456 METROS CUADRADOS 5000",
            "TELEFONO [TELEFONO] METROS CUADRADOS 5000",
        ),
        ("Tel. 655123456 metros 300", "Tel. [TELEFONO] metros 300"),
        ("Tel 655123456 mts 300", "Tel [TELEFONO] mts 300"),
        ("Tel. 655.123.456 metros 300", "Tel. [TELEFONO] metros 300"),
        ("Teléfono 655123456,3 ha de olivar", "Teléfono [TELEFONO],3 ha de olivar"),
        ("Teléfono 655 123 456,3 ha de olivar", "Teléfono [TELEFONO],3 ha de olivar"),
        ("Teléfono 655 12 34 56,30 m2", "Teléfono [TELEFONO],30 m2"),
    ],
)
def test_la_palabra_siguiente_no_convierte_un_telefono_en_medida(text, out):
    assert redact(text) == out


@pytest.mark.parametrize(
    "text",
    [
        "RC 04037a 033 90005 0000 tb",
        "RC 04037a-033-90005-0000-tb",
        "RC 04 037 a 033 90005 0000 tb",
        "RC 04037A 033 90005 0000 TB",
        "RC 04037.a.033.90005.0000.tb",
        "RC 04037 - a - 033 - 90005 - 0000 - tb",
        "RC 04037a03390005 0000 tb",
        "RC 04037a03390005",
        "Polígono 9 parcela 72 9872023 VH 5797 S 0001 WX",
        "Polígono 9 parcela 72 9872023 vh 5797 s 0001 wx",
    ],
)
def test_la_referencia_rustica_en_minuscula_y_partida_se_conserva(text):
    assert redact(text) == text
    assert not contains_pii(text)


@pytest.mark.parametrize(
    ("text", "out"),
    [
        ("CP 29001 a 952 12 34 56", "CP 29001 a [TELEFONO]"),
        ("De 29001 a 952 123456", "De 29001 a [TELEFONO]"),
        ("De 29001 a 655123456", "De 29001 a [TELEFONO]"),
        ("Tel. 95 2123456 de 1200 a 1300", "Tel. [TELEFONO] de 1200 a 1300"),
        ("TEL. 95 2123456 DE 1200 A 1300", "TEL. [TELEFONO] DE 1200 A 1300"),
    ],
)
def test_una_a_suelta_no_hace_una_referencia(text, out):
    assert redact(text) == out


@pytest.mark.parametrize(
    "label",
    [
        "Polígono catastral",
        "Polígono rústico",
        "Polígono/Parcela",
        "Polg.",
        "Políg.",
        "Pgno.",
        "POLIGONO CATASTRAL Nº",
        "Polígono (rústica) nº",
        "Pol./Parc.",
        "Polígono y parcelas:",
        "Pol. rúst. núm.",
        "Polígonos 8 y",
        "P.",
    ],
)
def test_poligono_con_otra_palabra_o_abreviatura(label):
    text = f"{label} 9 45 46 47 48, Ronda"
    assert redact(text) == text
    assert not contains_pii(text)


def test_tras_poligono_lo_que_no_va_seguido_es_un_telefono():
    assert redact("Polígono catastral 9 45 46 47 49") == "Polígono catastral [TELEFONO]"
    assert redact("Polígono Sur, tel. 9 45 46 47 48") == "Polígono Sur, tel. [TELEFONO]"
    assert redact("Polígono industrial 655 12 34 56") == "Polígono industrial [TELEFONO]"


@pytest.mark.parametrize(
    "text",
    [
        "Entre 1.000.000 y 1.500.000 €",
        "ENTRE 1.000.000 Y 1.500.000 €",
        "Superficie entre 1.000.000 y 2.000.000 m2",
        "De 2.800.000 a 3.000.000 €",
        "Entre 1000000 y 1500000 €",
        "Precio 2.800.000 a convenir",
        "PRECIO 2.800.000 A CONVENIR",
        "Finca de 8.433.600 y 595 olivos",
    ],
)
def test_la_conjuncion_entre_dos_importes_no_es_la_letra_de_un_nif(text):
    assert redact(text) == text
    assert not contains_pii(text)


@pytest.mark.parametrize(
    "nif", ["1.000.000-Y", "1000000Y", "1.000.000 Y", "1.000.023 A", "1000000 y"]
)
def test_un_nif_redondo_sigue_siendo_un_nif(nif):
    letter = "TRWAGMYFPDXBNJZSQVHLCKE"[int("".join(c for c in nif if c.isdigit())) % 23]
    letter = letter.lower() if nif[-1].islower() else letter
    assert redact(f"Vende {nif[:-1]}{letter}, vecino") == "Vende [NIF], vecino"
    assert redact(f"DNI nº {nif[:-1]}{letter} y otros") == "DNI nº [NIF] y otros"


@pytest.mark.parametrize(
    ("text", "out"),
    [
        ("DONEUSEBIO LANZA vende", "[PERSONA] vende"),
        ("DOÑAANA GIL vende", "[PERSONA] vende"),
        ("DOÑAEUSEBIA LANZA vende", "[PERSONA] vende"),
        ("DÑAEUSEBIA LANZA vende", "[PERSONA] vende"),
        ("SRAEUSEBIA LANZA vende", "[PERSONA] vende"),
        ("DonJuan Lanza vende", "[PERSONA] vende"),
        ("Donjuan Lanza vende", "[PERSONA] vende"),
    ],
)
def test_tratamiento_pegado_a_un_nombre_en_mayusculas(text, out):
    assert contains_pii(text)
    assert redact(text) == out


@pytest.mark.parametrize(
    "text",
    [
        "PARQUE DE DOÑANA SUR",
        "ENTORNO DE DONANA NORTE",
        "FINCA DONDE HAY AGUA",
        "DONDE CRECEN OLIVOS",
        "DONACION FAMILIAR INSCRITA",
        "TITULO: DONACIONES ANTIGUAS",
        "CASA DONOSTIA ANTIGUA",
        "PAGO DONCELLAS ALTAS",
        "SRES. CONSUMIDORES",
        "ACEITES LANZA SRL MALAGA",
        "DNIS VIGENTES",
        "CORTIJO DONIÑAS ALTAS",
    ],
)
def test_palabras_que_empiezan_como_un_tratamiento(text):
    assert redact(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "Propiedad de Campillos",
        "Bonita propiedad de Coín con agua",
        "BONITA PROPIEDAD DE COIN CON AGUA",
        "Contacto Antequera 12 ha",
        "PROPIEDAD DE LUJO EN ANTEQUERA",
        "Propiedad de Alhaurín de la Torre, con agua",
    ],
)
def test_un_municipio_tras_propiedad_o_contacto_no_es_una_persona(text):
    assert redact(text) == text
    assert not contains_pii(text)


@pytest.mark.parametrize(
    ("text", "out"),
    [
        ("Preguntar por Carmona.", "Preguntar por [PERSONA]."),
        ("Propiedad de Baena Ruiz.", "Propiedad de [PERSONA]."),
        ("Propiedad de Carmona, Juan.", "Propiedad de [PERSONA]."),
        ("Contacto Carmona 655123456", "Contacto [PERSONA] [TELEFONO]"),
        ("Propiedad de Lucena y Ana Gil.", "Propiedad de [PERSONA]."),
        ("A favor de Carmona.", "A favor de [PERSONA]."),
    ],
)
def test_un_apellido_que_tambien_es_municipio(text, out):
    assert redact(text) == out


@pytest.mark.parametrize(
    "text",
    [
        " ".join(map(str, range(600, 6000))),
        "6." * 10000,
        "6 " * 10000,
        "650.000. " * 2500,
        "655123456 " * 2000,
        "Pol. " + "9 45 46 47 48 " * 1500,
        "655-(" * 4000,
        "DON" * 7000,
        "9 0 1 2 3 4 5 6 7 8 " * 1200,
        "655 123 " * 3000 + "125 000 ha",
    ],
    ids=[
        "seguidos",
        "puntos",
        "espacios",
        "importes",
        "telefonos",
        "poligonos",
        "signos",
        "don",
        "cifras",
        "medida",
    ],
)
def test_una_tira_larga_no_cuelga(text):
    start = time.perf_counter()
    redact(text)
    assert time.perf_counter() - start < 2


# Un teléfono con el prefijo aparte y, detrás, un importe: no son un intervalo.


@pytest.mark.parametrize(
    ("text", "out"),
    [
        ("Tel. 655-123 456 - 180.000 €", "Tel. [TELEFONO] - 180.000 €"),
        ("952-123 456 - 650.000 €", "[TELEFONO] - 650.000 €"),
        ("Teléfono: 655-123 456 / 180.000 €", "Teléfono: [TELEFONO] / 180.000 €"),
        ("Teléfono: 655-123 456/180.000 €", "Teléfono: [TELEFONO]/180.000 €"),
        ("Contacto 655-123.456 - 180.000 m2", "Contacto [TELEFONO] - 180.000 m2"),
        ("Tel. (952) 123 456 - 180.000 €", "Tel. [TELEFONO] - 180.000 €"),
        ("Tel. 952/123 456 - 180.000 €", "Tel. [TELEFONO] - 180.000 €"),
        ("Tel. 952 - 123 456 - 180.000 €", "Tel. [TELEFONO] - 180.000 €"),
        ("Tel. 95-2 123 456 - 8 500 000 €", "Tel. [TELEFONO] - 8 500 000 €"),
        # El importe con espacios, también sin unidad.
        ("Tel. 655-123 456 - 180 000 €", "Tel. [TELEFONO] - 180 000 €"),
        ("Tel. 655-123 456 - 180 000", "Tel. [TELEFONO] - 180 000"),
        ("Vendo olivar 655-123 400 - 85 500", "Vendo olivar [TELEFONO] - 85 500"),
        ("Vendo olivar (952) 123 456 - 180.000 €", "Vendo olivar [TELEFONO] - 180.000 €"),
        ("Tel. fijo 952 - 123 456 - 180.000 €", "Tel. fijo [TELEFONO] - 180.000 €"),
        (
            "Tel. 655-123 456 / 952 - 123 456 - 180.000 €",
            "Tel. [TELEFONO] / [TELEFONO] - 180.000 €",
        ),
        ("Vendo olivar 952/123 456 - 180.000 €", "Vendo olivar [TELEFONO] - 180.000 €"),
        ("Precio 180 000 - 655 123-456", "Precio 180 000 - [TELEFONO]"),
        # Sin signo entre el teléfono y el importe.
        ("Tel. 623-412 958 180.000 €", "Tel. [TELEFONO] 180.000 €"),
        ("Tel. 623-412.958 180.000 €", "Tel. [TELEFONO] 180.000 €"),
        ("659 108-950 180.000 €", "[TELEFONO] 180.000 €"),
        ("659.108-950 180.000 €", "[TELEFONO] 180.000 €"),
        ("659 108-950 180 000 €", "[TELEFONO] 180 000 €"),
        ("655-123 456 300 €", "[TELEFONO] 300 €"),
        ("Tel. 952 - 123 456 300 €", "Tel. [TELEFONO] 300 €"),
        ("Tel. 655 123-756 300 €", "Tel. [TELEFONO] 300 €"),
        ("Tel. 952 12 / 34 / 56 180.000 €", "Tel. [TELEFONO] 180.000 €"),
        # Tres cifras no son una cadena de importes si no van subiendo ni son redondas.
        ("Precio 180.000 - 655 123-456 300 €", "Precio 180.000 - [TELEFONO] 300 €"),
        ("Precio 180.000 - 655 123-456 180.000 €", "Precio 180.000 - [TELEFONO] 180.000 €"),
    ],
)
def test_el_telefono_con_prefijo_no_es_un_intervalo(text, out):
    assert contains_pii(text)
    assert redact(text) == out


@pytest.mark.parametrize(
    "text",
    [
        "Precio 655 123-756 300 €",
        "Precio 750 650-850 500 €",
        "Contacto 750 000/850 500 €",
        "Precio 859 900 / 799 950 / 720 000 €",
        "Parcela 612/161 047/669 000 €",
        "Precio 600 500/700 500/800 500",
        "Superficie 519.946 - 217 539 - 865 570 m2",
        "Parcela 612 - 892 200/891 000/921 000",
        "Parcela 612/396 005 145.450 m2",
        "Parcela 612 (125 430 - 180 000 m2)",
        "Pol. 8 80 000 674 200 m2",
        "Superficie 950 123 - 750 000/850 000 m2",
        "Parcela 612 - 125 000 - 180 000 m2",
        "Pol. 8, parcela 612 - 125.430 - 180.000 €",
        "Finca nº 712 - 125.430 - 180.000 €",
        "Lote 712 / 125 430 - 180 000 m2",
        "Parcela 612/125 000 - 180 000 m2",
        "Parcela 612 (125 000 - 180 000 m2)",
        "Parcela 612, 125 430 - 180 000 m2",
        "Pol. 612 34 1 250.500 m2",
        "Parcela 612-123.456.789 m2",
    ],
)
def test_un_intervalo_junto_a_una_parcela_se_conserva(text):
    assert redact(text) == text
    assert not contains_pii(text)


@pytest.mark.parametrize(
    ("text", "out"),
    [
        ("D. Juan Pago Toro con DNI 12345678Z", "[PERSONA] con DNI [NIF]"),
        ("Doña José Pago Moreno NIF 12345678Z", "[PERSONA] [NIF]"),
        ("D. Juan Partido Toro, vecino", "[PERSONA], vecino"),
        ("D. Eusebio Pago Toro, vecino", "[PERSONA], vecino"),
        ("D. Juan Toro Pago, vecino", "[PERSONA], vecino"),
        ("DON JUAN TORO PARTIDO CON DNI 12345678Z", "[PERSONA] CON DNI [NIF]"),
        ("Contacto: Juan Pago Toro.", "Contacto: [PERSONA]."),
        ("D. Pago Toro, vecino", "[PERSONA], vecino"),
        # Y el paraje sigue a la vista.
        ("Doña Ana Partido Judicial de Ronda", "[PERSONA] Partido Judicial de Ronda"),
        ("D. Juan Toro Gil Pago Los Llanos", "[PERSONA] Pago Los Llanos"),
        ("DON JUAN TORO PARTIDO DE JUNCARES", "[PERSONA] PARTIDO DE JUNCARES"),
        ("D. Juan Toro Gil Partido Jarales, 3 ha", "[PERSONA] Partido Jarales, 3 ha"),
    ],
)
def test_pago_y_partido_tambien_son_apellidos(text, out):
    assert redact(text) == out
    assert not contains_pii(out)


# Dos teléfonos no comparten cifras: detrás del primero, lo que sigue se queda entero.


@pytest.mark.parametrize(
    ("text", "out"),
    [
        ("Tel. 655 712 345 180.500 €", "Tel. [TELEFONO] 180.500 €"),
        ("Tel. 655 712 345 180.500 m2", "Tel. [TELEFONO] 180.500 m2"),
        ("Tel. 655 712 345 180.500 euros", "Tel. [TELEFONO] 180.500 euros"),
        ("Tel. 655 712 345 180 500 €", "Tel. [TELEFONO] 180 500 €"),
        ("Tel. 655-712-345-180.500 €", "Tel. [TELEFONO]-180.500 €"),
        ("Tel. 655-712-345 180.500 €", "Tel. [TELEFONO] 180.500 €"),
        ("Tel. 655.712.345 180.500 €", "Tel. [TELEFONO] 180.500 €"),
        ("Tel. 91 712 34 56 12.500 m2", "Tel. [TELEFONO] 12.500 m2"),
        ("Tel. 655 712 345 612/45", "Tel. [TELEFONO] 612/45"),
        ("Tel. 655 712 345 300 olivos", "Tel. [TELEFONO] 300 olivos"),
        ("655 712 345 656 712 345", "[TELEFONO] [TELEFONO]"),
        ("655 712 345 666.777 888", "[TELEFONO] [TELEFONO]"),
        ("Tel. 655 - 712 745 666 777 888", "Tel. [TELEFONO] [TELEFONO]"),
        ("+34 512 712 345 180 500 €", "[TELEFONO] 180 500 €"),
        ("+34 655 712 345 680 500 olivos", "[TELEFONO] 680 500 olivos"),
        ("Vendo parcela 612 655 712 345", "Vendo parcela 612 [TELEFONO]"),
        ("Vendo parcela 612 655 712 345. 3 olivos", "Vendo parcela 612 [TELEFONO]. 3 olivos"),
        ("Vendo parcela 655712345 952123456", "Vendo parcela [TELEFONO] [TELEFONO]"),
        ("Vendo parcela 655 712 345 180.500 €", "Vendo parcela [TELEFONO] 180.500 €"),
        ("Vendo finca (670) 147 001 - 180.000€", "Vendo finca [TELEFONO] - 180.000€"),
    ],
)
def test_dos_telefonos_no_comparten_cifras(text, out):
    assert redact(text) == out
    assert not contains_pii(out)


def _group(digits: str, shape: tuple[int, ...], seps: list[str]) -> str:
    out, pos = "", 0
    for size, sep in zip(shape, [*seps, ""], strict=True):
        out, pos = out + digits[pos : pos + size] + sep, pos + size
    return out


def test_telefonos_al_azar_seguidos_de_un_importe():
    rng = random.Random(20261225)
    shapes = [("67", (3, 3, 3)), ("67", (3, 2, 2, 2)), ("89", (2, 3, 2, 2)), ("89", (3, 2, 2, 2))]
    failures = []
    for _ in range(20000):
        start, shape = rng.choice(shapes)
        digits = rng.choice(start) + "".join(rng.choices("0123456789", k=8))
        mixed = [rng.choice(" .-") for _ in shape[1:]]
        before = rng.choice(["Tel. ", "Vendo olivar ", ""])
        # Sin «Tel.», «648 956-768 927 ha» también se lee como un intervalo.
        same = [rng.choice(" .-")] * len(mixed)
        phone = _group(digits, shape, rng.choice([mixed, same]) if before == "Tel. " else same)
        value = rng.randrange(100, 10 ** rng.randint(3, 7))
        if value % 1000 == 0:
            value += 500
        amount = f"{value:,}".replace(",", rng.choice([".", " "]))
        after = rng.choice([" ", " ", " - ", ", ", " / "]) + amount
        after += rng.choice(["", " "]) + rng.choice(["€", "euros", "m2", "m²", "ha", "hectáreas"])
        if redact(before + phone + after) != before + "[TELEFONO]" + after:
            failures.append(before + phone + after)
    assert not failures, f"{len(failures)}: {failures[:20]}"


# ── Nombres que se escapaban en los textos registrales (los de aquí, inventados) ──


@pytest.mark.parametrize(
    ("text", "out"),
    [
        (
            "LINDA: SUR, PARCELAS 7 DE JUAN GIL MORA, 9 DE EUDOXIO SOTO VERA, ARROYO Y 41 DE ANA GIL.",
            "LINDA: SUR, PARCELAS 7 DE [PERSONA], 9 DE [PERSONA], ARROYO Y 41 DE [PERSONA].",
        ),
        (
            "LINDA AL SUR CON OLIVAR QUE FUE DE LA VIUDA DE JUAN GIL MORA AL ESTE, CAMINO",
            "LINDA AL SUR CON OLIVAR QUE FUE DE LA VIUDA DE [PERSONA] AL ESTE, CAMINO",
        ),
        (
            "Linda: Este, Luis Gil y olivar que pasará a julio Mora Gil; Sur, camino",
            "Linda: Este, [PERSONA] y olivar que pasará a [PERSONA]; Sur, camino",
        ),
        (
            "Linda: este, finca de D. LUIS GIL.MIGUEL MORA SOTO Y OESTE, CAMINO",
            "Linda: este, finca de [PERSONA].[PERSONA] Y OESTE, CAMINO",
        ),
        (
            "LINDA:PONIENTE JUAN GIL MORA Y UN CAMINO;SUR, CASA QUE SE ADJUDICARÁ A PIA Y ANA GIL SOTO",
            "LINDA:PONIENTE [PERSONA] Y UN CAMINO;SUR, CASA QUE SE ADJUDICARÁ A [PERSONA]",
        ),
        ("Paga el comprador Luis Gil Mora.", "Paga el comprador [PERSONA]."),
        ("100 % del pleno dominio de Juan Gil Mora.", "100 % del pleno dominio de [PERSONA]."),
        ("Olivar de Juan Gil Mora. Hijos de Eusebio.", "Olivar de [PERSONA]. Hijos de [PERSONA]."),
        ("Deudor: JUAN GIL MORA. Ejecutado: Ana Gil.", "Deudor: [PERSONA]. Ejecutado: [PERSONA]."),
        (
            "Rústica. N: JUAN GIL MORA; S: camino del Pozo; O: Ana Gil.",
            "Rústica. N: [PERSONA]; S: camino del Pozo; O: [PERSONA].",
        ),
        (
            "Colinda con Juan Gil. Confronta al norte, Ana Gil Mora; al sur, camino.",
            "Colinda con [PERSONA]. Confronta al norte, [PERSONA]; al sur, camino.",
        ),
        ("Cuenta ES12 3456 7890 1234 5678 9012.", "Cuenta [IBAN]."),
        ("Vecino 12345678. Z y otro", "Vecino [NIF] y otro"),
    ],
)
def test_nombres_de_los_textos_registrales(text, out):
    assert redact(text) == out
    assert not contains_pii(out)


@pytest.mark.parametrize(
    "text",
    [
        "Linda: norte, pol. 7 parc. 41; sur, embalse de Peña Rota; este, regajo; oeste, parcelas 12 y 13.",
        "Linda: norte, camino de Jerez y Puerto Real; sur, parcela 41 de Los Llanos.",
        "Parcela 41 de Vélez-Málaga. Terrenos de Santa Ana. TERRENOS DE SANTIAGO PONTONES",
        "PLENO DOMINIO DE VIVIENDA UNIFAMILIAR AISLADA. EL COMPRADOR DEBERA PEDIR LICENCIA",
        "Paraje Olivar de Juan Pérez Gil, que pasará a formar parte de otra.",
        "Limita con Parque Natural Sierra Alta. Colinda con Dehesa Norte.",
        "UTM. N: 4098765; E: 361234. Planos E: 1/500; S: 200 m2",
        "Superficie 12.345.678. A 3 km",
    ],
)
def test_lugares_parcelas_y_cifras_de_los_textos_registrales(text):
    assert redact(text) == text
