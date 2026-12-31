"""Los municipios de Andalucía y la comparación de sus nombres que usa todo el programa.

Se comparan nombres enteros, nunca trozos: muchos municipios llevan dentro el nombre de
otro (Málaga y Vélez-Málaga, Baza y Cortes de Baza). Decide la lista oficial: cada nombre
escrito se lleva a su municipio y se comparan municipios.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

# Los 785, por provincia, como los escribe el Catastro (índice ATOM, dato público). Los de
# la gerencia de Jerez, que no están en el ATOM de Cádiz, van al final de esa provincia.
_LISTA = {
    "ALMERIA": """
ABLA; ABRUCENA; ADRA; ALBANCHEZ; ALBOLODUY; ALBOX; ALCOLEA; ALCONTAR; ALCUDIA DE MONTEAGUD;
ALHABIA; ALHAMA DE ALMERIA; ALICUN; ALMOCITA; ALSODUX; ANTAS; ARBOLEAS; ARMUÑA DE ALMANZORA;
BACARES; BAYARCAL; BAYARQUE; BEDAR; BEIRES; BENAHADUX; BENITAGLA; BENIZALON; BENTARIQUE;
BERJA; CANJAYAR; CANTORIA; CARBONERAS; CASTRO DE FILABRES; COBDAR; CUEVAS DEL ALMANZORA;
CHERCOS; CHIRIVEL; DALIAS; LAS TRES VILLAS; ENIX; FELIX; FINES; FIÑANA; FONDON; GADOR; LOS
GALLARDOS; GARRUCHA; GERGAL; HUECIJA; HUERCAL DE ALMERIA; HUERCAL OVERA; ILLAR; INSTINCION;
LAROYA; LAUJAR DE ANDARAX; LIJAR; LUBRIN; LUCAINENA DE LAS TORRES; LUCAR; MACAEL; MARIA;
MOJACAR; NACIMIENTO; NIJAR; OHANES; OLULA DE CASTRO; OLULA DEL RIO; ORIA; PADULES; PARTALOA;
PATERNA DEL RIO; PECHINA; PULPI; PURCHENA; RAGOL; RIOJA; ROQUETAS DE MAR; SANTA CRUZ DE
MARCHENA; SANTA FE DE MONDUJAR; SENES; SERON; SIERRO; SOMONTIN; SORBAS; SUFLI; TABERNAS;
TABERNO; TAHAL; TERQUE; TIJOLA; TURRE; TURRILLAS; ULEILA DEL CAMPO; URRACAL; VELEFIQUE;
VELEZ BLANCO; VELEZ RUBIO; VERA; VIATOR; VICAR; ZURGENA; EL EJIDO; LA MOJONERA; BALANEGRA;
ALMERIA
""",
    "CADIZ": """
ALCALA DE LOS GAZULES; ALCALA DEL VALLE; ALGECIRAS; ALGODONALES; BARBATE; LOS BARRIOS;
BENAOCAZ; EL BOSQUE; CASTELLAR DE LA FRONTERA; CONIL DE LA FRONTERA; CHICLANA DE LA
FRONTERA; CHIPIONA; EL GASTOR; GRAZALEMA; JIMENA DE LA FRONTERA; LA LINEA DE LA CONCEPCION;
MEDINA SIDONIA; OLVERA; PATERNA DE RIVERA; EL PUERTO DE SANTA MARIA; PUERTO REAL; PUERTO
SERRANO; ROTA; SAN FERNANDO; SANLUCAR DE BARRAMEDA; SAN ROQUE; SETENIL DE LAS BODEGAS;
TARIFA; TORRE ALHAQUIME; TREBUJENA; UBRIQUE; VEJER DE LA FRONTERA; VILLALUENGA DEL ROSARIO;
ZAHARA; BENALUP CASAS VIEJAS; SAN MARTIN DEL TESORILLO; CADIZ; ALGAR; ARCOS DE LA FRONTERA;
BORNOS; ESPERA; JEREZ DE LA FRONTERA; PRADO DEL REY; SAN JOSE DEL VALLE; VILLAMARTIN
""",
    "CORDOBA": """
