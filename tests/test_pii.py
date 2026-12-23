"""Anonimización de descripciones registrales (NIF, titulares, colindantes)."""

from __future__ import annotations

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
