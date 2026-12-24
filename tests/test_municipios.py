"""Comparación de nombres de municipio: la última barrera antes de dar una parcela por buena."""

from __future__ import annotations

from collections import Counter
from types import SimpleNamespace

import pytest
from test_extract import FakeCatastro

from solar_agent import evidence
from solar_agent import verification as ver
from solar_agent.geo import geocode, municipios
from solar_agent.geo import nomenclator as nga
from solar_agent.geo.cache import put_json

# Los 785 municipios andaluces como los escribe el Catastro (índice ATOM, dato público).
# Los de la gerencia de Jerez no están en el ATOM de Cádiz: van añadidos al final de Cádiz.
_NOMBRES = """
# Almería (103)
ABLA; ABRUCENA; ADRA; ALBANCHEZ; ALBOLODUY; ALBOX; ALCOLEA; ALCONTAR; ALCUDIA DE MONTEAGUD;
ALHABIA; ALHAMA DE ALMERIA; ALICUN; ALMOCITA; ALSODUX; ANTAS; ARBOLEAS; ARMUÑA DE ALMANZORA;
BACARES; BAYARCAL; BAYARQUE; BEDAR; BEIRES; BENAHADUX; BENITAGLA; BENIZALON; BENTARIQUE; BERJA;
CANJAYAR; CANTORIA; CARBONERAS; CASTRO DE FILABRES; COBDAR; CUEVAS DEL ALMANZORA; CHERCOS;
CHIRIVEL; DALIAS; LAS TRES VILLAS; ENIX; FELIX; FINES; FIÑANA; FONDON; GADOR; LOS GALLARDOS;
GARRUCHA; GERGAL; HUECIJA; HUERCAL DE ALMERIA; HUERCAL OVERA; ILLAR; INSTINCION; LAROYA; LAUJAR
DE ANDARAX; LIJAR; LUBRIN; LUCAINENA DE LAS TORRES; LUCAR; MACAEL; MARIA; MOJACAR; NACIMIENTO;
NIJAR; OHANES; OLULA DE CASTRO; OLULA DEL RIO; ORIA; PADULES; PARTALOA; PATERNA DEL RIO;
PECHINA; PULPI; PURCHENA; RAGOL; RIOJA; ROQUETAS DE MAR; SANTA CRUZ DE MARCHENA; SANTA FE DE
MONDUJAR; SENES; SERON; SIERRO; SOMONTIN; SORBAS; SUFLI; TABERNAS; TABERNO; TAHAL; TERQUE;
TIJOLA; TURRE; TURRILLAS; ULEILA DEL CAMPO; URRACAL; VELEFIQUE; VELEZ BLANCO; VELEZ RUBIO; VERA;
VIATOR; VICAR; ZURGENA; EL EJIDO; LA MOJONERA; BALANEGRA; ALMERIA;
# Cádiz (45)
ALCALA DE LOS GAZULES; ALCALA DEL VALLE; ALGECIRAS; ALGODONALES; BARBATE; LOS BARRIOS; BENAOCAZ;
EL BOSQUE; CASTELLAR DE LA FRONTERA; CONIL DE LA FRONTERA; CHICLANA DE LA FRONTERA; CHIPIONA; EL
GASTOR; GRAZALEMA; JIMENA DE LA FRONTERA; LA LINEA DE LA CONCEPCION; MEDINA SIDONIA; OLVERA;
PATERNA DE RIVERA; EL PUERTO DE SANTA MARIA; PUERTO REAL; PUERTO SERRANO; ROTA; SAN FERNANDO;
SANLUCAR DE BARRAMEDA; SAN ROQUE; SETENIL DE LAS BODEGAS; TARIFA; TORRE ALHAQUIME; TREBUJENA;
UBRIQUE; VEJER DE LA FRONTERA; VILLALUENGA DEL ROSARIO; ZAHARA; BENALUP CASAS VIEJAS; SAN MARTIN
DEL TESORILLO; CADIZ; ALGAR; ARCOS DE LA FRONTERA; BORNOS; ESPERA; JEREZ DE LA FRONTERA; PRADO
DEL REY; SAN JOSE DEL VALLE; VILLAMARTIN;
# Córdoba (77)
ADAMUZ; AGUILAR DE LA FRONTERA; ALCARACEJOS; ALMEDINILLA; ALMODOVAR DEL RIO; AÑORA; BAENA;
BELALCAZAR; BELMEZ; BENAMEJI; BLAZQUEZ; BUJALANCE; CABRA; CAÑETE DE LAS TORRES; CARCABUEY;
CARDEÑA; LA CARLOTA; EL CARPIO; CASTRO DEL RIO; CONQUISTA; DOÑA MENCIA; DOS TORRES; ENCINAS
REALES; ESPEJO; ESPIEL; FERNAN NUÑEZ; FUENTE LA LANCHA; FUENTE OBEJUNA; FUENTE PALMERA; FUENTE
TOJAR; LA GRANJUELA; GUADALCAZAR; GUIJO; HINOJOSA DEL DUQUE; HORNACHUELOS; IZNAJAR; LUCENA;
LUQUE; MONTALBAN DE CORDOBA; MONTEMAYOR; MONTILLA; MONTORO; MONTURQUE; MORILES; NUEVA CARTEYA;
OBEJO; PALENCIANA; PALMA DEL RIO; PEDRO ABAD; PEDROCHE; PEÑARROYA PUEBLONUEVO; POSADAS;
POZOBLANCO; PRIEGO DE CORDOBA; PUENTE GENIL; LA RAMBLA; RUTE; SAN SEBASTIAN DE LOS BALLESTER;
SANTAELLA; SANTA EUFEMIA; TORRECAMPO; VALENZUELA; VALSEQUILLO; LA VICTORIA; VILLA DEL RIO;
VILLAFRANCA DE CORDOBA; VILLAHARTA; VILLANUEVA DE CORDOBA; VILLANUEVA DEL DUQUE; VILLANUEVA DEL
REY; VILLARALTO; VILLAVICIOSA DE CORDOBA; EL VISO; ZUHEROS; FUENTE CARRETEROS; LA GUIJARROSA;
CORDOBA;
# Granada (174)
AGRON; ALAMEDILLA; ALBOLOTE; ALBONDON; ALBUÑAN; ALBUÑOL; ALBUÑUELAS; ALDEIRE; ALFACAR;
ALGARINEJO; ALHAMA DE GRANADA; ALHENDIN; ALICUN DE ORTEGA; ALMEGIJAR; ALMUÑECAR; ALQUIFE; VEGAS
DEL GENIL; ARENAS DEL REY; ARMILLA; ATARFE; BAZA; BEAS DE GRANADA; BEAS DE GUADIX; BENALUA;
BENALUA DE LAS VILLAS; BENAMAUREL; BERCHULES; BUBION; BUSQUISTAR; CACIN; CADIAR; CAJAR;
CALICASAS; CAMPOTEJAR; CANILES; CAÑAR; CAPILEIRA; CARATAUNAS; CASTARAS; CASTILLEJAR; CASTRIL;
CENES DE LA VEGA; CIJUELA; COGOLLOS DE GUADIX; COGOLLOS DE LA VEGA; COLOMERA; VILLAMENA; CORTES
DE BAZA; CORTES Y GRAENA; CULLAR; CULLAR VEGA; VALLE DEL ZALABI; CHAUCHINA; CHIMENEAS; LECRIN;
CHURRIANA DE LA VEGA; DARRO; DEHESAS DE GUADIX; DEIFONTES; DIEZMA; DILAR; DOLAR; DUDAR; DURCAL;
ESCUZAR; FERREIRA; FONELAS; FORNES; FREILA; FUENTE VAQUEROS; LAS GABIAS; GALERA; GOBERNADOR;
GOJAR; GOR; GORAFE; GUADAHORTUNA; GUADIX; LOS GUAJARES; GUALCHOS; GUEJAR SIERRA; GUEVEJAR;
HUELAGO; HUENEJA; HUESCAR; HUETOR DE SANTILLAN; HUETOR TAJAR; HUETOR VEGA; ILLORA; EL PINAR;
ITRABO; IZNALLOZ; JATAR; JAYENA; JEREZ DEL MARQUESADO; JETE; JUN; JUVILES; LA CALAHORRA; LACHAR;
LANJARON; LANTEIRA; NEVADA; LENTEGI; LOBRAS; LOJA; LUGROS; LUJAR; LA MALAHA; MARACENA; MARCHAL;
ALPUJARRA DE LA SIERRA; EL VALLE; MOCLIN; MOLVIZAR; MONACHIL; MONTEFRIO; MONTEJICAR; MONTILLANA;
MORALEDA DE ZAFAYONA; MORELABOR; MOTRIL; MURTAS; NIGUELAS; NIVAR; OGIJARES; ORCE; ORGIVA;
OTIVAR; VILLA DE OTURA; PADUL; PAMPANEIRA; PEDRO MARTINEZ; PELIGROS; LA PEZA; PINOS GENIL; PINOS
PUENTE; PIÑAR; LA TAHA; POLICAR; POLOPOS; PORTUGOS; PUEBLA DE DON FADRIQUE; PULIANAS; PURULLENA;
QUENTAR; RUBITE; SALAR; SALOBREÑA; SANTA CRUZ DEL COMERCIO; SANTA FE; SOPORTUJAR; SORVILAN;
TORRE CARDELA; TORVIZCON; TREVELEZ; TURON; UGIJAR; VALOR; VELEZ DE BENAUDALLA; VENTAS DE HUELMA;
VILLANUEVA DE LAS TORRES; VILLANUEVA MESIA; VIZNAR; ZAFARRAYA; LA ZUBIA; ZUJAR; CUEVAS DEL
CAMPO; ZAGRA; VALDERRUBIO; DEHESAS VIEJAS; DOMINGO PEREZ DE GRANADA; TORRENUEVA COSTA; GRANADA;
# Huelva (80)
ALAJAR; ALJARAQUE; EL ALMENDRO; ALMONASTER LA REAL; ALMONTE; ALOSNO; ARACENA; AROCHE;
ARROYOMOLINOS DE LEON; AYAMONTE; BEAS; BERROCAL; BOLLULLOS PAR DEL CONDADO; BONARES; CABEZAS
RUBIAS; CALA; CALAÑAS; EL CAMPILLO; CAMPOFRIO; CAÑAVERAL DE LEON; CARTAYA; CASTAÑO DEL ROBLEDO;
EL CERRO DE ANDEVALO; CORTECONCEPCION; CORTEGANA; CORTELAZOR; CUMBRES DE ENMEDIO; CUMBRES DE SAN
BARTOLOME; CUMBRES MAYORES; CHUCENA; ENCINASOLA; ESCACENA DEL CAMPO; FUENTEHERIDOS; GALAROZA;
GIBRALEON; LA GRANADA DE RIOTINTO; EL GRANADO; HIGUERA DE LA SIERRA; HINOJALES; HINOJOS; ISLA
CRISTINA; JABUGO; LEPE; LINARES DE LA SIERRA; LUCENA DEL PUERTO; MANZANILLA; LOS MARINES; MINAS
DE RIOTINTO; MOGUER; LA NAVA; NERVA; NIEBLA; LA PALMA DEL CONDADO; PALOS DE LA FRONTERA; PATERNA
DEL CAMPO; PAYMOGO; PUEBLA DE GUZMAN; PUERTO MORAL; ROCIANA DEL CONDADO; ROSAL DE LA FRONTERA;
SAN BARTOLOME DE LA TORRE; SAN JUAN DEL PUERTO; SANLUCAR DE GUADIANA; SAN SILVESTRE DE GUZMAN;
SANTA ANA LA REAL; SANTA BARBARA DE CASA; SANTA OLALLA DEL CALA; TRIGUEROS; VALDELARCO; VALVERDE
DEL CAMINO; VILLABLANCA; VILLALBA DEL ALCOR; VILLANUEVA DE LAS CRUCES; VILLANUEVA DE LOS
CASTILLEJOS; VILLARRASA; ZALAMEA LA REAL; ZUFRE; PUNTA UMBRIA; LA ZARZA PERRUNAL; HUELVA;
# Jaén (97)
ALBANCHEZ DE MAGINA; ALCALA LA REAL; ALCAUDETE; ALDEAQUEMADA; ANDUJAR; ARJONA; ARJONILLA;
ARQUILLOS; BAEZA; BAILEN; BAÑOS DE LA ENCINA; BEAS DE SEGURA; BEDMAR Y GARCIEZ; BEGIJAR; BELMEZ
DE LA MORALEDA; BENATAE; CABRA DEL SANTO CRISTO; CAMBIL; CAMPILLO DE ARENAS; CANENA; CARBONEROS;
CARCHELES; LA CAROLINA; CASTELLAR; CASTILLO DE LOCUBIN; CAZALILLA; CAZORLA; CHICLANA DE SEGURA;
CHILLUEVAR; ESCAÑUELA; ESPELUY; FRAILES; FUENSANTA DE MARTOS; FUERTE DEL REY; GENAVE; LA GUARDIA
DE JAEN; GUARROMAN; LAHIGUERA; HIGUERA DE CALATRAVA; HINOJARES; HORNOS; HUELMA; HUESA; IBROS; LA
IRUELA; IZNATORAF; JABALQUINTO; JAMILENA; JIMENA; JODAR; LARVA; LINARES; LOPERA; LUPION; MANCHA
REAL; MARMOLEJO; MARTOS; MENGIBAR; MONTIZON; NAVAS DE SAN JUAN; NOALEJO; ORCERA; PEAL DE
BECERRO; PEGALAJAR; PORCUNA; POZO ALCON; PUENTE DE GENAVE; LA PUERTA DE SEGURA; QUESADA; RUS;
SABIOTE; SANTA ELENA; SANTIAGO DE CALATRAVA; SANTIAGO PONTONES; SANTISTEBAN DEL PUERTO; SANTO
TOME; SEGURA DE LA SIERRA; SILES; SORIHUELA DEL GUADALIMAR; TORREBLASCOPEDRO; TORREDELCAMPO;
TORREDONJIMENO; TORREPEROGIL; TORRES; TORRES DE ALBANCHEZ; UBEDA; VALDEPEÑAS DE JAEN; VILCHES;
VILLACARRILLO; VILLANUEVA DE LA REINA; VILLANUEVA DEL ARZOBISPO; VILLARDOMPARDO; LOS VILLARES;
VILLATORRES; VILLARRODRIGO; ARROYO DEL OJANCO; JAEN;
# Málaga (103)
ALAMEDA; ALCAUCIN; ALFARNATE; ALFARNATEJO; ALGARROBO; ALGATOCIN; ALHAURIN DE LA TORRE; ALHAURIN
EL GRANDE; ALMACHAR; ALMARGEN; ALMOGIA; ALORA; ALOZAINA; ALPANDEIRE; ANTEQUERA; ARCHEZ;
ARCHIDONA; ARDALES; ARENAS; ARRIATE; ATAJATE; BENADALID; BENAHAVIS; BENALAURIA; BENALMADENA;
BENAMARGOSA; BENAMOCARRA; BENAOJAN; BENARRABA; EL BORGE; EL BURGO; CAMPILLOS; CANILLAS DE
ACEITUNO; CANILLAS DE ALBAIDA; CAÑETE LA REAL; CARRATRACA; CARTAJIMA; CARTAMA; CASABERMEJA;
CASARABONELA; CASARES; COIN; COLMENAR; COMARES; COMPETA; CORTES DE LA FRONTERA; CUEVAS BAJAS;
CUEVAS DEL BECERRO; CUEVAS DE SAN MARCOS; CUTAR; ESTEPONA; FARAJAN; FRIGILIANA; FUENGIROLA;
FUENTE DE PIEDRA; GAUCIN; GENALGUACIL; GUARO; HUMILLADERO; IGUALEJA; ISTAN; IZNATE; JIMERA DE
LIBAR; JUBRIQUE; JUZCAR; MACHARAVIAYA; MANILVA; MARBELLA; MIJAS; MOCLINEJO; MOLLINA; MONDA;
MONTEJAQUE; NERJA; OJEN; PARAUTA; PERIANA; PIZARRA; PUJERRA; RINCON DE LA VICTORIA; RIOGORDO;
RONDA; SALARES; SAYALONGA; SEDELLA; SIERRA DE YEGUAS; TEBA; TOLOX; TORROX; TOTALAN; VALLE DE
ABDALAJIS; VELEZ MALAGA; VILLANUEVA DE ALGAIDAS; VILLANUEVA DEL ROSARIO; VILLANUEVA DEL TRABUCO;
VILLANUEVA DE TAPIA; VIÑUELA; YUNQUERA; MONTECORTO; VILLANUEVA DE LA CONCEPCION; TORREMOLINOS;
SERRATO; MALAGA;
# Sevilla (106)
AGUADULCE; ALANIS; ALBAIDA DEL ALJARAFE; ALCALA DE GUADAIRA; ALCALA DEL RIO; ALCOLEA DEL RIO; LA
ALGABA; ALGAMITAS; ALMADEN DE LA PLATA; ALMENSILLA; ARAHAL; AZNALCAZAR; AZNALCOLLAR; BADOLATOSA;
BENACAZON; BOLLULLOS DE LA MITACION; BORMUJOS; BRENES; BURGUILLOS; LAS CABEZAS DE SAN JUAN;
CAMAS; LA CAMPANA; CANTILLANA; CARMONA; CARRION DE LOS CESPEDES; CASARICHE; CASTILBLANCO DE LOS
ARROYOS; CASTILLEJA DE GUZMAN; CASTILLEJA DE LA CUESTA; CASTILLEJA DEL CAMPO; EL CASTILLO DE LAS
GUARDAS; CAZALLA DE LA SIERRA; CONSTANTINA; CORIA DEL RIO; CORIPE; EL CORONIL; LOS CORRALES; DOS
HERMANAS; ECIJA; ESPARTINAS; ESTEPA; FUENTES DE ANDALUCIA; EL GARROBO; GELVES; GERENA; GILENA;
GINES; GUADALCANAL; GUILLENA; HERRERA; HUEVAR DEL ALJARAFE; LANTEJUELA; LEBRIJA; LORA DE ESTEPA;
LORA DEL RIO; LA LUISIANA; EL MADROÑO; MAIRENA DEL ALCOR; MAIRENA DEL ALJARAFE; MARCHENA;
MARINALEDA; MARTIN DE LA JARA; LOS MOLARES; MONTELLANO; MORON DE LA FRONTERA; LAS NAVAS DE LA
CONCEPCION; OLIVARES; OSUNA; LOS PALACIOS Y VILLAFRANCA; PALOMARES DEL RIO; PARADAS; PEDRERA; EL
PEDROSO; PEÑAFLOR; PILAS; PRUNA; LA PUEBLA DE CAZALLA; LA PUEBLA DE LOS INFANTES; LA PUEBLA DEL
RIO; EL REAL DE LA JARA; LA RINCONADA; LA RODA DE ANDALUCIA; EL RONQUILLO; EL RUBIO; SALTERAS;
SAN JUAN DE AZNALFARACHE; SANLUCAR LA MAYOR; SAN NICOLAS DEL PUERTO; SANTIPONCE; EL SAUCEJO;
TOCINA; TOMARES; UMBRETE; UTRERA; VALENCINA DE LA CONCEPCION; VILLAMANRIQUE DE LA CONDESA;
VILLANUEVA DEL ARISCAL; VILLANUEVA DEL RIO Y MINAS; VILLANUEVA DE SAN JUAN; VILLAVERDE DEL RIO;
EL VISO DEL ALCOR; CAÑADA ROSAL; ISLA MAYOR; EL CUERVO DE SEVILLA; EL PALMAR DE TROYA; SEVILLA
"""
MUNICIPIOS = [
    " ".join(n.split())
    for n in " ".join(li for li in _NOMBRES.splitlines() if not li.startswith("#")).split(";")
    if n.strip()
]


