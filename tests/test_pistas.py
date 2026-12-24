"""Pistas de ubicación leídas del texto: topónimos y linderos (sin red)."""

from __future__ import annotations

from solar_agent.textparse import linderos_from_text, toponyms_from_text


def test_toponimos_registrales_y_alternativas():
    t = (
        "Trozo de tierra, en el término de Félix, al pago llamado Haza del Mojón o también "
        "conocido por el Hoyo de Montoya, de cabida de cincuenta y cinco áreas"
    )
    assert toponyms_from_text(t) == ["Haza del Mojón", "Hoyo de Montoya"]


def test_toponimos_en_mayusculas_y_en_realidad():
    t = (
        "SUERTE DE TIERRA EN EL PARTIDO DE LA NEGRA, EN REALIDAD EL ENCINAR, TÉRMINO "
        "MUNICIPAL DE PERIANA, SITIO CONOCIDO POR ESPARRAGUERAS, DE CABIDA DE TRES FANEGAS"
    )
    assert toponyms_from_text(t) == ["NEGRA", "ENCINAR", "ESPARRAGUERAS"]


def test_toponimo_no_se_come_el_municipio_ni_lo_generico():
    t = "SUERTE DE TIERRA POBLADA DE OLIVOS, AL SITIO DE LOS POZUELOS EN BOLLULLOS DE LA MITACION."
    assert toponyms_from_text(t) == ["POZUELOS"]
    assert toponyms_from_text("FINCA RUSTICA SITUADA EN DEHESA 20 PARCELA 531") == []
    assert toponyms_from_text("SITA EN LOS DERRAMADEROS , PARAJE DE LOS DECRETOS") == [
        "DERRAMADEROS",
        "DECRETOS",
    ]


def test_cortijo_forma_parte_del_nombre():
    t = "LINDA: AL NORTE, CON TIERRAS DEL CORTIJO DE LOS ALMENDRILLOS AL SUR, [PERSONA]."
    assert toponyms_from_text(t) == ["CORTIJO DE LOS ALMENDRILLOS"]


def test_linderos_con_rumbo_y_tipo_sin_puntuacion():
    t = (
        "LINDA: NORTE, FINCA DE [PERSONA] SUR, CON LA JUNTA DE LOS TÉRMINOS DE CHICLANA Y "
        "PUERTO REAL ESTE, CARRETERA DE SEVILLA OESTE, CAMINO DE LOS POZUELOS."
    )
    assert [(x["rumbo"], x["tipo"]) for x in linderos_from_text(t)] == [
        ("N", "parcela"),
        ("S", "termino"),
        ("E", "carretera"),
        ("O", "camino"),
    ]


def test_linderos_en_minusculas_con_al_y_arroyo():
    t = "Linda al norte con [PERSONA]; al sur con arroyo del Pozo y al poniente con parcela 12."
    assert [(x["rumbo"], x["tipo"]) for x in linderos_from_text(t)] == [
        ("N", "parcela"),
        ("S", "agua"),
        ("O", "parcela"),
    ]
    assert linderos_from_text("Olivar sin linderos descritos") == []