ADAMUZ; AGUILAR DE LA FRONTERA; ALCARACEJOS; ALMEDINILLA; ALMODOVAR DEL RIO; AÑORA; BAENA;
BELALCAZAR; BELMEZ; BENAMEJI; BLAZQUEZ; BUJALANCE; CABRA; CAÑETE DE LAS TORRES; CARCABUEY;
CARDEÑA; LA CARLOTA; EL CARPIO; CASTRO DEL RIO; CONQUISTA; DOÑA MENCIA; DOS TORRES; ENCINAS
REALES; ESPEJO; ESPIEL; FERNAN NUÑEZ; FUENTE LA LANCHA; FUENTE OBEJUNA; FUENTE PALMERA;
FUENTE TOJAR; LA GRANJUELA; GUADALCAZAR; GUIJO; HINOJOSA DEL DUQUE; HORNACHUELOS; IZNAJAR;
LUCENA; LUQUE; MONTALBAN DE CORDOBA; MONTEMAYOR; MONTILLA; MONTORO; MONTURQUE; MORILES;
NUEVA CARTEYA; OBEJO; PALENCIANA; PALMA DEL RIO; PEDRO ABAD; PEDROCHE; PEÑARROYA
PUEBLONUEVO; POSADAS; POZOBLANCO; PRIEGO DE CORDOBA; PUENTE GENIL; LA RAMBLA; RUTE; SAN
SEBASTIAN DE LOS BALLESTER; SANTAELLA; SANTA EUFEMIA; TORRECAMPO; VALENZUELA; VALSEQUILLO;
LA VICTORIA; VILLA DEL RIO; VILLAFRANCA DE CORDOBA; VILLAHARTA; VILLANUEVA DE CORDOBA;
VILLANUEVA DEL DUQUE; VILLANUEVA DEL REY; VILLARALTO; VILLAVICIOSA DE CORDOBA; EL VISO;
ZUHEROS; FUENTE CARRETEROS; LA GUIJARROSA; CORDOBA
""",
    "GRANADA": """
AGRON; ALAMEDILLA; ALBOLOTE; ALBONDON; ALBUÑAN; ALBUÑOL; ALBUÑUELAS; ALDEIRE; ALFACAR;
ALGARINEJO; ALHAMA DE GRANADA; ALHENDIN; ALICUN DE ORTEGA; ALMEGIJAR; ALMUÑECAR; ALQUIFE;
VEGAS DEL GENIL; ARENAS DEL REY; ARMILLA; ATARFE; BAZA; BEAS DE GRANADA; BEAS DE GUADIX;
BENALUA; BENALUA DE LAS VILLAS; BENAMAUREL; BERCHULES; BUBION; BUSQUISTAR; CACIN; CADIAR;
CAJAR; CALICASAS; CAMPOTEJAR; CANILES; CAÑAR; CAPILEIRA; CARATAUNAS; CASTARAS; CASTILLEJAR;
CASTRIL; CENES DE LA VEGA; CIJUELA; COGOLLOS DE GUADIX; COGOLLOS DE LA VEGA; COLOMERA;
VILLAMENA; CORTES DE BAZA; CORTES Y GRAENA; CULLAR; CULLAR VEGA; VALLE DEL ZALABI;
CHAUCHINA; CHIMENEAS; LECRIN; CHURRIANA DE LA VEGA; DARRO; DEHESAS DE GUADIX; DEIFONTES;
DIEZMA; DILAR; DOLAR; DUDAR; DURCAL; ESCUZAR; FERREIRA; FONELAS; FORNES; FREILA; FUENTE
VAQUEROS; LAS GABIAS; GALERA; GOBERNADOR; GOJAR; GOR; GORAFE; GUADAHORTUNA; GUADIX; LOS
GUAJARES; GUALCHOS; GUEJAR SIERRA; GUEVEJAR; HUELAGO; HUENEJA; HUESCAR; HUETOR DE SANTILLAN;
HUETOR TAJAR; HUETOR VEGA; ILLORA; EL PINAR; ITRABO; IZNALLOZ; JATAR; JAYENA; JEREZ DEL
MARQUESADO; JETE; JUN; JUVILES; LA CALAHORRA; LACHAR; LANJARON; LANTEIRA; NEVADA; LENTEGI;
LOBRAS; LOJA; LUGROS; LUJAR; LA MALAHA; MARACENA; MARCHAL; ALPUJARRA DE LA SIERRA; EL VALLE;
MOCLIN; MOLVIZAR; MONACHIL; MONTEFRIO; MONTEJICAR; MONTILLANA; MORALEDA DE ZAFAYONA;
MORELABOR; MOTRIL; MURTAS; NIGUELAS; NIVAR; OGIJARES; ORCE; ORGIVA; OTIVAR; VILLA DE OTURA;
PADUL; PAMPANEIRA; PEDRO MARTINEZ; PELIGROS; LA PEZA; PINOS GENIL; PINOS PUENTE; PIÑAR; LA
TAHA; POLICAR; POLOPOS; PORTUGOS; PUEBLA DE DON FADRIQUE; PULIANAS; PURULLENA; QUENTAR;
RUBITE; SALAR; SALOBREÑA; SANTA CRUZ DEL COMERCIO; SANTA FE; SOPORTUJAR; SORVILAN; TORRE
CARDELA; TORVIZCON; TREVELEZ; TURON; UGIJAR; VALOR; VELEZ DE BENAUDALLA; VENTAS DE HUELMA;
VILLANUEVA DE LAS TORRES; VILLANUEVA MESIA; VIZNAR; ZAFARRAYA; LA ZUBIA; ZUJAR; CUEVAS DEL
CAMPO; ZAGRA; VALDERRUBIO; DEHESAS VIEJAS; DOMINGO PEREZ DE GRANADA; TORRENUEVA COSTA;
GRANADA
""",
    "HUELVA": """