def test_cada_municipio_solo_casa_consigo_mismo():
    assert len(set(MUNICIPIOS)) == len(MUNICIPIOS) == 785
    wrong = [
        (a, b)
        for a in MUNICIPIOS
        for b in MUNICIPIOS
        if bool(ver.municipality_matches(a, b)) is not (a == b)
    ]
    assert not wrong, f"{len(wrong)} parejas mal: {wrong[:40]}"


# Nombres de los que uno contiene al otro, o comparte con él todas sus palabras.
PAREJAS = [
    ("Málaga", "Vélez-Málaga"),
    ("Granada", "Alhama de Granada"),
    ("Estepa", "Lora de Estepa"),
    ("Oria", "Cantoria"),
    ("Vera", "Huércal-Overa"),
    ("Cala", "Calañas"),
    ("Baza", "Cortes de Baza"),
    ("Torrecampo", "Torredelcampo"),
    ("El Valle", "San José del Valle"),
    ("El Pinar", "Piñar"),
]


@pytest.mark.parametrize(("uno", "otro"), PAREJAS)
def test_las_tres_comparaciones_distinguen(cfg, monkeypatch, uno, otro):
    for a, b in ((uno, otro), (otro, uno)):
        assert ver.municipality_matches(a, b) is False
        assert not nga.municipality_matches(a, b)
        monkeypatch.setattr(geocode, "reverse_municipality", lambda *args, muni=a: muni)
        assert not geocode.same_municipality(cfg, 37.0, -4.0, b)


