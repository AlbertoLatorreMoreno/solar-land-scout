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
produciría. Solar Land Scout hace ese primer filtro de forma automática. Para
cada parcela consulta siete fuentes de datos oficiales y abiertas, puntúa siete
criterios y devuelve una **puntuación de 0 a 100** con un veredicto
(**VIABLE / REVISAR / DESCARTAR**) explicado criterio a criterio.

## Lo más destacado

- **Datos oficiales, no suposiciones.** Subestaciones y líneas del WFS de la
  Agencia Andaluza de la Energía, Red Natura 2000 de la Agencia Europea de
  Medio Ambiente (o de la Junta, si no responde), zonas inundables del mapa del
  Ministerio, producción solar de PVGIS (Comisión Europea) y parcelas del
  Catastro.
- **Un agente donde no llegan las reglas: el verificador de ubicación.** Los
  anuncios casi nunca dicen qué parcela catastral venden. Para los mejores
  candidatos, Claude Code —con la suscripción del usuario, sin API de pago—
  relaciona los lugares del anuncio con los nombres oficiales del Catastro a
  través de un servidor MCP local. Da pistas con su cita literal; el código las
  comprueba, sopesa todas las pruebas y decide. La puntuación sigue siendo
  determinista, a propósito ([diseño](docs/AGENTS.md), en inglés).
- **Honesto con la incertidumbre.** Cada coordenada lleva su precisión. Con
  ubicación aproximada, los criterios que dependen del punto puntúan y avisan
  pero nunca descartan: el veredicto es *provisional* hasta encontrar la parcela
  real. Una parcela solo puede ser VIABLE si han respondido todas las fuentes, y
  lo que nadie ha estudiado (si se inunda, en la mayor parte del suelo) no
  puntúa: un aviso lo dice.
- **Medido, no prometido.** El verificador compite con la cascada determinista
  gratuita en [subastas reales](docs/BENCHMARK.md) cuya referencia catastral
  oficial es la respuesta oculta: parcelas acertadas, equivocadas, turnos,
  tokens, tiempo y coste nocional. La puntuación se contrasta con las
  [454 plantas solares ya construidas](docs/CALIBRATION.md) en Andalucía.
- **Resistente a APIs públicas inestables.** Caché en disco, reintentos,
  rotación de espejos de Overpass que relega a los que fallan (incluidos los que
  responden HTTP 200 con una página de error) y respaldo de fuentes oficiales a
  OpenStreetMap.
- **Probado sin red.** 2689 tests con las APIs simuladas y un doble de Claude
  Code, CI con Python 3.10–3.13, lint y formato con ruff.
- **Privacidad desde el diseño.** Los nombres y NIF de los textos registrales
  se eliminan con un anonimizador de reglas antes de guardar nada o enseñárselo
  al agente (es una heurística, probada con los formatos de las subastas del BOE,
  incluidos los linderos en mayúsculas sin puntuar: reduce mucho la exposición,
  pero no garantiza el 100 %); el repositorio solo
  incluye parcelas ficticias y resultados agregados del benchmark, y un test
  falla si algún anuncio real llega a la demo publicada.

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
    end
    AG --> GRID & NAT & PV & DEM & OSM
    AG -. "ubicación aproximada" .-> CAT["Catastro<br/>parcela real"]
    CAT -. "re-evaluar" .-> AG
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
   posibles, queda *ambigua*, con las tres mejores en el mapa para elegir a mano.

