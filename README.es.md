# ☀️ Solar Land Scout

**Pre-cribado de terrenos para plantas solares fotovoltaicas en Andalucía, con datos oficiales y abiertos.**

[![CI](https://github.com/AlbertoLatorreMoreno/solar-land-scout/actions/workflows/ci.yml/badge.svg)](https://github.com/AlbertoLatorreMoreno/solar-land-scout/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue)
[![Licencia: MIT](https://img.shields.io/badge/licencia-MIT-green)](LICENSE)
[![Demo](https://img.shields.io/badge/demo-en%20vivo-6366f1)](https://albertolatorremoreno.github.io/solar-land-scout/)

🇬🇧 [Read in English](README.md) · 🗺️ [Demo en vivo](https://albertolatorremoreno.github.io/solar-land-scout/) · 📐 [Metodología](docs/METODOLOGIA.md)

![Mapa con la red eléctrica oficial de Andalucía y las parcelas de la demo](docs/img/map.jpg)

Buscar suelo para una planta solar obliga a comprobar, parcela a parcela, lo
que un anuncio nunca cuenta: a qué distancia está la subestación más cercana,
si cae dentro de un espacio protegido, qué pendiente tiene, cuánta energía
produciría. Solar Land Scout hace ese primer filtro de forma automática: siete
criterios con datos oficiales y abiertos, una **puntuación de 0 a 100** y un
veredicto (**VIABLE / REVISAR / DESCARTAR**) explicado criterio a criterio.

**Lo difícil es saber qué parcela es.** Los anuncios casi nunca lo dicen: su punto
suele ser el centro del pueblo, y la pendiente o la distancia a la red serían las
de otro terreno. El **verificador de ubicación** compara el anuncio con todas las
parcelas catastrales del municipio y, si ninguna destaca, pide más pistas a un
agente (Claude Code con un servidor MCP local). El agente propone; el código
comprueba y decide. En la duda no elige: una parcela equivocada es peor que ninguna.

| El mismo terreno, anunciado de cuatro formas | Qué hace el verificador |
|---|---|
| Cita su polígono y su parcela, y todo lo demás cuadra | ✔ La acepta |
| No la cita, pero da la superficie al metro y el punto aproximado del portal está cerca | ✔ La acepta |
| Ese mismo anuncio, citando una parcela que no existe | ✋ No decide: propone tres |
| Solo dice el paraje y «unas 2 hectáreas» | ✋ No decide: propone tres |

Es lo que responde el motor real en un municipio inventado. La
[pestaña **Localizador** de la demo](https://albertolatorremoreno.github.io/solar-land-scout/?view=locator)
enseña las pruebas de cada decisión; los [resultados reales](docs/BENCHMARK.md) se
miden con subastas de terrenos y anuncios de portales.

![Pestaña Localizador: un anuncio, lo que se lee en él y las tres parcelas más probables](docs/img/locator.jpg)

## Lo más destacado

- **El agente hace un solo trabajo, el que las reglas no pueden terminar.** Relaciona
  los lugares del anuncio con los nombres oficiales del Catastro, siempre con una cita
  literal y sin ver las candidatas. Sin los ficheros masivos del Catastro, en cambio, busca
  y propone una parcela. En los dos casos el código comprueba y decide. Funciona con la
  suscripción de Claude del usuario, sin API de pago ([diseño](docs/AGENTS.md), en inglés).
- **Medido, no prometido.** En 75 subastas reales de desarrollo, con la referencia
  catastral oficial como respuesta oculta, 14 parcelas aceptadas y ninguna equivocada; 12
  de las 14 venían citadas en el texto. De 31 anuncios de portales que dan su parcela,
  localiza 30, y 15 si se tapa esa cita, ninguna mal y sin usar fotos ni planos. Las reglas se
  escribieron mirando estos datos, así que las cifras son optimistas. Lo menos seguro es lo que
  acepta sin cita ni superficie que coincida al metro: quizá esté mal entre 1 de cada 10 y 1 de
  cada 4, una estimación muy gruesa ([benchmark](docs/BENCHMARK.md#how-sure-is-an-accepted-parcel),
  en inglés). La puntuación se contrasta con las
  [454 plantas solares ya construidas](docs/CALIBRATION.md) en Andalucía.
- **Honesto con la incertidumbre.** Con ubicación aproximada, el veredicto es
  *provisional* y nada que dependa del punto descarta. Solo hay VIABLE con datos reales
  en todos los criterios que cuentan. La única excepción: pueden faltar la irradiación o
  el acceso si ni con su peor valor cambiaría el veredicto, y un aviso lo dice. Lo que
  nadie ha estudiado (si se inunda, en la mayor parte del suelo) no puntúa.
- **Datos oficiales, no suposiciones.** Subestaciones y líneas de la Agencia Andaluza
  de la Energía, Red Natura 2000, zonas inundables del Ministerio, producción solar de
  PVGIS y Catastro.
- **Resistente a APIs públicas inestables.** Caché en disco, reintentos, rotación de
  espejos y fuentes de respaldo; si una falla, el resultado lo dice.
- **Probado sin red.** Más de 2.900 tests con las APIs simuladas y un doble de Claude
  Code, CI con Python 3.10–3.13, ruff.
- **Privacidad desde el diseño.** Un anonimizador de reglas quita nombres y NIF de los
  textos registrales antes de guardar nada o enseñárselo al agente (reduce la
  exposición, no garantiza el 100 %). El repositorio solo incluye parcelas inventadas y
  resultados agregados.

## Cómo funciona

```mermaid
flowchart LR
    IN["Parcelas<br/>(CSV o subastas del BOE)"] --> AG{{"Flujo de cribado<br/>(determinista)"}}
    subgraph DATA["Datos oficiales y abiertos"]
        GRID["Red eléctrica<br/>Agencia Andaluza de la Energía"]
        NAT["Red Natura 2000<br/>EEA · Junta de Andalucía"]
        PV["Producción solar<br/>PVGIS · JRC"]
        DEM["Elevación<br/>Open-Meteo"]
        OSM["Cauces, núcleos<br/>OpenStreetMap"]
        FLOOD["Zonas inundables<br/>SNCZI · IGN"]
    end
    AG --> GRID & NAT & PV & DEM & OSM & FLOOD
    AG -. "mejores candidatas<br/>N1 ∪ N2" .-> VER["Verificador de ubicación<br/>ficha de pruebas → cascada → Claude Code + MCP"]
    VER -. "parcela comprobada:<br/>volver a puntuar" .-> AG
    AG --> SC["7 criterios → score 0–100<br/>+ reglas de descarte → veredicto"]
    SC --> OUT["CSV · JSON · dashboard HTML"]
    SC --> WEB["Mapa web con la<br/>red eléctrica oficial"]
```

| Criterio | Peso | Fuente | Descarte automático |
|---|---|---|---|
| Conexión a red (distancia a subestación) | 24 % | Agencia Andaluza de la Energía (oficial) | > 10 km, salvo que pase una línea a 5 km o menos |
| Superficie → MW potenciales (2 ha/MW) | 18 % | Anuncio | < 1 ha |
| Pendiente | 15 % | Elevación de Open-Meteo | > 30 % |
| Espacios protegidos | 14 % | Red Natura 2000: EEA o Junta de Andalucía (oficial) | Dentro de un espacio |
| Irradiación (kWh/kWp·año) | 12 % | PVGIS (JRC) | — |
| Inundabilidad (zonas inundables oficiales) | 10 % | Mapas del SNCZI (MITECO), servidos por el IGN | — |
| Acceso / distancia a núcleos | 7 % | OpenStreetMap | — |

El porqué de estos pesos, las curvas de puntuación y las limitaciones están en
[docs/METODOLOGIA.md](docs/METODOLOGIA.md).

## Agente verificador de ubicación

Cada parcela se puntúa donde la sitúa el anuncio (casi siempre el centro del
pueblo), con veredicto provisional. Después se verifican las mejores
candidatas: las N1 mejores por la puntuación completa y las N2 mejores por la
puntuación sin criterios de ubicación (superficie y, a igualdad, €/m²); una
parcela que está en las dos listas es *doble candidata*, buena con y sin su
ubicación. Los demás anuncios pasan por los dos primeros pasos, que son gratis; el
agente es solo para las candidatas.

1. **Ficha de pruebas:** el texto frente a todas las parcelas del municipio
   (superficie, distancia a sus topónimos, nombre en el Catastro, linderos,
   cultivo, construcciones) y, si alguna foto es un certificado del Catastro, la
   referencia que lleva impresa. El código sopesa las pruebas y solo acepta una
   parcela si destaca con claridad.
2. **Cascada gratuita:** referencia catastral o «polígono X, parcela Y» del
   anuncio → Catastro.
3. **Agente** (`solar-agent --verificar`), si nada de eso basta: `claude -p`
   relaciona los lugares del texto y las fotos con los nombres oficiales del
   municipio, y la ficha de pruebas se rehace con esas pistas. Hacen falta los
   ficheros de descarga masiva del Catastro de la provincia (gratis); sin ellos,
   el agente busca la parcela con las herramientas MCP del proyecto (Catastro por
   referencia, por polígono/parcela y junto a un punto; topónimos de OpenStreetMap).
4. **Comprobación determinista:** la referencia existe, el municipio coincide y,
   si viene de la cascada o del agente de búsqueda, la superficie está a ±25 %.
   Si no, no cuenta. Si el Catastro no contesta, queda «sin comprobar», nunca
   «no existe».
5. **Recalificación en la parcela real**, donde ya descartan todas las reglas.
   Si no aparece, sigue provisional y nunca se descarta por eso. Si hay varias
   posibles, queda *ambigua*, con las tres mejores en el mapa para elegir a mano. Con
   `--verificar`, el agente compara además el texto con sus fotos aéreas, a ciegas y dos
   veces; si las dos miradas coinciden, esa parcela sale la primera. Nunca se acepta por eso.

Las mismas herramientas se pueden usar a mano: abre Claude Code en el
repositorio y escribe `/verificar-ubicacion <anuncio>` (en macOS o Linux, define antes
`SOLAR_MCP=.venv/bin/solar-mcp`). El servidor local del
mapa web lanza el verificador desde el botón **Verificar ubicación**.
[Cómo está hecho](docs/AGENTS.md) · [benchmark](docs/BENCHMARK.md) (en inglés)

<!-- PILOT:START -->
**Pilotos** (10 lotes de desarrollo sin referencia en el texto, Claude Haiku,
tope de 12 turnos): la cascada gratuita no encontró ninguna parcela; el agente
encontró 1 y no propuso ninguna equivocada, con unos 11 turnos, 60 k tokens de
entrada y menos de un minuto por ejecución. Añadir una herramienta de búsqueda
por superficie lo empeoró —7 parcelas equivocadas en los mismos 10 lotes—
porque en cada zona hay decenas de parcelas de tamaño parecido y la
comprobación las aceptaba; esa herramienta queda apagada en el modo automático
([detalle](docs/BENCHMARK.md), en inglés).
<!-- PILOT:END -->

<!-- CARD:START -->
**Ficha de pruebas** (75 lotes de desarrollo, con validación cruzada y sin el agente):
14 parcelas aceptadas, ninguna equivocada, y 12 de ellas citadas en el texto; en otros 12
lotes la correcta está entre las tres propuestas. Cuando se midió, el agente de pistas sumó
1 lote más a esos: con textos registrales ayuda poco ([detalle](docs/BENCHMARK.md)).
**Prueba de esfuerzo:** con un dato estropeado a propósito, en subastas que no citan su
parcela, aceptó una equivocada en 0 de 56 ensayos con la buena quitada del mapa, 2 de 295 en
otro municipio y 2 de 205 con otra superficie
([detalle](docs/BENCHMARK.md#what-it-accepts-when-it-should-not)).
<!-- CARD:END -->

## Inicio rápido

Necesitas Python 3.10 o superior y conexión a internet (las fuentes de datos
son APIs públicas; no hace falta ninguna clave).

```bash
git clone https://github.com/AlbertoLatorreMoreno/solar-land-scout.git
cd solar-land-scout
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e .

solar-agent --csv examples/sample_parcels.csv
```

El ranking sale por consola y se guarda en `output/`: `results.csv`,
`results.json` y un `dashboard.html` autocontenido. Un extracto:

```text
#1  ✅  VIABLE  —  PUNTUACIÓN: 77.3/100
    Parcela demo · Vega de Antequera  [Antequera]
    18.0 ha · 162.000 € · ~9.0 MW  (37.0350, -4.6200)
      Superficie                 ██████████ 100.0/100  · 18.0 ha → ~9.0 MW potenciales
      Pendiente                  ███████░░░  69.6/100  · 15.1% (elev. 556.0 m) — elevada (construible con sobrecoste de explanación)
      Irradiación                ███████░░░  70.5/100  · 1595 kWh/kWp/año (irrad. plano 2063 kWh/m²)
      Conexión a red             ██████░░░░  57.6/100  · subestación «ANTEQUER» 66 kV a 5.4 km — supera el límite económico recomendado
      Espacios protegidos        ██████████ 100.0/100  · Sin Red Natura/espacios protegidos en el radio de alerta
      Acceso / núcleos           ███████░░░  69.1/100  · Núcleo más cercano: Antequera a 5.7 km
      Inundabilidad              ·········· no puntúa  · Sin estudiar en el mapa oficial: no puntúa
      ⚠ Pendiente 15-30%: construible pero con sobrecoste de explanación/estructura.
      ⚠ Nadie ha estudiado oficialmente si aquí se inunda, y la puntuación no lo cuenta: pregunta al organismo de cuenca.

…

#3  ❌  DESCARTAR  —  PUNTUACIÓN: 67.9/100
    Parcela demo · Laguna de Fuente de Piedra  [Fuente de Piedra]
      Espacios protegidos        ░░░░░░░░░░   0.0/100  · ⛔ DENTRO de Red Natura: Laguna de Fuente de Piedra [ES0000033] — ZEPA + LIC/ZEC
      ⚠ Descarte automático por Espacios protegidos: ⛔ DENTRO de Red Natura: Laguna de Fuente de Piedra [ES0000033] — ZEPA + LIC/ZEC
…
```

Otras formas de usarlo:

```bash
solar-agent --csv mis_parcelas.csv            # tus parcelas (ver examples/template.csv)
solar-agent --source boe --provincia malaga   # terrenos en subasta en el BOE
solar-agent --csv mis_parcelas.csv --verificar # + el verificador de ubicación (Claude Code)
python webapp/build_data.py --results "output/results*.json"
python webapp/server.py                       # mapa web en http://localhost:8123
```

### Formato de entrada

Un CSV con `id,title,lat,lon,size_m2,price_eur,municipality,url` (solo `lat` y
`lon` son obligatorias). Columnas opcionales: `precision` (`exacta` /
`aproximada`; si falta, se trata como aproximada), `descripcion`, `ref_catastral`,
`fotos` y `planos` (URLs separadas por `;`; `planos` son las que el portal marca
como plano, aunque en `fotos` también se buscan capturas con la finca marcada), `punto` (`exacto` / `oculto`: lo que dice el portal del punto de su
mapa) y `provincia` (por si el pueblo se llama igual que otro de otra provincia), que sirven para localizar la parcela real. Los CSV de Excel en español
(`;` y coma decimal) se detectan solos.

## El mapa web

La [demo en vivo](https://albertolatorremoreno.github.io/solar-land-scout/) muestra
toda la red eléctrica andaluza (líneas por tensión y unas 480 subestaciones)
junto con las parcelas evaluadas; las que comparten punto se separan para que se
vean todas. Tiene listado con filtros y exportación a CSV, ficha con los siete
criterios, enlaces directos, ortofoto del PNOA y la pestaña **Localizador**, que explica
el verificador de ubicación con un ejemplo inventado.

![Ficha de una parcela con sus siete criterios](docs/img/detail.jpg)

Las parcelas de la demo son **ficticias**, pero las puntúa el motor real con
datos reales. En el estudio original (junio de 2026) el flujo cribó **53
anuncios reales** de cuatro portales de la provincia de Málaga y marcó 11 como
viables; esos anuncios no se publican por las condiciones de uso de los
portales. Uno de ellos muestra por qué importa localizar la parcela real: con la
posición del anuncio puntuaba 80/100, pero la parcela de verdad, localizada por
su referencia catastral, tiene un 27 % de pendiente y bajó a 70.

## Estructura del proyecto

```text
solar_agent/            paquete Python (CLI: solar-agent)
├── cli.py              interfaz de línea de comandos
├── verification.py     candidatas → cascada / agente → comprobación → recalificación
├── evidence.py         ficha de pruebas: el anuncio frente a todas las parcelas del municipio
├── exact_area.py       parcelas señaladas por una superficie que coincide al metro
├── listing_signals.py  pruebas del punto, los planos y las fotos del anuncio
├── duplicates.py       la misma finca en varios anuncios
├── agents/             verificador de ubicación: claude -p, servidor MCP (solar-mcp) y herramientas
├── bench/              benchmark: dataset, ejecución e informe (CLI: solar-bench)
├── calibration.py      contraste de la puntuación con plantas reales (python -m solar_agent.calibration)
├── calibration_grid.py opciones probadas para la regla de los 10 km y cómo se confirma la elegida
├── stats.py            AUC, bootstrap espacial y ajuste de pesos, sin dependencias
├── pii.py              anonimización de textos registrales
├── textparse.py        superficies, clase y referencias catastrales en español
├── scoring.py          los 7 criterios, descartes, veredicto y candidatas N1/N2
├── models.py           Parcel, CriterionScore, ViabilityResult
├── config.py           carga config.yaml o la tuya
├── config.yaml         pesos, umbrales y endpoints de las APIs
├── report.py           informes por consola, CSV y JSON
├── dashboard.py        dashboard HTML autocontenido (Leaflet)
├── geo/                un módulo por fuente de datos
└── sources/            entrada por CSV y subastas del BOE
webapp/                 mapa web estático + servidor local opcional
examples/               CSV de ejemplo, de la demo y plantilla
docs/                   metodología (EN/ES), calibración, agente, benchmark y visión de producto
tests/                  más de 2.900 tests, sin red
.mcp.json               el servidor MCP para Claude Code (modo manual)
.claude/commands/       /verificar-ubicacion (modo manual)
```

## Desarrollo

```bash
pip install -e ".[dev]"
pytest              # tests (las APIs externas están simuladas)
ruff check .        # lint
ruff format .       # formato
```

Extras opcionales: `pip install -e ".[ocr]"` para leer la referencia catastral
impresa en las fotos (hace falta además el programa
[Tesseract](https://github.com/tesseract-ocr/tesseract); si no está, avisa y no
las lee) y `pip install -e ".[agente]"` para el servidor MCP del verificador de
ubicación (Python 3.11 o superior). El
verificador necesita además [Claude Code](https://code.claude.com/) instalado y
con sesión iniciada con tu suscripción; no usa ninguna clave de API.

## Limitaciones

Es una herramienta de cribado. No sustituye al estudio geotécnico, la
evaluación ambiental, el informe urbanístico ni la solicitud de acceso a red. La
distancia a una subestación no dice nada de su capacidad disponible, la
inundabilidad se mira en un solo punto y en la mayor parte del suelo nadie la ha
estudiado, y los datos oficiales de red solo cubren Andalucía.
Más detalle en [docs/METODOLOGIA.md](docs/METODOLOGIA.md#limitaciones). Hacia
dónde podría crecer: [docs/VISION.md](docs/VISION.md) (en inglés).

## Calibración de los pesos

Los pesos son criterio experto, así que se han contrastado con las 454 plantas
solares ya construidas en Andalucía y 454 puntos rústicos al azar de las mismas
provincias. El motor puntúa una planta real por encima de un punto al azar el 87 %
de las veces (AUC 0,87), o el 81 % sin las subestaciones que pudieron construirse
para esas plantas ni las líneas que llegan a ellas. En 108 plantas oficiales que no
había visto nunca, el 82 %. Unos pesos ajustados con siete provincias no mejoran a
los expertos en la octava, así que se quedan los expertos.

Dos reglas fallaban y han cambiado:

- **La inundabilidad** se deducía de los cauces cercanos y no distinguía nada. Ahora
  sale de los mapas oficiales, y el suelo que nadie ha estudiado no puntúa.
- **El descarte a más de 10 km de una subestación** tumbaba 27 de las plantas reales.
  Ahora lo evita una línea a 5 km o menos, y vuelven 16. Comprobado una sola vez con 118
  plantas oficiales reservadas para eso, se confirma: vuelven 9 de las 12 que descartaba.

Todo el detalle, en [docs/CALIBRATION.md](docs/CALIBRATION.md) (en inglés).

## Fuentes de datos y atribución

| Fuente | Para qué | Condiciones |
|---|---|---|
| [Agencia Andaluza de la Energía](https://www.agenciaandaluzadelaenergia.es/MapMiea/) (WFS) | Subestaciones, líneas eléctricas y centrales solares (calibración) | Reutilización libre citando a la Agencia |
| [EEA Natura 2000](https://natura2000.eea.europa.eu/) | Espacios protegidos | Política de reutilización de la EEA |
| [REDIAM](https://portalrediam.cica.es/geonetwork/srv/api/records/6608ad36-f7a0-4b93-916f-ceb875459e57) (Junta de Andalucía) | Red Natura 2000 en Andalucía cuando la EEA no responde; vías pecuarias; calibración | Uso libre citando a sus autores y propietarios |
| [SNCZI](https://www.miteco.gob.es/es/agua/temas/gestion-de-los-riesgos-de-inundacion/snczi.html) (Ministerio para la Transición Ecológica y el Reto Demográfico), servido por el IGN | Zonas inundables oficiales | Uso libre citando al Ministerio como autor y propietario |
| [PVGIS](https://joint-research-centre.ec.europa.eu/pvgis-online-tool_en) (Comisión Europea, JRC) | Producción solar | API pública gratuita |
| [Open-Meteo](https://open-meteo.com/) | Elevación (pendiente) | CC BY 4.0 |
| [OpenStreetMap](https://www.openstreetmap.org/copyright) (Overpass, Nominatim) | Cauces, núcleos, vías pecuarias, geocodificación; plantas solares (calibración) | ODbL |
| [e-Distribución](https://www.edistribucion.com/es/red-electrica/nodos-capacidad-red/capacidad-generacion.html) | Capacidad libre para generación por subestación | Descarga gratuita para uso propio; su aviso legal no permite republicar el fichero, así que no está en este repositorio |
| [Catastro](https://www.sedecatastro.gob.es/) (servicios OVC) | Ubicación de la parcela real; clase rústica o urbana | Servicio público gratuito |
| [CORINE Land Cover 2018](https://land.copernicus.eu/en/products/corine-land-cover) (Copernicus, EEA) | Cubierta del suelo de los puntos de la calibración | Uso libre citando © Unión Europea, Copernicus Land Monitoring Service |
| [IGN / CNIG](https://www.scne.es/) | Mapas base del mapa web; ortofoto PNOA para cotejar las capturas de los anuncios | CC BY 4.0 |
| [Portal de Subastas del BOE](https://subastas.boe.es/) | Subastas de terrenos | Información pública |

El agente se identifica con un User-Agent, cachea todas las respuestas y hace
pausas entre peticiones para respetar las políticas de uso de estos servicios.

## Licencia

[MIT](LICENSE) © 2026 Alberto Latorre Moreno