def test_la_validacion_no_da_por_bueno_un_nombre_contenido(cfg, monkeypatch):
    fake = FakeCatastro()  # su parcela está en Baena

    def details(ref, cfg):
        return {**fake.details(ref, cfg), "municipality": "VELEZ-MALAGA"}

    monkeypatch.setattr(ver, "cadastral_ref_details", details)
    monkeypatch.setattr(ver, "cadastral_ref_to_coords", fake.coords)
    monkeypatch.setattr(ver, "local_parcel", lambda *a, **k: None)
    v = ver.validate_location(FakeCatastro.REF, municipality="Málaga", surface_m2=14_000, cfg=cfg)
    assert not v["ok"] and v["checks"]["municipality"] is False


@pytest.mark.parametrize(
    ("catastro_name", "listing"),
    [
        # tildes, guiones, espacios y artículos, estén donde estén
        ("VELEZ-MALAGA", "Vélez Málaga"),
        ("PEÑARROYA PUEBLONUEVO", "Peñarroya-Pueblonuevo"),
        ("PEÑARROYA PUEBLONUEVO", "Penarroya Pueblonuevo"),
        ("PIÑAR", "Piñar"),
        ("LA RINCONADA", "Rinconada (La)"),
        ("LA RINCONADA", "Rinconada, La"),
        ("BLAZQUEZ", "Los Blázquez"),
        ("EL PUERTO DE SANTA MARIA", "Puerto de Santa María"),
        # como abrevian, cortan o llamaban antes el Catastro y los anuncios
        ("La Palma del Condado", "PALMA CDO LA"),
        ("La Rinconada", "SAN JOSE LA RINCONADA"),
        ("SAN SEBASTIAN DE LOS BALLESTER", "San Sebastián de los Ballesteros"),
        ("CONIL DE LA FRONTERA", "CONIL"),
        ("HUEVAR DEL ALJARAFE", "HUEVAR"),
        ("MONTALBAN DE CORDOBA", "MONTALBAN"),
        ("PRIEGO DE CORDOBA", "PRIEGO"),
        ("CULLAR", "CULLAR BAZA"),
        # lo que acompaña al nombre
        ("MALAGA", "Málaga Capital"),
        ("ALORA", "Álora (Málaga)"),
        ("ANTEQUERA", "Antequera, Málaga"),
        ("MALAGA", "Málaga, Málaga"),
        ("FRIGILIANA", "La Retamilla (Frigiliana)"),
        ("SORVILAN", "Los Almireces, Sorvilán"),
    ],
)
def test_variantes_del_mismo_municipio(catastro_name, listing):
    assert ver.municipality_matches(catastro_name, listing) is True
    assert ver.municipality_matches(listing, catastro_name) is True


