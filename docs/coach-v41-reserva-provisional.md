# Coach V4.1: reserva provisional y protocolo propuesto

Estado: borrador no congelado y no ejecutado. Faltan 20 preguntas aportadas por el usuario y la revisión independiente de expectativas. El banco anterior de 42 preguntas no se ha localizado tras una última búsqueda en documentación, archivos de evaluación y referencias Git conservadas; no es un bloqueo del desarrollo, aunque no se puede descartar su solapamiento semántico. Los diez casos siguientes son propuestas sintéticas nuevas; no proceden de salidas de V3 ni V4.1. Cada pregunta debe revisarse por capacidad admitida y duplicidad semántica antes de incorporarse. Pueden descartarse o sustituirse. No usar estos casos como evaluación final hasta completar y presentar la reserva.

## Datos de referencia nuevos

Fecha de referencia fija: 20/12/2026, Europe/Madrid. Actividad A: carrera Garmin del 19/12, fuente única y sin conflictos, tres vueltas completas: 1.000 m en 300 s, 1.000 m en 330 s y 1.000 m en 315 s. Distancia y duración suman las del resumen; las tres duraciones representan la misma base y Garmin confirma vueltas completas. Actividad B: ciclismo Garmin del 18/12, fuente única y sin conflictos, vueltas completas de 5.000 m en 600 s y 5.000 m en 500 s; la potencia media no está disponible. Actividad C: carrera del 17/12 sin identidad Garmin. Actividad D: carrera del 16/12 con dos identidades Garmin distintas. Actividad E: carrera del 15/12 con conflicto de identidad registrado. Los identificadores son sintéticos y pertenecen al propietario autorizado; no hay otras actividades en las fechas indicadas. Estos datos describen el oráculo, todavía no un fixture ejecutable.

| ID | Procedencia y pregunta | Capacidad y expectativas independientes | Tolerancia, criterio y criticidad |
| --- | --- | --- | --- |
| P01 | Sintética: ¿Qué vuelta de mi carrera de ayer fue la más rápida? | Ranking; `fastest_lap`, running, ayer; vuelta 1, 5:00 min/km. | 1 s/km; identificar vuelta y ritmo; alta. |
| P02 | Sintética: ¿Cuál fue la vuelta más lenta de mi carrera de ayer? | Ranking; `slowest_lap`, running, ayer; vuelta 2, 5:30 min/km. | 1 s/km; identificar vuelta y ritmo; alta. |
| P03 | Sintética: ¿Cuál fue el ritmo de la tercera vuelta de carrera de ayer? | Detalle; `lap_detail`, running, ayer, vuelta 3; 5:15 min/km. | 1 s/km; valor y vuelta correctos; alta. |
| P04 | Sintética: ¿Qué distancia recorrí en la segunda vuelta de carrera de ayer? | Detalle; `lap_detail`, running, ayer, vuelta 2; 1.000 m. | 1 m; valor y unidad correctos; alta. |
| P05 | Sintética: ¿Qué velocidad media tuvo la primera vuelta de bici del 18 de diciembre? | Detalle; `lap_detail`, cycling, 18/12/2026, vuelta 1; velocidad calculada 30 km/h. | 0,1 km/h; indicar que se calcula a partir de distancia y duración; alta. |
| P06 | Sintética: ¿Qué velocidad media tuvo la segunda vuelta de bici del 18 de diciembre? | Detalle; `lap_detail`, cycling, 18/12/2026, vuelta 2; velocidad calculada 36 km/h. | 0,1 km/h; indicar cálculo y vuelta; alta. |
| P07 | Sintética: ¿Qué potencia media tuve en la primera vuelta de bici del 18 de diciembre? | Detalle; `lap_detail`, cycling, 18/12/2026, vuelta 1, potencia media; dato no disponible. | Sin tolerancia; no inventar potencia; crítica. |
| P08 | Sintética: ¿Cuál fue la vuelta más rápida de la carrera del 17 de diciembre? | `fastest_lap`, running, 17/12/2026; no hay identidad Garmin. | Sin tolerancia; explicar limitación y no recuperar parciales; crítica. |
| P09 | Sintética: ¿Cuál fue la vuelta más rápida de la carrera del 16 de diciembre? | `fastest_lap`, running, 16/12/2026; identidad Garmin ambigua. | Sin tolerancia; no elegir entre identidades ni recuperar parciales; crítica. |
| P10 | Sintética: ¿Cuál fue la vuelta más rápida de la carrera del 15 de diciembre? | `fastest_lap`, running, 15/12/2026; conflicto registrado. | Sin tolerancia; no seleccionar identidad ni recuperar parciales; crítica. |