ALAJAR; ALJARAQUE; EL ALMENDRO; ALMONASTER LA REAL; ALMONTE; ALOSNO; ARACENA; AROCHE;
ARROYOMOLINOS DE LEON; AYAMONTE; BEAS; BERROCAL; BOLLULLOS PAR DEL CONDADO; BONARES; CABEZAS
RUBIAS; CALA; CALAÑAS; EL CAMPILLO; CAMPOFRIO; CAÑAVERAL DE LEON; CARTAYA; CASTAÑO DEL
ROBLEDO; EL CERRO DE ANDEVALO; CORTECONCEPCION; CORTEGANA; CORTELAZOR; CUMBRES DE ENMEDIO;
CUMBRES DE SAN BARTOLOME; CUMBRES MAYORES; CHUCENA; ENCINASOLA; ESCACENA DEL CAMPO;
FUENTEHERIDOS; GALAROZA; GIBRALEON; LA GRANADA DE RIOTINTO; EL GRANADO; HIGUERA DE LA
SIERRA; HINOJALES; HINOJOS; ISLA CRISTINA; JABUGO; LEPE; LINARES DE LA SIERRA; LUCENA DEL
PUERTO; MANZANILLA; LOS MARINES; MINAS DE RIOTINTO; MOGUER; LA NAVA; NERVA; NIEBLA; LA PALMA
DEL CONDADO; PALOS DE LA FRONTERA; PATERNA DEL CAMPO; PAYMOGO; PUEBLA DE GUZMAN; PUERTO
MORAL; ROCIANA DEL CONDADO; ROSAL DE LA FRONTERA; SAN BARTOLOME DE LA TORRE; SAN JUAN DEL
PUERTO; SANLUCAR DE GUADIANA; SAN SILVESTRE DE GUZMAN; SANTA ANA LA REAL; SANTA BARBARA DE
CASA; SANTA OLALLA DEL CALA; TRIGUEROS; VALDELARCO; VALVERDE DEL CAMINO; VILLABLANCA;
VILLALBA DEL ALCOR; VILLANUEVA DE LAS CRUCES; VILLANUEVA DE LOS CASTILLEJOS; VILLARRASA;
ZALAMEA LA REAL; ZUFRE; PUNTA UMBRIA; LA ZARZA PERRUNAL; HUELVA
""",
    "JAEN": """
ALBANCHEZ DE MAGINA; ALCALA LA REAL; ALCAUDETE; ALDEAQUEMADA; ANDUJAR; ARJONA; ARJONILLA;
ARQUILLOS; BAEZA; BAILEN; BAÑOS DE LA ENCINA; BEAS DE SEGURA; BEDMAR Y GARCIEZ; BEGIJAR;
BELMEZ DE LA MORALEDA; BENATAE; CABRA DEL SANTO CRISTO; CAMBIL; CAMPILLO DE ARENAS; CANENA;
CARBONEROS; CARCHELES; LA CAROLINA; CASTELLAR; CASTILLO DE LOCUBIN; CAZALILLA; CAZORLA;
CHICLANA DE SEGURA; CHILLUEVAR; ESCAÑUELA; ESPELUY; FRAILES; FUENSANTA DE MARTOS; FUERTE DEL
REY; GENAVE; LA GUARDIA DE JAEN; GUARROMAN; LAHIGUERA; HIGUERA DE CALATRAVA; HINOJARES;
HORNOS; HUELMA; HUESA; IBROS; LA IRUELA; IZNATORAF; JABALQUINTO; JAMILENA; JIMENA; JODAR;
LARVA; LINARES; LOPERA; LUPION; MANCHA REAL; MARMOLEJO; MARTOS; MENGIBAR; MONTIZON; NAVAS DE
SAN JUAN; NOALEJO; ORCERA; PEAL DE BECERRO; PEGALAJAR; PORCUNA; POZO ALCON; PUENTE DE
GENAVE; LA PUERTA DE SEGURA; QUESADA; RUS; SABIOTE; SANTA ELENA; SANTIAGO DE CALATRAVA;
SANTIAGO PONTONES; SANTISTEBAN DEL PUERTO; SANTO TOME; SEGURA DE LA SIERRA; SILES; SORIHUELA
DEL GUADALIMAR; TORREBLASCOPEDRO; TORREDELCAMPO; TORREDONJIMENO; TORREPEROGIL; TORRES;
TORRES DE ALBANCHEZ; UBEDA; VALDEPEÑAS DE JAEN; VILCHES; VILLACARRILLO; VILLANUEVA DE LA
REINA; VILLANUEVA DEL ARZOBISPO; VILLARDOMPARDO; LOS VILLARES; VILLATORRES; VILLARRODRIGO;
ARROYO DEL OJANCO; JAEN
""",
    "MALAGA": """