@pytest.mark.parametrize(
    ("catastro_name", "listing"),
    [
        ("MALAGA", "Antequera, Málaga"),  # «Málaga» es ahí la provincia
        ("MALAGA", "Vélez (Málaga)"),
        ("ANTEQUERA", "La Retamilla (Frigiliana)"),
        ("CULLAR VEGA", "CULLAR BAZA"),
    ],
)
def test_lo_que_acompana_al_nombre_no_lo_cambia(catastro_name, listing):
    assert ver.municipality_matches(catastro_name, listing) is False


@pytest.mark.parametrize("vacio", ["", None, "(La)"])
def test_sin_nombre_no_se_puede_comprobar(vacio):
    assert ver.municipality_matches("BAENA", vacio) is None


# Nombres cortos o distintos del oficial, y el único municipio que son.
CORTOS = {
    "Otura": "VILLA DE OTURA",
    "Fuente Piedra": "FUENTE DE PIEDRA",
    "El Cuervo": "EL CUERVO DE SEVILLA",
    "Vejer": "VEJER DE LA FRONTERA",
    "Morón": "MORON DE LA FRONTERA",
    "Benalup": "BENALUP CASAS VIEJAS",
    "La Línea": "LA LINEA DE LA CONCEPCION",
    "Zahara de la Sierra": "ZAHARA",
    "Laujar": "LAUJAR DE ANDARAX",
    "Domingo Pérez": "DOMINGO PEREZ DE GRANADA",
    "La Higuera": "LAHIGUERA",
    "Roquetas": "ROQUETAS DE MAR",
    "Arcos": "ARCOS DE LA FRONTERA",
    "Palos": "PALOS DE LA FRONTERA",
    "Peñarroya": "PEÑARROYA PUEBLONUEVO",
    "Los Palacios": "LOS PALACIOS Y VILLAFRANCA",
    "La Guardia": "LA GUARDIA DE JAEN",
    "La Guardia, Jaén": "LA GUARDIA DE JAEN",
    "Aguilar": "AGUILAR DE LA FRONTERA",
    "Setenil": "SETENIL DE LAS BODEGAS",
    "Cuevas de Almanzora": "CUEVAS DEL ALMANZORA",
}

