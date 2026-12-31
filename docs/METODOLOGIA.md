# Metodología

Solar Land Scout es una herramienta de **pre-cribado**: ordena parcelas
candidatas para una planta fotovoltaica en suelo (1–50 MW) para que solo las
prometedoras pasen a un estudio técnico real. Los pesos y umbrales
están en [`solar_agent/config.yaml`](../solar_agent/config.yaml), y las curvas de
puntuación, en [`solar_agent/scoring.py`](../solar_agent/scoring.py).

> 🇬🇧 English version: [METHODOLOGY.md](METHODOLOGY.md)

## Entrada

Un punto por parcela (`lat`, `lon`) y, opcionalmente, superficie, precio,
municipio y texto del anuncio. **El precio no puntúa**: es un filtro de negocio
previo, no una restricción física.

La columna `precision` indica si la coordenada es la de la parcela real
(`exacta`) o una aproximación (`aproximada`, p. ej. el centro del municipio,
que es lo que publican casi todos los portales). Si no se indica, se trata
como aproximada.

## Los siete criterios

| # | Criterio | Qué mide | Fuente | Peso |
|---|---|---|---|---|
| 1 | Conexión a red | Distancia a la subestación más cercana | WFS de la Agencia Andaluza de la Energía (oficial) | **24 %** |
| 2 | Superficie | Hectáreas → MW potenciales (2 ha/MW) | Anuncio | 18 % |
| 3 | Pendiente | Pendiente máxima en una malla 3×3 (paso de 150 m) | Elevación de Open-Meteo (DEM Copernicus) | 15 % |
| 4 | Espacios protegidos | Dentro / cerca de Red Natura 2000 | Red Natura 2000: EEA o Junta de Andalucía (oficial) | 14 % |
| 5 | Irradiación | Producción específica, kWh/kWp·año | PVGIS (Comisión Europea, JRC) | 12 % |
| 6 | Inundabilidad | Zona inundable oficial en el punto | Mapas del SNCZI (MITECO), servidos por el IGN | 10 % |
| 7 | Acceso / núcleos | Distancia al núcleo urbano más cercano | OpenStreetMap | 7 % |

### Curvas de puntuación

| Criterio | 100 puntos | 0 puntos | Descarte automático |
|---|---|---|---|
| Conexión a red | ≤ 2 km | 10 km (lineal entre medias) | > 10 km, salvo que pase una línea oficial de 50–400 kV a 5 km o menos |
| Superficie | ≥ 10 ha (~5 MW) | — (2 ha puntúa 50) | < 1 ha |
| Pendiente | ≤ 5 % | 30 % (por tramos: 15 % → 70, 25 % → 30) | > 30 % (~17°) |
| Espacios protegidos | Nada a menos de 1 km | Dentro de un espacio | Dentro de Red Natura 2000 |
| Irradiación | ≥ 1.750 kWh/kWp | ≤ 1.225 kWh/kWp | — |
| Inundabilidad | Estudiado y seco | — (se inunda cada 500 años → 50; cada 10 o 100 años → 15) | — |
| Acceso | Núcleo a 1,5 km | Núcleo a 15 km | — |

### De los criterios al veredicto

1. **Media ponderada** de las siete puntuaciones (los pesos se normalizan: el
   resultado queda en 0–100 aunque se editen a mano). Lo que los mapas oficiales
   de inundación no han estudiado, que es la mayor parte del suelo, no puntúa en
   ese criterio: los otros seis se reparten su peso y un aviso lo dice.
2. **Primero los descartes:** cualquier regla de descarte → `DESCARTAR`.
3. **Umbrales:** ≥ 70 → `VIABLE`, 45–69 → `REVISAR`, < 45 → `DESCARTAR`.
4. **Sin VIABLE con datos incompletos:** si algún criterio no se pudo calcular
   (una API pública falló y recibió puntuación neutral), una parcela que sería
   `VIABLE` se queda en `REVISAR` y el motivo queda en sus avisos. La excepción:
   si solo faltan la irradiación o el acceso y la nota llega a 70 también con su
   peor valor esperable, el dato que falta no cambia nada y sigue `VIABLE`. Al
   revés, una nota baja no descarta si el dato que falta podría salvarla. Lo no
   estudiado no cuenta como dato incompleto: ninguna fuente tiene esa respuesta.
5. **Como mucho `REVISAR`**, sea cual sea la puntuación, si:
   - el punto se inunda cada 10 o 100 años (la zona de flujo preferente, que está
     dentro, no admite instalaciones nuevas de media tensión);
   - todas las subestaciones están a más de 10 km y solo una línea cercana le ha
     evitado el descarte, o el dato de la red no es firme (fuera de Andalucía o cerca de
     su frontera, o si no contesta el catálogo oficial);
   - mide entre 1 y 2 ha: no llega a la potencia mínima (1 MW);
   - de los espacios protegidos solo responde OpenStreetMap, que ve los bordes
     cercanos pero no si el punto está dentro;
   - una subasta vende solo una parte o un derecho.
