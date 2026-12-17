# Coach V4.1: evidencias y preparación de evaluación

Estado al 16/12/2026. La rama de desarrollo incorpora Stage 2b y el commit previo de V4.1. Ambos flags V4 permanecen apagados por defecto. No se han consultado datos de producción en esta revisión.

## Identidad de actividades

El endpoint interno deriva el propietario del trabajo autorizado y devuelve identidades exactas de `activity_source_records`; una actividad solo admite recuperación de parciales cuando existe exactamente una identidad Garmin y no hay conflicto. Las pruebas sintéticas del repositorio y flujo del worker pasaron en la integración. Esto prueba el comportamiento ante identidades simuladas, no la correspondencia de una actividad real. El intento anterior de comprobar la correspondencia real terminó en `OperationalError`; hay cero correspondencias reales verificadas. No se puede activar Garmin hasta verificar esa correspondencia con datos autorizados. No se ha accedido a producción ni a Garmin durante esta revisión.

## Modelo y resultados anteriores

La consulta de solo lectura al Ollama local mostró `garmin-coach:9b`, ID `17a5b58e68fd`, arquitectura `qwen35`, 9.2B y cuantización Q4_K_M. El fichero de resultados anterior identifica la etiqueta `garmin-coach:9b`, pero no registra el digest, por lo que la identidad binaria exacta respecto a aquella ejecución no puede demostrarse.

| Resultado de desarrollo | 4096 | 8192 |
| --- | ---: | ---: |
| Resultados completos | 30/30 | 30/30 |
| Selección de herramienta | 23/23 | 23/23 |
| Argumentos | 58/58 | 58/58 |
| Exactitud numérica | 13/13 | 13/13 |
| Aclaraciones | 7/7 | 7/7 |
| Tiempo medio / máximo del worker | 8,679 / 17,222 s | 8,853 / 15,011 s |

Son 30 preguntas sintéticas de desarrollo por configuración, con proveedor simulado y cero llamadas Garmin reales. Los tiempos no incluyen cola ni entrega y no garantizan arranque en frío. No son resultados de evaluación independiente ni demuestran precisión en producción.

## Reserva independiente y comparación V3/V4.1

La propuesta reservada contiene 30 preguntas sintéticas: 17 resultados completos, 8 aclaraciones, 3 capacidades no disponibles, 1 caso sin datos y 1 sin identidad. Frente a las 30 de desarrollo no hay preguntas idénticas tras normalizar mayúsculas y puntuación; esto no descarta paráfrasis ni contaminación por reutilización de fixtures. Ambos conjuntos comparten fixtures y el banco previo de 42 preguntas sigue sin localizarse. La reserva no está congelada ni ha sido ejecutada; sus expectativas todavía precisan revisión independiente. El evaluador de desarrollo no acepta la reserva.

Antes de comparar: localizar el banco previo o dejar expresamente documentada la limitación; revisar de forma independiente preguntas, expectativas, cobertura y posibles paráfrasis; separar fixtures cuando corresponda; congelar el conjunto y su checksum antes de ejecutar; fijar condiciones y métricas comparables para V3 y V3 con fallback V4.1, incluyendo respuestas correctas, abstenciones, errores numéricos, latencia y fallos. Separar tiempos de cola, inferencia y entrega, y registrar modelo y parámetros. No activar flags operativos para esta evaluación.

No se ha realizado una comparación empírica V3 frente a V4.1 sobre un conjunto común independiente. La diferencia conocida es arquitectónica: V3 es prioritario y V4.1 solo interviene en las consultas elegibles que V3 no resuelve completamente; eso no demuestra una mejora medida.