# Núcleos que los portales ponen donde va el municipio, con el nombre del suyo dentro.
NUCLEOS = {
    "Los Llanos de Antequera": "ANTEQUERA",
    "Llanos de Antequera": "ANTEQUERA",
    "Estacion de Cartama": "CARTAMA",
    "Estación Cártama": "CARTAMA",
    "Cártama Estación": "CARTAMA",
    "Cártama-Estación": "CARTAMA",
    "Estacion Pizarra": "PIZARRA",
    "Estación de Pizarra": "PIZARRA",
}


@pytest.mark.parametrize(("corto", "oficial"), [*CORTOS.items(), *NUCLEOS.items()])
def test_un_nombre_corto_es_un_solo_municipio(corto, oficial):
    assert [m for m in MUNICIPIOS if ver.municipality_matches(m, corto)] == [oficial]
    assert [m for m in MUNICIPIOS if ver.municipality_matches(corto, m)] == [oficial]


def test_otura_en_las_tres_comparaciones(cfg, monkeypatch):
    """El portal escribe «Otura»; el Catastro y el nomenclátor, «Villa de Otura»."""
    xml = (
        "<app:Entidad><app:nombre>Cañada del Almirez</app:nombre>"
        "<app:municipio>Villa de Otura</app:municipio>"
        "<gml:pos>-3.63 37.09</gml:pos></app:Entidad>"
    )
    monkeypatch.setattr(nga, "http_get", lambda *a, **k: SimpleNamespace(text=xml))
    found = nga.nga_search(cfg, "El Almirez", "Otura")
    assert [i["municipio"] for i in found] == ["Villa de Otura"]

    monkeypatch.setattr(geocode, "reverse_municipality", lambda *a: "Villa de Otura")
    assert geocode.same_municipality(cfg, 37.09, -3.63, "Otura")

    fake = FakeCatastro()

    def details(ref, cfg):
        return {**fake.details(ref, cfg), "municipality": "VILLA DE OTURA"}

    monkeypatch.setattr(ver, "cadastral_ref_details", details)
    monkeypatch.setattr(ver, "cadastral_ref_to_coords", fake.coords)
    monkeypatch.setattr(ver, "local_parcel", lambda *a, **k: None)
    monkeypatch.setattr(ver, "settlement_municipalities", lambda *a: set())  # nomenclátor caído
    v = ver.validate_location(FakeCatastro.REF, municipality="Otura", surface_m2=14_000, cfg=cfg)
    assert v["ok"] and v["checks"]["municipality"] is True