6. **Suelo urbano según el Catastro** → `DESCARTAR`: el proyecto solo criba
   suelo rústico. Si la coordenada es exacta y nadie ha dicho la clase, se le
   pregunta al Catastro por ese punto. Si no contesta, o el punto cae en un
   camino, una calle o una construcción aislada, no pasa de `REVISAR`.

### Ubicación aproximada: veredicto provisional

Seis de los siete criterios dependen del punto (pendiente, red, espacios
protegidos, inundabilidad, acceso e irradiación). Si la coordenada no es la de
la parcela real, esos criterios **puntúan y avisan, pero no descartan**, y el
veredicto queda **provisional**:

- un criterio que descartaría se marca («descartaría si esta ubicación fuera la
  real») y la parcela pasa a `REVISAR`;
- una media ponderada baja tampoco descarta (también sale del punto);
- solo descarta lo que no depende del punto: menos de 1 ha.

Con coordenada exacta se aplican todas las reglas de arriba.

El flujo añade además **avisos que no cambian la puntuación**: pendiente entre el 15
% y el 30 % (construible con sobrecoste); evaluación de incidencia territorial de la
*Instrucción 1/2025* (núcleo u otra planta a menos de 3 km, o más de 150 ha); vías
pecuarias a menos de 300 m, que son dominio público y no se pueden vallar (inventario
de la Junta o, si no contesta, OSM); capacidad libre para generación en la
subestación de e-Distribución más cercana y en la más próxima que tenga hueco; y
suelo que nadie ha estudiado oficialmente si se inunda, con un aviso si hay un cauce
a menos de 250 m en terreno llano (< 4 %). De las otras plantas solo se miran las ya
construidas de 1 MW o más; ese corte es nuestro, no de la Instrucción.

También es provisional, y como mucho `REVISAR`, el veredicto de una subasta del BOE cuya
referencia catastral no cuadra con ella: el Catastro sitúa esa parcela en otro municipio, o su superficie difiere
más de un 25 % de la que da la subasta. La finca puede tener más parcelas, puede venderse
solo una parte o la referencia puede estar mal. El primer aviso da los dos datos, y nada
descarta la parcela salvo su tamaño, si es demasiado pequeña con las dos cifras. Si la
subasta no da superficie no hay nada que comparar, y eso solo no la hace provisional.

## Localizar la parcela real

Los portales suelen geocodificar el terreno al centro del municipio, así que los
criterios que dependen del punto no son fiables. Todas las parcelas conservan su
veredicto provisional y se verifican las mejores candidatas, con el agente si se pide.
Los demás anuncios pasan por los pasos gratuitos, hasta gastar 500 peticiones al Catastro:

1. **Candidatas.** N1 = las mejores por la puntuación provisional completa;
   N2 = las mejores por la puntuación sin criterios de ubicación (la superficie;
   a igualdad, el menor precio por m²). Se verifica la unión, sin rellenar; una
   parcela que está en las dos se verifica una vez y se marca como doble
   candidata. 5 + 5 por defecto (`verifier` en `config.yaml`).
