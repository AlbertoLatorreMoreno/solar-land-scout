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
cada parcela consulta seis fuentes de datos oficiales y abiertas, puntúa siete
criterios y devuelve una **puntuación de 0 a 100** con un veredicto
(**VIABLE / REVISAR / DESCARTAR**) explicado criterio a criterio.

## Lo más destacado

- **Datos oficiales, no suposiciones.** Subestaciones y líneas del WFS de la
  Agencia Andaluza de la Energía, Red Natura 2000 de la Agencia Europea de
  Medio Ambiente, producción solar de PVGIS (Comisión Europea) y parcelas del
  Catastro.
- **Encuentra la parcela real.** Los anuncios suelen estar geocodificados al
  centro del pueblo. Cuando importa, el agente lee la referencia catastral (del
  texto, con OCR local de las fotos u, opcionalmente, con visión de Claude),
  localiza la parcela real y la vuelve a evaluar allí.
- **Honesto con la incertidumbre.** Cada coordenada lleva su precisión; una
  parcela solo puede ser VIABLE si todos los criterios tienen datos reales; cada
  veredicto enumera sus avisos.
- **Resistente a APIs públicas inestables.** Caché en disco, reintentos,
  rotación de espejos de Overpass que relega a los que fallan (incluidos los que
  responden HTTP 200 con una página de error) y respaldo de fuentes oficiales a
  OpenStreetMap.
- **Probado sin red.** 90 tests con las APIs simuladas, CI con Python
  3.10–3.13, lint y formato con ruff.
- **Privacidad desde el diseño.** El repositorio solo incluye parcelas de
  demostración ficticias; tus resultados se escriben en archivos ignorados por
  git y un test falla si algún anuncio real llega a la demo publicada.

## Cómo funciona

```mermaid
flowchart LR
    IN["Parcelas<br/>(CSV o subastas del BOE)"] --> AG{{"Agente"}}
    subgraph DATA["Datos oficiales y abiertos"]
        GRID["Red eléctrica<br/>Agencia Andaluza de la Energía"]
        NAT["Red Natura 2000<br/>EEA"]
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
| Conexión a red (distancia a subestación) | 24 % | Agencia Andaluza de la Energía (oficial) | > 10 km |
| Superficie → MW potenciales (2 ha/MW) | 18 % | Anuncio | < 1 ha |
| Pendiente | 15 % | Elevación de Open-Meteo | > 30 % |
| Espacios protegidos | 14 % | EEA Red Natura 2000 (oficial) | Dentro de un espacio |
| Irradiación (kWh/kWp·año) | 12 % | PVGIS (JRC) | — |
| Inundabilidad (proxy) | 10 % | OpenStreetMap + elevación | — |
| Acceso / distancia a núcleos | 7 % | OpenStreetMap | — |

El porqué de estos pesos, las curvas de puntuación y las limitaciones están en
[docs/METODOLOGIA.md](docs/METODOLOGIA.md).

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
#1  ✅  VIABLE  —  PUNTUACIÓN: 79.6/100
    Parcela demo · Vega de Antequera  [Antequera]
    18.0 ha · 162,000 € · ~9.0 MW  (37.0350, -4.6200)
      Superficie                 ██████████ 100.0/100  · 18.0 ha → ~9.0 MW potenciales
      Pendiente                  ███████░░░  69.6/100  · 15.1% (elev. 556.0 m) — elevada (construible con sobrecoste de explanación)
      Irradiación                ███████░░░  70.5/100  · 1595 kWh/kWp/año (irrad. plano 2063 kWh/m²)
      Conexión a red             ██████░░░░  57.6/100  · subestación «ANTEQUER» 66 kV a 5.4 km — supera el límite económico recomendado
      Espacios protegidos        ██████████ 100.0/100  · Sin Red Natura/espacios protegidos en el radio de alerta
      Acceso / núcleos           ███████░░░  69.1/100  · Núcleo más cercano: Antequera a 5.7 km
      Inundabilidad              ██████████ 100.0/100  · Sin cauces cartografiados en el entorno — riesgo bajo
      ⚠ Pendiente 15-30%: construible pero con sobrecoste de explanación/estructura.

#2  ❌  DESCARTAR  —  PUNTUACIÓN: 71.1/100
    Parcela demo · Laguna de Fuente de Piedra  [Fuente de Piedra]
      Espacios protegidos        ░░░░░░░░░░   0.0/100  · ⛔ DENTRO de Red Natura: Laguna de Fuente de Piedra [ES0000033] — ZEPA + LIC/ZEC
      ⚠ Descarte automático por Espacios protegidos
…
```

Otras formas de usarlo:

```bash
solar-agent --csv mis_parcelas.csv            # tus parcelas (ver examples/template.csv)
solar-agent --source boe --provincia malaga   # terrenos en subasta en el BOE
python webapp/build_data.py --results "output/results*.json"
python webapp/server.py                       # mapa web en http://localhost:8123
```