@pytest.mark.parametrize(
    ("catastro_name", "listing"),
    [
        ("ANTEQUERA", "Antequera, Málaga, España"),
        ("ANTEQUERA", "Antequera (Málaga), España"),
        ("ANTEQUERA", "Antequera, Andalucía"),
        ("ANTEQUERA", "Antequera, Málaga, Andalucía, España"),
        ("ANTEQUERA", "Antequera, provincia de Málaga"),
        ("ANTEQUERA", "Antequera - Málaga"),
        ("ANTEQUERA", "Antequera – Málaga – España"),
        ("GRANADA", "Granada (capital)"),
        ("MALAGA", "Málaga, España"),
        ("VELEZ-MALAGA", "Vélez - Málaga - Málaga"),
        ("VELEZ-MALAGA", "VELEZ - MÁLAGA, España"),
        ("PEÑARROYA PUEBLONUEVO", "Peñarroya - Pueblonuevo"),
        ("ANTEQUERA", "Antequera/Málaga"),
        ("ANTEQUERA", "Antequera; Málaga"),
        ("ANTEQUERA", "Antequera — Málaga"),
        ("ANTEQUERA", "Antequera—Málaga"),
        ("ANTEQUERA", "Antequera -Málaga"),
        ("ANTEQUERA", "ANTEQUERA MALAGA"),
        ("ANTEQUERA", "Antequera provincia de Málaga"),
        ("ANTEQUERA", "Municipio de Antequera"),
        ("ANTEQUERA", "Término municipal de Antequera"),
        ("ANTEQUERA", "T.M. de Antequera, Málaga"),
        ("ANTEQUERA", "Antequera, Costa del Sol"),
        ("ANTEQUERA", "Antequera, Costa del Sol, Málaga"),
        ("ANTEQUERA", "Antequera, Málaga, Costa del Sol"),
        ("ANTEQUERA", "Antequera ciudad"),
        ("EL BORGE", "Término municipal del Borge"),
        ("MALAGA", "Málaga ciudad"),
        ("MALAGA", "Málaga (ciudad)"),
        ("VELEZ-MALAGA", "Vélez-Málaga capital"),
        ("VELEZ-MALAGA", "Vélez Málaga Málaga"),
        ("LAHIGUERA", "Higuera, La"),
        ("LAHIGUERA", "Higuera (La), Jaén"),
    ],
)
def test_lo_que_va_detras_del_municipio(catastro_name, listing):
    assert ver.municipality_matches(catastro_name, listing) is True
    assert ver.municipality_matches(listing, catastro_name) is True


@pytest.mark.parametrize(
    ("catastro_name", "listing"),
    [
        ("MALAGA", "Antequera - Málaga"),
        ("MALAGA", "Antequera, Málaga, España"),
        ("MALAGA", "provincia de Málaga"),  # no dice el municipio
        ("MALAGA", "Málaga (provincia)"),
        ("MALAGA", "Vélez - Málaga"),
        ("MALAGA", "Vélez Málaga"),
        ("MALAGA", "Antequera Málaga"),
        ("MALAGA", "Antequera/Málaga"),
        ("CORDOBA", "Priego de Córdoba"),
        ("GRANADA", "Vega de Granada"),
    ],
)
def test_la_provincia_detras_no_es_el_municipio(catastro_name, listing):
    assert ver.municipality_matches(catastro_name, listing) is False


def test_la_higuera_detras_de_otro_nombre_no_es_lahiguera():
    assert ver.municipality_matches("LA RINCONADA", "Cortijo la Higuera, La Rinconada") is True


@pytest.mark.parametrize("nucleo", ["Los Llanos de Antequera", "Estacion de Cartama",
                                    "Estacion Pizarra"])  # fmt: skip
def test_un_nucleo_con_el_nombre_de_su_municipio(cfg, monkeypatch, nucleo):
    """Los portales los ponen como municipio, y el Catastro dice solo el municipio."""
    town = NUCLEOS[nucleo].title()
    xml = (
        "<app:Entidad><app:nombre>Cerro Perdigón</app:nombre>"
        f"<app:municipio>{town}</app:municipio>"
        "<gml:pos>-4.56 37.02</gml:pos></app:Entidad>"
    )
    monkeypatch.setattr(nga, "http_get", lambda *a, **k: SimpleNamespace(text=xml))
    found = evidence.find_anchors(cfg, ["Cerro Perdigón"], nucleo, "Málaga", None, use_osm=False)
    assert [a[2] for a in found["nga"]] == ["Cerro Perdigón"]

    monkeypatch.setattr(geocode, "reverse_municipality", lambda *a: town)
    assert geocode.same_municipality(cfg, 37.02, -4.56, nucleo)

    fake = FakeCatastro()

    def details(ref, cfg):
        return {**fake.details(ref, cfg), "municipality": NUCLEOS[nucleo]}

    monkeypatch.setattr(ver, "cadastral_ref_details", details)
    monkeypatch.setattr(ver, "cadastral_ref_to_coords", fake.coords)
    monkeypatch.setattr(ver, "local_parcel", lambda *a, **k: None)
    monkeypatch.setattr(ver, "settlement_municipalities", lambda *a: set())  # nomenclátor caído
    v = ver.validate_location(FakeCatastro.REF, municipality=nucleo, surface_m2=14_000, cfg=cfg)
    assert v["ok"] and v["checks"]["municipality"] is True


@pytest.mark.parametrize(("catastro_name", "listing"), [("CALA", "La Cala, Málaga"),
                                                        ("GRANADA", "La Granada")])  # fmt: skip
def test_el_articulo_que_cambia_de_pueblo(catastro_name, listing):
    """La Cala es un núcleo de Málaga y La Granada, un pueblo de Huelva."""
    assert ver.municipality_matches(catastro_name, listing) is False