2. **Ficha de pruebas** ([AGENTS.md](AGENTS.md#the-evidence-card-code-decides-not-the-model), en
   inglés): el texto se compara con todas las parcelas del municipio (superficie, distancia a
   sus topónimos y al paraje que los lleva oficialmente, linderos, cultivo y construcciones; y,
   si el anuncio los trae, el punto de su mapa y la forma y los alrededores de la finca en sus
   planos y capturas, cotejados con la ortofoto del PNOA o con las lindes del Catastro, y la
   referencia catastral impresa en sus fotos, leída con Tesseract) y solo se acepta una si llega
   al 90 % de probabilidad, o si la señala una coincidencia que el azar no explica, como una
   superficie idéntica al metro. Una que el anuncio no cita tiene además que medir lo que él
   dice (±10 %) o, si no da superficie, contener su punto exacto. Si la finca está en varios
   anuncios, la parcela encontrada en uno vale para los demás.
3. **Cascada determinista y gratuita:** referencia catastral en el CSV o en el
   texto → Catastro OVC (`Consulta_CPMRC`); «polígono X, parcela Y» →
   (`Consulta_DNPPP`).
4. **Verificador de ubicación** (`solar-agent --verificar`): Claude Code, con la
   suscripción del usuario, relaciona los lugares del texto y las fotos con los
   nombres oficiales del Catastro; sus pistas se comprueban y la ficha de pruebas
   se rehace ([AGENTS.md](AGENTS.md)). Sin los ficheros de descarga masiva, busca
   él la parcela.
5. **Comprobación determinista** de lo encontrado: la referencia existe, el
   municipio coincide con el del anuncio y, si viene de la cascada o del agente,
   la superficie está a ±25 % (la ficha de pruebas ya la ha sopesado).
6. **Recalificación en la parcela real**, con su superficie oficial, donde ya descartan
   todas las reglas. El veredicto solo es firme si el anuncio da una superficie y cuadra con
   esa (±25 %); si no da ninguna, el tamaño solo no descarta.
   El aviso conserva el veredicto provisional anterior para que quede trazado.
   Si la parcela no aparece, sigue provisional y nunca se descarta por eso; si
   hay varias posibles, la ubicación queda *ambigua* y se listan las tres mejores
   para revisarlas a mano.

Las filas marcadas como `exacta` se saltan este paso.

## Decisiones de diseño

- **Los pesos son criterio experto, contrastado con la realidad.** El motor pone
  las 454 plantas solares ya construidas en Andalucía por encima del suelo
  rústico al azar el 87 % de las veces, y unos pesos ajustados a esas plantas no
  lo mejoran ([CALIBRATION.md](CALIBRATION.md), en inglés).
- **La conexión a red pesa más que nada.** Cada kilómetro de línea de
  evacuación cuesta mucho dinero: es lo que decide la economía de la planta.
- **Estar lejos de toda subestación no siempre es el final.** El descarte a más
  de 10 km tumbaba 27 de esas 454 plantas. Ahora una línea de alta tensión a 5 km
  o menos lo evita: vuelven 16 de ellas y 24 de los 186 puntos al azar que
  descartaba. Se confirma con 118 plantas oficiales reservadas para eso y
  comprobadas una sola vez: vuelven 9 de las 12 que tumbaba.
- **La inundabilidad puntúa lo que se sabe, y nada más.** El cálculo anterior (un
  cauce cerca en terreno llano) fallaba en 17 de los 21 avisos que los mapas
  oficiales permiten juzgar. Lo que nadie ha estudiado no puntúa: cualquier
  número afirmaría algo que no se sabe
  ([CALIBRATION.md](CALIBRATION.md#land-nobody-has-studied-not-scored), en inglés).
- **La irradiación pesa poco.** En Andalucía es alta en todas partes y apenas
  distingue unas parcelas de otras. El informe de referencia le daba un 30 %;
  se decidió no adoptarlo.
- **La pendiente puntúa por tramos, sin corte duro en el 15 %.** La estructura
  fija admite hasta ~15–17° (27–30 %) con sobrecoste; el corte original
  descartaba parcelas construibles.
- **Degradación elegante.** Si falla el servicio de la red, el flujo usa
  OpenStreetMap; si falla la EEA, la capa de la Junta y después OpenStreetMap. Donde
  no hay respaldo, o también falla, el criterio recibe una puntuación neutral y el
  resultado lo dice.

## Limitaciones

- **Una parcela localizada puede no ser la buena.** Las menos seguras son las que se aceptan
  sin que el anuncio las cite y sin una superficie que coincida al metro: una estimación gruesa
  es que esté mal entre 1 de cada 10 y 1 de cada 4
  ([benchmark](BENCHMARK.md#how-sure-is-an-accepted-parcel), en inglés). Compruébala antes de
  fiarte.
- Es una herramienta de cribado. **No** sustituye al estudio geotécnico, la
  evaluación ambiental, el informe urbanístico ni la solicitud de acceso a red.
- **Distancia a una subestación no es capacidad disponible.** El aviso de
  capacidad es orientativo, solo cubre e-Distribución y no cambia la nota: en
  diciembre de 2026 solo 98 de sus 441 subestaciones andaluzas tenían 1 MW libre o
  más, y exigirlo dejaría casi sin `VIABLE` la lista sin distinguir un terreno de otro.
- **La clase del Catastro no es la clasificación urbanística.** Se mira en el
  punto, y solo si es exacto; el planeamiento municipal no se comprueba.
- La **inundabilidad se mira en un punto**, no en toda la parcela, y los mapas
  oficiales solo cubren los tramos con riesgo significativo. Que una parcela no
  salga en ellos no prueba que no se inunde: hay que preguntar al organismo de
  cuenca.
- La **cobertura de OSM es parcial** en cauces, y el trazado de las vías
  pecuarias es aproximado mientras no estén deslindadas: confirmar en la REVPA.
- El modelo de elevación es grueso (~90 m): la pendiente describe el entorno
  del punto, no cada rincón de la parcela.
- Los datos oficiales de red cubren solo **Andalucía**; fuera, el flujo usa
  subestaciones de OSM con menos confianza: allí la distancia no descarta y la
  parcela queda como mucho en `REVISAR`.
- **Una línea cercana no es una conexión.** La herramienta no sabe si tiene
  capacidad ni si admite una subestación nueva: hay que preguntar antes a la
  distribuidora.