### Formato de entrada

Un CSV con `id,title,lat,lon,size_m2,price_eur,municipality,url` (solo `lat` y
`lon` son obligatorias). Columnas opcionales: `precision` (`exacta` /
`aproximada`), `descripcion`, `ref_catastral` y `fotos` (URLs separadas por
`;`), que sirven para localizar la parcela real. Los CSV de Excel en español
(`;` y coma decimal) se detectan solos.

## El mapa web

La [demo en vivo](https://albertolatorremoreno.github.io/solar-land-scout/) muestra
toda la red eléctrica andaluza (líneas por tensión y unas 480 subestaciones)
junto con las parcelas evaluadas. Tiene listado con filtros y exportación a
CSV, ficha con los siete criterios, enlaces directos y ortofoto del PNOA.

![Ficha de una parcela con sus siete criterios](docs/img/detail.jpg)

Las parcelas de la demo son **ficticias**, pero las puntúa el motor real con
datos reales. En el estudio original (junio de 2026) el agente cribó **53
anuncios reales** de cuatro portales de la provincia de Málaga y marcó 11 como
viables; esos anuncios no se publican por las condiciones de uso de los
portales. Uno de ellos muestra por qué importa localizar la parcela real: con la
posición del anuncio puntuaba 80/100, pero la parcela de verdad, localizada por
su referencia catastral, tiene un 27 % de pendiente y bajó a 70.

## Estructura del proyecto

```text
solar_agent/            paquete Python (CLI: solar-agent)
├── cli.py              interfaz de línea de comandos
├── scoring.py          los 7 criterios, reglas de descarte y veredicto
├── models.py           Parcel, CriterionScore, ViabilityResult
├── config.yaml         pesos, umbrales y endpoints de las APIs
├── report.py           informes por consola, CSV y JSON
├── dashboard.py        dashboard HTML autocontenido (Leaflet)
├── geo/                un módulo por fuente de datos
└── sources/            entrada por CSV y subastas del BOE
webapp/                 mapa web estático + servidor local opcional
examples/               CSV de ejemplo, de la demo y plantilla
docs/                   metodología (EN/ES) y visión de producto
tests/                  90 tests, sin red
```

## Desarrollo

```bash
pip install -e ".[dev]"
pytest              # tests (las APIs externas están simuladas)
ruff check .        # lint
ruff format .       # formato
```

Extras opcionales: `pip install -e ".[ocr]"` para el OCR local de las fotos
(requiere el binario de Tesseract) y `pip install -e ".[vision]"` para la
visión con Claude (de pago: define `ANTHROPIC_API_KEY` y activa
`geolocate.enable_vision`).

## Limitaciones

Es una herramienta de cribado. No sustituye al estudio geotécnico, la
evaluación ambiental, el informe urbanístico ni la solicitud de acceso a red. La
distancia a una subestación no dice nada de su capacidad disponible, la
inundabilidad es un proxy y los datos oficiales de red solo cubren Andalucía.
Más detalle en [docs/METODOLOGIA.md](docs/METODOLOGIA.md#limitaciones). Hacia
dónde podría crecer: [docs/VISION.md](docs/VISION.md) (en inglés).

## Fuentes de datos y atribución

| Fuente | Para qué | Condiciones |
|---|---|---|
| [Agencia Andaluza de la Energía](https://www.agenciaandaluzadelaenergia.es/MapMiea/) (WFS) | Subestaciones y líneas eléctricas | Reutilización libre citando a la Agencia |
| [EEA Natura 2000](https://natura2000.eea.europa.eu/) | Espacios protegidos | Política de reutilización de la EEA |
| [PVGIS](https://joint-research-centre.ec.europa.eu/pvgis-online-tool_en) (Comisión Europea, JRC) | Producción solar | API pública gratuita |
| [Open-Meteo](https://open-meteo.com/) | Elevación (pendiente) | CC BY 4.0 |
| [OpenStreetMap](https://www.openstreetmap.org/copyright) (Overpass, Nominatim) | Cauces, núcleos, vías pecuarias, geocodificación | ODbL |
| [Catastro](https://www.sedecatastro.gob.es/) (servicios OVC) | Ubicación de la parcela real | Servicio público gratuito |
| [IGN / CNIG](https://www.scne.es/) | Mapas base del mapa web | CC BY 4.0 |
| [Portal de Subastas del BOE](https://subastas.boe.es/) | Subastas de terrenos | Información pública |

El agente se identifica con un User-Agent, cachea todas las respuestas y hace
pausas entre peticiones para respetar las políticas de uso de estos servicios.

## Licencia

[MIT](LICENSE) © 2026 Alberto Latorre Moreno