Las mismas herramientas se pueden usar a mano: abre Claude Code en el
repositorio y escribe `/verificar-ubicacion <anuncio>`. El servidor local del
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
**Ficha de pruebas + agente de pistas** (75 lotes de desarrollo, con validación
cruzada): 13 parcelas aceptadas, ninguna equivocada, y 12 de ellas citadas en el
texto; en otros 13 lotes la correcta está entre las tres propuestas. El agente de
pistas aporta 1 de esos 13: con textos registrales suma poco
([detalle](docs/BENCHMARK.md)).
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
    18.0 ha · 162,000 € · ~9.0 MW  (37.0350, -4.6200)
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
junto con las parcelas evaluadas. Tiene listado con filtros y exportación a
CSV, ficha con los siete criterios, enlaces directos y ortofoto del PNOA.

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
├── agents/             verificador de ubicación: claude -p, servidor MCP (solar-mcp) y herramientas
├── bench/              benchmark: dataset, ejecución e informe (CLI: solar-bench)
├── calibration.py      contraste de la puntuación con plantas reales (python -m solar_agent.calibration)
├── calibration_grid.py opciones probadas para la regla de los 10 km y cómo se confirma la elegida
├── stats.py            AUC, bootstrap espacial y ajuste de pesos, sin dependencias
├── pii.py              anonimización de textos registrales
├── textparse.py        superficies, clase y referencias catastrales en español
├── scoring.py          los 7 criterios, descartes, veredicto y candidatas N1/N2
├── models.py           Parcel, CriterionScore, ViabilityResult
├── config.yaml         pesos, umbrales y endpoints de las APIs
├── report.py           informes por consola, CSV y JSON
├── dashboard.py        dashboard HTML autocontenido (Leaflet)
├── geo/                un módulo por fuente de datos
└── sources/            entrada por CSV y subastas del BOE
webapp/                 mapa web estático + servidor local opcional
examples/               CSV de ejemplo, de la demo y plantilla
docs/                   metodología (EN/ES), calibración, agente, benchmark y visión de producto
tests/                  2689 tests, sin red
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

Los pesos de los criterios son criterio experto, así que se han contrastado con
la mejor verdad pública disponible: las **454 plantas fotovoltaicas ya
construidas** en Andalucía (OpenStreetMap; el 85 % confirmadas por el registro
de la Agencia Andaluza de la Energía) frente a 454 puntos al azar en suelo
rústico de las mismas provincias, todos puntuados con el motor real.

- **El motor ordena bien:** una planta real puntúa por encima de un punto
  rústico al azar el 87 % de las veces (AUC 0,87; intervalo 0,84–0,90). En 108
  plantas oficiales que no había visto nunca, el 82 %.
- **Parte es fuga de información:** 65 de las 485 subestaciones oficiales están
  a menos de 1 km de una planta, y algunas pueden haberse construido por ella.
  Sin esas subestaciones ni las líneas que llegan a ellas, la AUC baja a 0,81;
  sin el criterio de red, a 0,80.
- **Los pesos no cambian:** unos pesos ajustados con siete provincias y
  probados en la octava no mejoran a los actuales (AUC 0,672 frente a 0,677),
  así que no se cumple la regla de decisión fijada antes de ver los resultados.
  Con pesos iguales sale 0,688: el orden apenas depende de los pesos exactos.
- **Dos reglas fallaban y han cambiado:**
  - la inundabilidad se deducía de los cauces cercanos y no distinguía nada (AUC
    0,48). Ahora sale de los mapas oficiales: 4 de las 454 plantas y 7 de los 454
    puntos al azar están en zona inundable. Cuatro de cada cinco están en suelo
    que nadie ha estudiado, y ahí no puntúa;
  - el descarte a más de 10 km de una subestación tumbaba 27 plantas y 186 puntos
    al azar. Ahora lo evita una línea de 50–400 kV a 5 km o menos, y la parcela
    queda como mucho en REVISAR: vuelven 16 plantas y 24 puntos. **Se confirma**
    con 118 plantas oficiales reservadas para eso y comprobadas una sola vez:
    vuelven 9 de las 12 que descartaba.
- **Lo que también se desprende:**
  - las reglas de pendiente y de Red Natura descartan alrededor del 1 % de las
    plantas reales;
  - los criterios no distinguen por sí solos el suelo urbano (el 65 % de los
    puntos urbanos saldría VIABLE): lo descarta la clase catastral, cuando se
    conoce.

Método, fugas y limitaciones en [docs/CALIBRATION.md](docs/CALIBRATION.md)
(en inglés). Se reproduce con `python -m solar_agent.calibration build`,
`prefetch`, `score` y `analyze`, y la elección de la regla de los 10 km con
`python -m solar_agent.calibration_grid options`.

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
