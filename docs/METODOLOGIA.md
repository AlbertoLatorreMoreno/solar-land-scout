# Metodología

Solar Land Scout es una herramienta de **pre-cribado**: ordena parcelas
candidatas para una planta fotovoltaica en suelo (1–50 MW) para que solo las
prometedoras pasen a un estudio técnico real. Todos los valores están en
[`solar_agent/config.yaml`](../solar_agent/config.yaml) y se aplican en
[`solar_agent/scoring.py`](../solar_agent/scoring.py).

> 🇬🇧 English version: [METHODOLOGY.md](METHODOLOGY.md)

## Entrada

Un punto por parcela (`lat`, `lon`) y, opcionalmente, superficie, precio,
municipio y texto del anuncio. **El precio no puntúa**: es un filtro de negocio
previo, no una restricción física.

La columna `precision` indica si la coordenada es la de la parcela real
(`exacta`) o una aproximación (`aproximada`, p. ej. el centro del municipio,
que es lo que publican casi todos los portales).

## Los siete criterios

| # | Criterio | Qué mide | Fuente | Peso |
|---|---|---|---|---|
| 1 | Conexión a red | Distancia a la subestación más cercana | WFS de la Agencia Andaluza de la Energía (oficial) | **24 %** |
| 2 | Superficie | Hectáreas → MW potenciales (2 ha/MW) | Anuncio | 18 % |
| 3 | Pendiente | Pendiente máxima en una malla 3×3 (paso de 150 m) | Elevación de Open-Meteo (DEM Copernicus) | 15 % |
| 4 | Espacios protegidos | Dentro / cerca de Red Natura 2000 | EEA Natura 2000 (oficial) | 14 % |
| 5 | Irradiación | Producción específica, kWh/kWp·año | PVGIS (Comisión Europea, JRC) | 12 % |
| 6 | Inundabilidad | Cauce cercano × terreno llano (proxy) | OpenStreetMap + Open-Meteo | 10 % |
| 7 | Acceso / núcleos | Distancia al núcleo urbano más cercano | OpenStreetMap | 7 % |

### Curvas de puntuación

| Criterio | 100 puntos | 0 puntos | Descarte automático |
|---|---|---|---|
| Conexión a red | ≤ 2 km | 10 km (lineal entre medias) | > 10 km |
| Superficie | ≥ 10 ha (~5 MW) | — (2 ha puntúa 50) | < 1 ha |
| Pendiente | ≤ 5 % | 30 % (por tramos: 15 % → 70, 25 % → 30) | > 30 % (~17°) |
| Espacios protegidos | Nada a menos de 1 km | Dentro de un espacio | Dentro de Red Natura 2000 |
| Irradiación | ≥ 1.750 kWh/kWp | ≤ 1.225 kWh/kWp | — |
| Inundabilidad | Sin cauces cartografiados cerca | Cauce a < 250 m en llano (< 4 %) → 15 | — |
| Acceso | Núcleo a 1,5 km | Núcleo a 15 km | — |

### De los criterios al veredicto

1. **Media ponderada** de las siete puntuaciones (los pesos se normalizan: el
   resultado queda en 0–100 aunque se editen a mano).
2. **Primero los descartes:** cualquier regla de descarte → `DESCARTAR`.
3. **Umbrales:** ≥ 70 → `VIABLE`, 45–69 → `REVISAR`, < 45 → `DESCARTAR`.
4. **Sin VIABLE con datos incompletos:** si algún criterio no se pudo calcular
   (una API pública falló y recibió puntuación neutral), una parcela que sería
   `VIABLE` se queda en `REVISAR` y el motivo queda en sus avisos.

El agente añade además **avisos que no cambian la puntuación**: pendiente entre
el 15 % y el 30 % (construible con sobrecoste), núcleo urbano a menos de 3 km
(activa la evaluación de incidencia territorial de la *Instrucción 1/2025*
citada en el informe de referencia) y vías pecuarias cartografiadas en OSM,
que son dominio público y no se pueden vallar.

## Localizar la parcela real

Los portales suelen geocodificar el terreno al centro del municipio, lo que
hace poco fiables la pendiente y la distancia a red. Cuando importa (score ≥ 70
o descarte por pendiente), el agente busca la parcela real, de lo más barato a
lo más caro:

1. **Referencia catastral** en el CSV o en el texto → Catastro OVC
   (`Consulta_CPMRC`) → coordenadas.
2. **«Polígono X, parcela Y»** en el texto → Catastro (`Consulta_DNPPP`) →
   referencia → coordenadas.
3. **OCR local** (Tesseract, gratis) de las fotos y planos del anuncio.
4. **Visión con Claude** (opcional, de pago, **desactivada por defecto**): un
   modelo pequeño lee la referencia de una imagen. Las imágenes se reescalan,
   se envían como mucho tres, la respuesta es corta y el resultado se cachea.

Si la parcela se mueve, se **vuelve a evaluar en la ubicación real** y el aviso
conserva el veredicto anterior para que quede trazado. Las filas marcadas como
`exacta` se saltan este paso.

## Decisiones de diseño

- **La conexión a red pesa más que nada.** Cada kilómetro de línea de
  evacuación cuesta mucho dinero: es lo que decide la economía de la planta.
- **La irradiación pesa poco.** En Andalucía es alta en todas partes y apenas
  distingue unas parcelas de otras. El informe de referencia le daba un 30 %;
  se decidió no adoptarlo.
- **La pendiente puntúa por tramos, sin corte duro en el 15 %.** La estructura
  fija admite hasta ~15–17° (27–30 %) con sobrecoste; el corte original
  descartaba parcelas construibles.
- **Degradación elegante.** Si falla un servicio oficial, el agente usa
  OpenStreetMap; si también falla, el criterio recibe una puntuación neutral y
  el resultado lo dice.

## Limitaciones

- Es una herramienta de cribado. **No** sustituye al estudio geotécnico, la
  evaluación ambiental, el informe urbanístico ni la solicitud de acceso a red.
- **Distancia a una subestación no es capacidad disponible.** La capacidad hay
  que consultarla en los mapas de capacidad de las distribuidoras.
- **Se asume suelo rústico.** El agente no comprueba la clasificación
  urbanística: dale parcelas rústicas.
- La **inundabilidad es un proxy.** Hay que confirmarla en el SNCZI (MITECO).
- La **cobertura de OSM es parcial** en cauces y vías pecuarias; la fuente
  autoritativa de estas últimas es la REVPA (Junta de Andalucía).
- El modelo de elevación es grueso (~90 m): la pendiente describe el entorno
  del punto, no cada rincón de la parcela.
- Los datos oficiales de red cubren solo **Andalucía**; fuera, el agente usa
  subestaciones de OSM con menos confianza.