# Formas de escribir {m}, que está en la provincia {p}.
FORMAS = [
    "{m}, {p}", "{m} ({p})", "{m} - {p}", "{m} -{p}", "{m}/{p}", "{m}; {p}", "{m} — {p}",
    "{m} {p}", "{m} capital", "{m} ciudad", "{m}, Costa del Sol, {p}", "{m} provincia de {p}",
    "{m}, {p}, España", "Municipio de {m}", "Término municipal de {m}", "Paraje Uno, {m}",
]  # fmt: skip
CAPITALES = {"ALMERIA", "CADIZ", "CORDOBA", "GRANADA", "HUELVA", "JAEN", "MALAGA", "SEVILLA"}


def test_las_formas_de_escribir_no_cambian_de_municipio():
    wrong, province = [], ""
    for line in _NOMBRES.strip().split("# "):
        if not line:
            continue
        header, names = line.split("\n", 1)
        province = header.split(" (")[0]
        for name in filter(None, (" ".join(n.split()) for n in names.split(";"))):
            for forma in FORMAS:
                if forma.startswith("Paraje") and name in CAPITALES:
                    continue  # «paraje, Málaga»: ahí Málaga es la provincia
                written = forma.format(m=name, p=province)
                if ver.municipality_matches(name, written) is not True:
                    wrong.append(written)
    assert not wrong, f"{len(wrong)} formas mal: {wrong[:30]}"


# La lista oficial decide: (nombre escrito, los oficiales que puede ser).
OFICIALES = [
    ("Torre del Campo", ["TORREDELCAMPO"]),
    ("Torrecampo", ["TORRECAMPO"]),
    ("Granada, La", ["LA GRANADA DE RIOTINTO"]),
    ("La Granada", ["LA GRANADA DE RIOTINTO"]),
    ("La Granada de Río-Tinto", ["LA GRANADA DE RIOTINTO"]),
    ("Medina", ["MEDINA SIDONIA"]),
    ("Las Cabezas", ["LAS CABEZAS DE SAN JUAN"]),
    ("Rincón", ["RINCON DE LA VICTORIA"]),
    ("La Roda", ["LA RODA DE ANDALUCIA"]),
    ("Bédmar", ["BEDMAR Y GARCIEZ"]),
    ("Puerto de Santa María", ["EL PUERTO DE SANTA MARIA"]),
    ("Mijas Costa", ["MIJAS"]),
    ("Torrox Costa", ["TORROX"]),
    ("Torrenueva Costa", ["TORRENUEVA COSTA"]),
    ("Estación de Antequera", ["ANTEQUERA"]),
    ("Antequera-Málaga", ["ANTEQUERA"]),
    ("Beas", ["BEAS"]),
    ("Beas, Granada", ["BEAS DE GRANADA"]),
    ("Alhama (Granada)", ["ALHAMA DE GRANADA"]),
    ("Albanchez, Jaén", ["ALBANCHEZ DE MAGINA"]),
    ("Huércal, Almería", ["HUERCAL DE ALMERIA"]),
    ("Vélez (Málaga)", ["VELEZ MALAGA"]),
    # varios o ninguno
    ("Alhama", ["ALHAMA DE ALMERIA", "ALHAMA DE GRANADA"]),
    ("Higuera", ["HIGUERA DE CALATRAVA", "HIGUERA DE LA SIERRA"]),
    ("La Cala", []),
    ("La Cala, Málaga", []),
    ("Vega de Granada", []),
    ("Lucena, Málaga", []),
    ("La Rambla (Antequera)", ["ANTEQUERA", "LA RAMBLA"]),
    ("Lorca", []),
]


@pytest.mark.parametrize(("written", "expected"), OFICIALES)
def test_el_municipio_oficial_de_un_nombre(written, expected):
    assert sorted(municipios.municipios_oficiales(written)) == expected


def test_la_lista_del_producto_es_la_del_catastro():
    assert sorted(municipios.PROVINCIA) == sorted(MUNICIPIOS)
    counts = Counter(municipios.PROVINCIA.values())
    assert counts == {
        "ALMERIA": 103, "CADIZ": 45, "CORDOBA": 77, "GRANADA": 174,
        "HUELVA": 80, "JAEN": 97, "MALAGA": 103, "SEVILLA": 106,
    }  # fmt: skip


def test_cada_municipio_es_su_propio_oficial():
    wrong = [m for m in MUNICIPIOS if municipios.municipios_oficiales(m) != (m,)]
    assert not wrong, f"{len(wrong)} mal: {wrong[:30]}"


def test_sin_la_enye_no_se_confunde_con_otro():
    assert ver.municipality_matches("PEÑARROYA PUEBLONUEVO", "Penarroya Pueblonuevo")
    assert ver.municipality_matches("CALAÑAS", "Calanas")
    assert ver.municipality_matches("PIÑAR", "Pinar") is False  # «Pinar» es El Pinar


@pytest.mark.parametrize(("uno", "otro", "expected"), [("Lorca", "LORCA", True),
                                                       ("Ocaña", "OCAÑA", True),
                                                       ("Lorca", "Puerto Lorca", False)])  # fmt: skip
def test_fuera_de_la_lista_solo_casa_lo_igual(uno, otro, expected):
    assert ver.municipality_matches(uno, otro) is expected