ALAMEDA; ALCAUCIN; ALFARNATE; ALFARNATEJO; ALGARROBO; ALGATOCIN; ALHAURIN DE LA TORRE;
ALHAURIN EL GRANDE; ALMACHAR; ALMARGEN; ALMOGIA; ALORA; ALOZAINA; ALPANDEIRE; ANTEQUERA;
ARCHEZ; ARCHIDONA; ARDALES; ARENAS; ARRIATE; ATAJATE; BENADALID; BENAHAVIS; BENALAURIA;
BENALMADENA; BENAMARGOSA; BENAMOCARRA; BENAOJAN; BENARRABA; EL BORGE; EL BURGO; CAMPILLOS;
CANILLAS DE ACEITUNO; CANILLAS DE ALBAIDA; CAÑETE LA REAL; CARRATRACA; CARTAJIMA; CARTAMA;
CASABERMEJA; CASARABONELA; CASARES; COIN; COLMENAR; COMARES; COMPETA; CORTES DE LA FRONTERA;
CUEVAS BAJAS; CUEVAS DEL BECERRO; CUEVAS DE SAN MARCOS; CUTAR; ESTEPONA; FARAJAN;
FRIGILIANA; FUENGIROLA; FUENTE DE PIEDRA; GAUCIN; GENALGUACIL; GUARO; HUMILLADERO; IGUALEJA;
ISTAN; IZNATE; JIMERA DE LIBAR; JUBRIQUE; JUZCAR; MACHARAVIAYA; MANILVA; MARBELLA; MIJAS;
MOCLINEJO; MOLLINA; MONDA; MONTEJAQUE; NERJA; OJEN; PARAUTA; PERIANA; PIZARRA; PUJERRA;
RINCON DE LA VICTORIA; RIOGORDO; RONDA; SALARES; SAYALONGA; SEDELLA; SIERRA DE YEGUAS; TEBA;
TOLOX; TORROX; TOTALAN; VALLE DE ABDALAJIS; VELEZ MALAGA; VILLANUEVA DE ALGAIDAS; VILLANUEVA
DEL ROSARIO; VILLANUEVA DEL TRABUCO; VILLANUEVA DE TAPIA; VIÑUELA; YUNQUERA; MONTECORTO;
VILLANUEVA DE LA CONCEPCION; TORREMOLINOS; SERRATO; MALAGA
""",
    "SEVILLA": """