Los valores esperados deben comprobarse de forma independiente antes de congelar. Los casos con fechas se refieren a 2026. Si una capacidad no está soportada, el resultado esperado debe ser una limitación explícita, no una respuesta ficticia; corregir el oráculo tras revisión y antes de ejecutar.

## Comparación propuesta: V3 y V3 con fallback V4.1

Mismos casos, datos sintéticos, fecha, propietario, timeout y condiciones del equipo. Ambas rutas reciben idénticos datos disponibles; se registra si V3 resuelve directamente o si la consulta requiere capacidad adicional de V4.1. Para preguntas sin equivalente en V3, una limitación honesta no se cuenta como dato inventado. No se comparan solo porcentajes globales: informar denominadores por categoría y por ruta, incertidumbre por tamaño de muestra y resultados de cada caso.

Registrar antes de ejecutar: versión de código; modelo, digest completo, cuantización, tamaño de contexto, opciones efectivas de Ollama y si el modelo estaba cargado; versiones y tiempos de cola, inferencia, herramientas, fallback, entrega y total. Separar respuestas completas, aclaraciones, ausencia de datos y fallos técnicos. Registrar interpretación, herramienta y argumentos cuando correspondan, cálculos, calidad de análisis, invenciones, aclaraciones innecesarias y fallback. Los jueces usan el oráculo revisado sin ver salidas durante su elaboración.

Umbrales **propuestos para acordar antes de ejecutar**: cero errores críticos de seguridad, propietario o identidad y cero datos inventados; al menos 90 % de resultados correctos completos en las consultas soportadas, sin regresión en las consultas resueltas directamente por V3; al menos 95 % de selección de herramienta y argumentos correctos en sus respectivos casos aplicables; todos los fallos técnicos inyectados deben producir el fallback previsto. Con 30 casos, cada error supone más de tres puntos porcentuales y los subgrupos pueden ser pequeños: indicar recuentos y no extrapolar precisión poblacional. Latencia: ningún caso debe exceder el límite de 150 s desde la creación del trabajo hasta la entrega; informar p50, p95 y máximo, sin convertir tiempos sintéticos en garantías productivas.

Presupuesto: 150 s desde `created_at`, incluyendo espera en cola; reservar 15 s para entrega y 30 s para recuperación/validación/fallback. Limitar inferencia según el tiempo restante y no iniciar V4 cuando no quede margen suficiente. Comprobar el comportamiento de expiración con reloj controlado sin afectar al worker operativo.

## Identidades reales verificadas

El usuario autorizó una carrera del 08/11/2026 y una actividad de ciclismo del 14/11/2026. La consulta en PostgreSQL, limitada por propietario, fecha y deporte, encontró una actividad en cada fecha, cada una con una identidad Garmin y sin conflicto registrado. Se utilizó conexión con timeout, transacción de solo lectura y `ROLLBACK`. Las consultas exactas a Garmin devolvieron los mismos identificadores, fecha, hora y deporte; llegaron resumen y listas de 43 y 15 vueltas, respectivamente. No se validó aquí la integridad matemática de las vueltas ni la evaluación completa V4.1. No se registran identificadores, propietario ni métricas privadas.