@pytest.mark.parametrize(
    ("catastro_name", "listing", "expected", "asks"),
    [
        ("LA GRANADA DE RIOTINTO", "La Granada", True, False),
        ("GRANADA", "La Granada", False, False),  # los dos oficiales: no se pregunta
        ("BAENA", "Albendín", True, True),  # un núcleo: lo dice el nomenclátor
        ("ALHAMA DE GRANADA", "Alhama", True, True),  # hay dos: decide el nomenclátor
    ],
)
def test_la_validacion_y_el_nomenclator(cfg, monkeypatch, catastro_name, listing, expected, asks):
    fake = FakeCatastro()
    asked = []

    def details(ref, cfg):
        return {**fake.details(ref, cfg), "municipality": catastro_name}

    def homes(cfg, name):
        asked.append(name)
        return {catastro_name}  # un nomenclátor que diría que sí a todo

    monkeypatch.setattr(ver, "cadastral_ref_details", details)
    monkeypatch.setattr(ver, "cadastral_ref_to_coords", fake.coords)
    monkeypatch.setattr(ver, "local_parcel", lambda *a, **k: None)
    monkeypatch.setattr(ver, "settlement_municipalities", homes)
    v = ver.validate_location(FakeCatastro.REF, municipality=listing, surface_m2=14_000, cfg=cfg)
    assert v["checks"]["municipality"] is expected and v["ok"] is expected
    assert bool(asked) is asks


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("Antequera, Málaga (Málaga)", ("ANTEQUERA",)),
        ("Antequera Málaga, provincia de Málaga", ("ANTEQUERA",)),
        ("Antequera (Santa Ana)", ("ANTEQUERA",)),  # entre paréntesis, un núcleo
        ("Torre (Antequera)", ("ANTEQUERA",)),  # delante, un paraje
    ],
)
def test_la_provincia_dos_veces_y_los_parentesis(written, expected):
    assert municipios.municipios_oficiales(written) == expected


def _validacion(cfg, monkeypatch, catastro_name, listing, homes):
    """Valida la parcela falsa como si estuviera en ``catastro_name``."""
    fake = FakeCatastro()

    def details(ref, cfg):
        return {**fake.details(ref, cfg), "municipality": catastro_name}

    monkeypatch.setattr(ver, "cadastral_ref_details", details)
    monkeypatch.setattr(ver, "cadastral_ref_to_coords", fake.coords)
    monkeypatch.setattr(ver, "local_parcel", lambda *a, **k: None)
    monkeypatch.setattr(ver, "settlement_municipalities", lambda *a: homes)
    return ver.validate_location(FakeCatastro.REF, municipality=listing, surface_m2=14_000, cfg=cfg)


@pytest.mark.parametrize(
    "written",
    ["Nueva Andalucia", "Nueva Andalucía", "Nueva Andalucía, Málaga", "Nueva Andalucía - Málaga",
     "Nueva-Andalucía", "Nueva Andalucía, España", "Nueva España"],
)  # fmt: skip
def test_la_region_pegada_a_un_nombre_es_parte_de_el(written):
    """Nueva Andalucía es un núcleo de Marbella, no Nueva Carteya (Córdoba)."""
    assert municipios.municipios_oficiales(written) == ()


def test_un_nucleo_con_andalucia_en_el_nombre(cfg, monkeypatch):
    homes = {"Marbella"}
    assert _validacion(cfg, monkeypatch, "MARBELLA", "Nueva Andalucia", homes)["ok"]
    assert not _validacion(cfg, monkeypatch, "NUEVA CARTEYA", "Nueva Andalucia", homes)["ok"]


@pytest.mark.parametrize(
    "written",
    ["Antequera Andalucía", "Antequera Málaga España", "Antequera - Málaga - Andalucía",
     "Antequera - Costa del Sol - España", "Estación de Antequera - España",
     "Antequera capital España", "Antequera, Málaga Andalucía"],
)  # fmt: skip
def test_la_region_detras_de_un_municipio_sobra(written):
    assert municipios.municipios_oficiales(written) == ("ANTEQUERA",)


# Nombres con los que se conoce un municipio que la lista escribe más corto.
ALARGADOS = {
    "El Guijo": "GUIJO",
    "Guijo, El": "GUIJO",
    "Guijo (El)": "GUIJO",
    "El Guijo, Córdoba": "GUIJO",
    "El Arahal": "ARAHAL",
    "El Arahal, Sevilla": "ARAHAL",
    "La Lantejuela": "LANTEJUELA",
    "Hornos de Segura": "HORNOS",
    "Castellar de Santisteban": "CASTELLAR",
    "La Viñuela": "VIÑUELA",
    "La Viñuela, Málaga": "VIÑUELA",
    "El Padul": "PADUL",
    "Los Ogíjares": "OGIJARES",
    "Ogíjares, Los": "OGIJARES",
    "El Salar": "SALAR",
    "La Puebla de Don Fadrique": "PUEBLA DE DON FADRIQUE",
    "La Puebla de Guzmán": "PUEBLA DE GUZMAN",
}


@pytest.mark.parametrize(("written", "oficial"), ALARGADOS.items())
def test_el_nombre_largo_de_un_municipio(cfg, monkeypatch, written, oficial):
    assert [m for m in MUNICIPIOS if ver.municipality_matches(m, written)] == [oficial]
    v = _validacion(cfg, monkeypatch, oficial, written, set())  # nomenclátor caído
    assert v["ok"] and v["checks"]["municipality"] is True


def test_el_nomenclator_no_quita_el_articulo(cfg, monkeypatch):
    """El nomenclátor ignora los artículos: que conteste Cala no hace de «La Cala» ese pueblo."""
    v = _validacion(cfg, monkeypatch, "CALA", "La Cala", {"Cala"})
    assert v["checks"]["municipality"] is False and not v["ok"]


def test_lo_guardado_del_nomenclator_se_filtra_al_leerlo(cfg, monkeypatch):
    """Las listas guardadas con la regla anterior traen topónimos de otro municipio."""
    items = [{"nombre": "Lagar Uno", "tipo": "Edificación", "municipio": m, "lat": 36.8,
              "lon": -4.1} for m in ("Málaga", "Vélez-Málaga")]  # fmt: skip
    put_json(cfg, "nga:v2:LAGAR|VELEZ MALAGA|30", items)
    monkeypatch.setattr(nga, "http_get", lambda *a, **k: pytest.fail("estaba guardado"))
    found = nga.nga_search(cfg, "Lagar", "Vélez-Málaga")
    assert [i["municipio"] for i in found] == ["Vélez-Málaga"]