AGUADULCE; ALANIS; ALBAIDA DEL ALJARAFE; ALCALA DE GUADAIRA; ALCALA DEL RIO; ALCOLEA DEL
RIO; LA ALGABA; ALGAMITAS; ALMADEN DE LA PLATA; ALMENSILLA; ARAHAL; AZNALCAZAR; AZNALCOLLAR;
BADOLATOSA; BENACAZON; BOLLULLOS DE LA MITACION; BORMUJOS; BRENES; BURGUILLOS; LAS CABEZAS
DE SAN JUAN; CAMAS; LA CAMPANA; CANTILLANA; CARMONA; CARRION DE LOS CESPEDES; CASARICHE;
CASTILBLANCO DE LOS ARROYOS; CASTILLEJA DE GUZMAN; CASTILLEJA DE LA CUESTA; CASTILLEJA DEL
CAMPO; EL CASTILLO DE LAS GUARDAS; CAZALLA DE LA SIERRA; CONSTANTINA; CORIA DEL RIO; CORIPE;
EL CORONIL; LOS CORRALES; DOS HERMANAS; ECIJA; ESPARTINAS; ESTEPA; FUENTES DE ANDALUCIA; EL
GARROBO; GELVES; GERENA; GILENA; GINES; GUADALCANAL; GUILLENA; HERRERA; HUEVAR DEL ALJARAFE;
LANTEJUELA; LEBRIJA; LORA DE ESTEPA; LORA DEL RIO; LA LUISIANA; EL MADROÑO; MAIRENA DEL
ALCOR; MAIRENA DEL ALJARAFE; MARCHENA; MARINALEDA; MARTIN DE LA JARA; LOS MOLARES;
MONTELLANO; MORON DE LA FRONTERA; LAS NAVAS DE LA CONCEPCION; OLIVARES; OSUNA; LOS PALACIOS
Y VILLAFRANCA; PALOMARES DEL RIO; PARADAS; PEDRERA; EL PEDROSO; PEÑAFLOR; PILAS; PRUNA; LA
PUEBLA DE CAZALLA; LA PUEBLA DE LOS INFANTES; LA PUEBLA DEL RIO; EL REAL DE LA JARA; LA
RINCONADA; LA RODA DE ANDALUCIA; EL RONQUILLO; EL RUBIO; SALTERAS; SAN JUAN DE AZNALFARACHE;
SANLUCAR LA MAYOR; SAN NICOLAS DEL PUERTO; SANTIPONCE; EL SAUCEJO; TOCINA; TOMARES; UMBRETE;
UTRERA; VALENCINA DE LA CONCEPCION; VILLAMANRIQUE DE LA CONDESA; VILLANUEVA DEL ARISCAL;
VILLANUEVA DEL RIO Y MINAS; VILLANUEVA DE SAN JUAN; VILLAVERDE DEL RIO; EL VISO DEL ALCOR;
CAÑADA ROSAL; ISLA MAYOR; EL CUERVO DE SEVILLA; EL PALMAR DE TROYA; SEVILLA
""",
}

# Municipio oficial → su provincia.
PROVINCIA = {
    " ".join(nombre.split()): provincia
    for provincia, nombres in _LISTA.items()
    for nombre in nombres.split(";")
}

# Otros nombres enteros del mismo municipio que la lista no permite deducir: como lo
# abrevia, lo corta o lo llamaba antes un registro, con el artículo que se le pone al
# hablar, o un núcleo que se anuncia en su lugar.
_OTROS_NOMBRES = {
    "PALMA CDO LA": "LA PALMA DEL CONDADO",
    "SAN JOSE LA RINCONADA": "LA RINCONADA",
    "SAN SEBASTIAN DE LOS BALLESTEROS": "SAN SEBASTIAN DE LOS BALLESTER",
    "LOS BLAZQUEZ": "BLAZQUEZ",
    "EL GUIJO": "GUIJO",
    "EL ARAHAL": "ARAHAL",
    "LA LANTEJUELA": "LANTEJUELA",
    "HORNOS DE SEGURA": "HORNOS",
    "CASTELLAR DE SANTISTEBAN": "CASTELLAR",
    "LA VIÑUELA": "VIÑUELA",
    "EL PADUL": "PADUL",
    "LOS OGIJARES": "OGIJARES",
    "EL SALAR": "SALAR",
    "LA PUEBLA DE DON FADRIQUE": "PUEBLA DE DON FADRIQUE",
    "LA PUEBLA DE GUZMAN": "PUEBLA DE GUZMAN",
    "CULLAR BAZA": "CULLAR",
    "OTURA": "VILLA DE OTURA",
    "FUENTE PIEDRA": "FUENTE DE PIEDRA",
    "CUEVAS DE ALMANZORA": "CUEVAS DEL ALMANZORA",
    "ZAHARA DE LA SIERRA": "ZAHARA",
    "LLANOS DE ANTEQUERA": "ANTEQUERA",
    "LOS LLANOS DE ANTEQUERA": "ANTEQUERA",
}

_ARTICULOS = ("EL", "LA", "LOS", "LAS")
# «Granada, La» y «Rinconada (La)» son «La Granada» y «La Rinconada».
_ARTICULO_DETRAS = re.compile(
    r"([^(),;/|]+?)\s*(?:,\s*(EL|LA|LOS|LAS)(?=\s*(?:$|[(),;/|—–-]))|\(\s*(EL|LA|LOS|LAS)\s*\))"
)
# «Málaga (provincia)» nombra la provincia, no el municipio.
_ES_PROVINCIA = re.compile(r"(\w+)\s*\(\s*PROVINCIA\s*\)")
# Lo genérico que se escribe delante o detrás de un nombre y no es parte de él.
_DELANTE = re.compile(
    r"^(?:ESTACION(?: DEL?)?|(?:TERMINO(?: MUNICIPAL)?|MUNICIPIO|T ?M) DEL?"
    r"|(?:TERRENO|FINCA|PARCELA|SUELO)\b.*\bEN)\b"
)
_DETRAS = re.compile(
    r"\b(?:ESTACION|COSTA(?: DEL SOL| TROPICAL| DE LA LUZ| DE ALMERIA)?|AXARQUIA|CAPITAL"
    rf"|CIUDAD|PROVINCIA(?: DE (?P<provincia>{'|'.join(_LISTA)}))?)$"
)
# La región o el país solo sobran si van aparte: «Nueva Andalucía» es un nombre entero.
_REGION = re.compile(r"\b(?:ANDALUCIA|ESPAÑA|ESPANA)$")


def _llano(nombre: str) -> str:
    """En mayúsculas y sin tildes; la ñ se queda."""
    s = unicodedata.normalize("NFKD", (nombre or "").upper())
    s = "".join(c for c in s if c == "\u0303" or not unicodedata.combining(c))
    s = unicodedata.normalize("NFC", s)
    s = _ES_PROVINCIA.sub(r"PROVINCIA DE \1", s)
    return _ARTICULO_DETRAS.sub(r"\2\3 \1", s)


def _palabras(texto: str) -> list[str]:
    return re.findall(r"[A-ZÑ0-9]+", texto)


def palabras_municipio(nombre: str) -> list[str]:
    """Las palabras del nombre, sin tildes ni signos y con el artículo delante."""
    return _palabras(_llano(nombre))


def clave_municipio(nombre: str) -> str:
    """El nombre sin tildes, signos ni espacios y con el artículo delante."""
    return "".join(palabras_municipio(nombre))


def _sin_articulo(palabras: list[str]) -> list[str]:
    return palabras[1:] if palabras[:1] and palabras[0] in _ARTICULOS else palabras


def _indices() -> tuple[dict[str, str], list[tuple[list[str], str]]]:
    """Para buscar un nombre: entero (clave → oficial) y por sus primeras palabras."""
    sin_articulo = {"".join(_sin_articulo(_palabras(m))) for m in PROVINCIA}
    escritos = []
    for oficial in PROVINCIA:
        escritos.append((_palabras(oficial), oficial))
        # Sin la ñ también vale, salvo que así sea otro: «Pinar» no es Piñar, es El Pinar.
        llano = oficial.replace("Ñ", "N")
        if llano != oficial and llano not in sin_articulo:
            escritos.append((_palabras(llano), oficial))
    enteros = {"".join(palabras): oficial for palabras, oficial in escritos}
    enteros.update((clave_municipio(otro), oficial) for otro, oficial in _OTROS_NOMBRES.items())
    return enteros, escritos


_ENTEROS, _ESCRITOS = _indices()


def _va_aparte(antes: str) -> bool:
    """¿Lo que precede a «Andalucía» o «España» está completo sin ellas?"""
    return (
        not antes
        or antes.split()[-1] in _LISTA
        or bool(_DETRAS.search(antes) or _REGION.search(antes))
        or "".join(_DELANTE.sub("", antes).split()) in _ENTEROS
    )


def _sin_genericos(trozo: str) -> tuple[list[str], str]:
    """Las palabras de un trozo sin lo genérico, y la provincia si la nombraba."""
    s, provincia = " ".join(_palabras(trozo)), ""
    while True:
        m = _DETRAS.search(s)
        if m:
            provincia = m["provincia"] or provincia
            s = s[: m.start()].strip()
            continue
        m = _REGION.search(s)
        if m and _va_aparte(s[: m.start()].strip()):
            s = s[: m.start()].strip()
            continue
        resto = _DELANTE.sub("", s).strip()
        if resto == s:
            return s.split(), provincia
        s = resto


def _buscar(palabras: list[str], provincia: str) -> set[str]:
    """Los oficiales que pueden ser esas palabras, solo en ``provincia`` si se da."""
    if not _sin_articulo(palabras):
        return set()

    def vale(oficial: str) -> bool:
        return not provincia or PROVINCIA[oficial] == provincia

    entero = "".join(palabras)
    # Entero, o «Beas, Granada» = «Beas de Granada».
    for clave in (entero, f"{entero}DE{provincia}" if provincia else entero):
        if clave in _ENTEROS and vale(_ENTEROS[clave]):
            return {_ENTEROS[clave]}
    # Las primeras palabras; sin artículo vale también el que lo lleva.
    n = len(palabras)
    con_articulo = palabras[0] in _ARTICULOS
    return {
        oficial
        for escrito, oficial in _ESCRITOS
        if vale(oficial)
        and (
            escrito[:n] == palabras or (not con_articulo and _sin_articulo(escrito)[:n] == palabras)
        )
    }


@lru_cache(maxsize=2048)
def municipios_oficiales(nombre: str) -> tuple[str, ...]:
    """El municipio andaluz de un nombre: ``(oficial,)``, las opciones si hay varias o ``()``.

    Primero el que es igual entero. Si no, se quitan los paréntesis, la provincia del final
    y lo genérico («Estación de…», «… Costa») y se repite; y si tampoco, los que empiezan
    por esas palabras, mirando solo la provincia si el nombre la trae. De «paraje,
    municipio» y «paraje (municipio)» queda el municipio.
    """
    s = _llano(nombre)
    entero = "".join(_palabras(s))
    if entero in _ENTEROS:
        return (_ENTEROS[entero],)
    provincia = ""
    fuera, dentro = [], []
    # Los trozos pares van fuera de paréntesis; los impares, dentro.
    for i, parte in enumerate(re.split(r"\(([^()]*)\)", s)):
        for trozo in re.split(r"[(),;/|]", parte):
            palabras, nombrada = _sin_genericos(trozo)
            provincia = nombrada or provincia
            if palabras:
                (dentro if i % 2 else fuera).append(palabras)
    # La provincia: entre paréntesis, como trozo del final («…, Málaga») o pegada («… Málaga»).
    if dentro and " ".join(dentro[-1]) in _LISTA:
        provincia = " ".join(dentro.pop())
    if len(fuera) > 1 and " ".join(fuera[-1]) in _LISTA:
        if provincia in ("", " ".join(fuera[-1])):
            provincia = " ".join(fuera.pop())
    # «Vélez Málaga capital» es un nombre entero: ahí «Málaga» no es la provincia. En
    # «Priego de Córdoba» y «La Granada» tampoco.
    ultimo = fuera[-1] if fuera else []
    if (
        len(ultimo) > 1
        and "".join(ultimo) not in _ENTEROS
        and ultimo[-1] in _LISTA
        and provincia in ("", ultimo[-1])
        and ultimo[-2] not in ("DE", "DEL", *_ARTICULOS)
    ):
        provincia = ultimo[-1]
        fuera[-1] = ultimo[:-1]
    delante = _buscar(fuera[-1], provincia) if fuera else set()
    detras = _buscar(dentro[-1], provincia) if dentro else set()
    if len(delante) != 1 and len(detras) == 1:  # «paraje (municipio)»
        return tuple(detras)
    # Dos municipios enteros y distintos: no se elige. Lo demás entre paréntesis se ignora.
    if detras and "".join(dentro[-1]) in _ENTEROS:
        delante |= detras
    return tuple(sorted(delante or detras))


def municipio_oficial(nombre: str) -> str | None:
    """El municipio andaluz de un nombre, o None si no está en la lista o hay varios."""
    opciones = municipios_oficiales(nombre)
    return opciones[0] if len(opciones) == 1 else None


def municipio_exacto(nombre: str) -> str | None:
    """El municipio que se llama justo así, sin mirar tildes, ñ ni dónde va el artículo."""
    clave = clave_municipio(nombre)
    oficial = _ENTEROS.get(clave)
    if oficial and clave_municipio(oficial).replace("Ñ", "N") == clave.replace("Ñ", "N"):
        return oficial
    return None


def trozos_municipio(nombre: str) -> tuple[list[str], str]:
    """Los nombres que puede haber en uno compuesto, y su provincia si la dice al final.

    «Albendín, Córdoba» es Albendín, en Córdoba. Si hay municipios enteros, solo esos: en
    «San José, Níjar» no vale otro San José. El guion separa si a un lado hay un municipio;
    si no, es parte del nombre («Hernán-Valle»).
    """
    s = _llano(nombre)
    trozos, provincia = [], ""
    for parte in re.split(r"[(),;/|]", s):
        piezas, junto = re.split(r"[-–—]", parte), municipio_oficial(parte)
        if len(piezas) > 1 and junto:  # «Vélez-Málaga», «Antequera - Málaga»
            piezas = [junto]
        elif not any(municipio_oficial(p) for p in piezas):
            piezas = [parte]
        for pieza in piezas:
            propias, nombrada = _sin_genericos(pieza)
            provincia = nombrada or provincia
            if propias:
                trozos.append(" ".join(_palabras(pieza)))
    if len(trozos) > 1 and trozos[-1] in _LISTA:
        provincia = trozos.pop()
    enteros = {t: PROVINCIA[m] for t in trozos if (m := municipio_exacto(t))}
    enteros = {t: p for t, p in enteros.items() if provincia in ("", p)}
    # En «Málaga, Antequera» la provincia va delante.
    solo = [t for t in enteros if t not in [p for o, p in enteros.items() if o != t]]
    if solo or len(trozos) > 1 or provincia:
        return solo or trozos or [nombre], provincia
    return [nombre], ""


def municipality_matches(uno: str, otro: str) -> bool | None:
    """¿Son el mismo municipio? None si falta alguno de los dos.

    Con los dos en la lista, decide el oficial; si no, solo si están escritos igual.
    """
    if not all(_sin_articulo(_palabras(_llano(n))) for n in (uno, otro)):
        return None
    oficial_a, oficial_b = municipio_oficial(uno), municipio_oficial(otro)
    if oficial_a and oficial_b:
        return oficial_a == oficial_b
    return clave_municipio(uno) == clave_municipio(otro)


# ── El municipio que dice el texto ───────────────────────────────────

_TERMINO = r"(?:TERMINO(?: MUNICIPAL)?|MUNICIPIO)"
_NUCLEO = rf"(?:{_TERMINO}|LOCALIDAD|PUEBLO|CIUDAD)"
_SITUADA = (
    r"(?:(?:SITUAD|UBICAD|SIT|LOCALIZAD|ENCLAVAD|EMPLAZAD|RADICAD)[OA]S?"
    r"|SE (?:ENCUENTRAN?|UBICAN?|SITUAN?|LOCALIZAN?))"
)
# El nombre acaba ahí: «en Ronda Norte» y «en Olivares centenarios» no son municipios.
_ACABA = r"(?=\s*(?:[^\w\s]|$|(?:Y|E|CON|A|EN|QUE|DE CABIDA|DE EXTENSION|PROVINCIA)\b))"
# En la misma frase, delante: lo que está ahí es otra cosa y no la finca.
_OTRO_SUJETO = re.compile(
    r"\b(?:AGENCIA|INMOBILIARIA|OFICINAS?|EMPRESA|SOCIEDAD|DESPACHO|TIENDA|SEDE|DOMICILIO"
    r"|VECIN[OA]S?|REGISTRO|NOTARI[OA]|CARRETERA|AUTOVIA|ESTACION|PLAYAS?|AEROPUERTO|HOSPITAL"
    r"|COLEGIO|INSTITUTO|COOPERATIVA|ALMAZARA|FABRICA|LIND\w+|COLIND\w+|LIMITROFE|CERCAN\w*"
    r"|CERCA|PROXIM\w+|JUNTO|OTR[AO]S?|TAMBIEN)\b"
)


def _escrito(nombre: str) -> str:
    return r"[\s-]+".join(nombre.split())


@lru_cache(maxsize=16)
def _sitios(provincia: str) -> tuple[re.Pattern, re.Pattern, re.Pattern]:
    """Patrones de «en el término de X», «situada en X» y «situada entre X y…»."""
    de_ahi = [m for m in PROVINCIA if PROVINCIA[m] == provincia]
    de_ahi += [otro for otro, m in _OTROS_NOMBRES.items() if PROVINCIA[m] == provincia]
    x, todos = (
        "|".join(_escrito(m) for m in sorted(names, key=len, reverse=True))
        for names in (de_ahi, [*PROVINCIA, *_OTROS_NOMBRES])
    )
    return (
        re.compile(rf"\bEN (?:EL )?{_TERMINO} DE ({todos})\b{_ACABA}"),
        re.compile(rf"\b{_SITUADA} EN (?P<de>(?:(?:EL|LA) )?{_NUCLEO} DE )?({x})\b{_ACABA}"),
        re.compile(rf"\b{_SITUADA} ENTRE ({x})\b(?: Y ({x})\b)?{_ACABA}"),
    )


def municipios_del_texto(texto: str, municipio: str) -> list[str]:
    """Otros municipios donde el texto sitúa la finca; ``[]`` si no los hay.

    El portal a veces pone el municipio de al lado o la capital. Solo cuenta lo que dice
    dónde está la finca («en el término de X», «situada en X»), no lo que queda cerca, y
    solo si el texto no nombra también el del anuncio: entonces no se contradicen. De otra
    provincia, solo «en el término de X»: hay parajes que se llaman como un pueblo. El nombre
    de una capital a secas suele ser el de la provincia: hace falta «la localidad de Granada».
    """
    propio = municipio_oficial(municipio)
    if not (propio and texto):
        return []
    s = re.sub(r"\s+", " ", _llano(texto))
    if propio not in _LISTA and re.search(rf"\b{_escrito(propio)}\b", s):
        return []
    termino, situada, entre = _sitios(PROVINCIA[propio])
    hallados: list[str] = []
    for patron in (termino, situada, entre):
        for m in patron.finditer(s):
            frase = re.split(r"[.!?](?!\d)", s[: m.start()])[-1]  # el portal quita espacios
            if _OTRO_SUJETO.search(frase):
                continue
            for nombre in filter(None, m.groups()[1 if patron is situada else 0 :]):
                oficial = _ENTEROS["".join(_palabras(nombre))]
                if patron is not termino and oficial in _LISTA and not m.groupdict().get("de"):
                    continue
                hallados.append(oficial)
    hallados = list(dict.fromkeys(hallados))
    return [] if propio in hallados else hallados
