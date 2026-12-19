# Reglas de entrenamiento de running (Stage 5)

Estado: **aprobada por Carlos el 19-12-2026**, con la prueba de calibración (apartado 2 bis) y el principio de que todo se adapta a cada persona. Es el requisito previo de la Stage 5 del
[plan del editor v2](../../2026-12-09-training-plan-editor-v2.md): «especificación aprobada antes de la Stage 5».

Ámbito: carreras de asfalto de 5 km, 10 km, media maratón y maratón, y trail de hasta 50 km.
El planificador sigue siendo determinista (`apps/bot/app/goal_planner.py`); este documento fija las reglas
que añade el módulo de running (`apps/bot/app/planning/running.py`). Ollama no decide ningún número.

Lo que ya existe y se mantiene: fases (base, construcción, específico, afinado, carrera), una semana de
recuperación cada 4 de construcción, subida de carga limitada al 8 % y a 40 TSS por semana, tope de carga
por horas, estado de forma (TSB, VFC, pulso en reposo y cansancio indicado), bloque doble con dos objetivos A
cercanos, previsualización y guardado solo con confirmación, y ajustes con propuesta antes y después.

**Principio: todo se adapta a cada persona.** Ningún ritmo, tiempo ni volumen del plan está fijado para un
atleta concreto. Todos salen de los datos de quien crea el plan (su perfil, sus relojes, sus actividades y
sus resultados), en el orden de fuentes de cada apartado, y se recalculan cada vez que se genera o ajusta el
plan. Las cifras de este documento son solo ejemplos para comprobar las fórmulas; en las pruebas se usan
atletas sintéticos de varios niveles (por ejemplo, maratón en 3:00, 3:45 y 4:45).

Lo que hay hoy para running y cambia: sesiones genéricas sin ritmos («Carrera suave», «Umbral» sin ritmo),
duración de carrera fija de 3 h 30, fondo que empieza en 90 min y sube 10 min por semana sin techo por
distancia, y el mismo afinado para un 5K que para un maratón.

## 1. Distancia de la prueba y duración estimada

**Fuente.** El recorrido elegido en el objetivo dentro de `event.courses` (`distance_km`, `elevation_m`),
igual que en ciclismo. Si falta la distancia, se deduce del nombre (5K, 10K, media, maratón); si tampoco,
el plan no se genera y pide la distancia.

**Categoría:**

| Distancia | Categoría |
| --- | --- |
| ≤ 7,5 km | 5K |
| 7,5–15 km | 10K |
| 15–30 km | Media |
| 30–45 km | Maratón |
| Trail (deporte `trail` o > 25 m/km de desnivel) | Trail, con km-esfuerzo = km + desnivel / 100 |

**Duración estimada**, por orden:

1. La meta de tiempo del objetivo, si la tiene.
2. La predicción a partir del ritmo umbral de trabajo (apartado 2), con la fórmula de Riegel
   `T2 = T1 × (D2 / D1)^1,06`, tomando el umbral como el ritmo de 1 hora.
3. En trail, la predicción se hace sobre los km-esfuerzo y se multiplica por 1,15 por el terreno.

## 2. Ritmo umbral de trabajo

Es la referencia de todas las zonas, como el FTP en ciclismo. Fuentes, por orden de prioridad:

1. **Ritmo que indicas al crear el plan** (ajuste en la web). Siempre gana y no genera aviso.
2. **Ritmo umbral del perfil** (`running_threshold_pace`, del test de laboratorio, VT2).
3. **Umbral de lactato de Garmin** (`physiology.lactate_threshold.pace`).
4. **Evidencia reciente**, de los últimos 90 días:
   - las predicciones de Garmin (`race_predictions`): ritmo umbral ≈ ritmo de media maratón × 0,97
     (un 3 % más rápido);
   - los resultados de carreras del propio atleta (actividades marcadas como competición o vinculadas a un
     objetivo ya celebrado), convertidos a ritmo umbral con Riegel. Pesa más la más reciente, y una de más
     de 90 días solo se usa si no hay nada más nuevo;
   - si no hay nada de lo anterior, la carrera más rápida de 20 a 60 min de las últimas 8 semanas.

**Regla de discrepancia** (cuando no indicas un ritmo al crear el plan), la misma idea que el FTP:

- Si el perfil es más de un 5 % más rápido que la evidencia, el plan usa la evidencia y avisa.
  Ejemplo de aviso: «Tu perfil dice 4:30/km y Garmin predice una media en 1:45 (umbral ≈ 4:51/km). Uso
  4:51/km para que las series sean realizables. Si prefieres otro ritmo, indícalo en los ajustes del plan».
- Si la evidencia es más de un 5 % más rápida que el perfil, usa la evidencia y sugiere actualizar el perfil.
- En cualquier otro caso usa el perfil. Sin ninguna fuente, el plan va por pulso o sensaciones (apartado 7).
- El umbral no se cambia solo: lo calibra la prueba del apartado 2 bis.

## 2 bis. Prueba de calibración antes del plan

Para que las zonas sean de la persona y no una estimación, el plan propone una actividad que sirve para
medirlas. Se pide **antes de generar el plan** cuando:

- no hay ninguna fuente de ritmo umbral ni de pulso de umbral;
- el dato más reciente tiene más de 6 meses;
- el perfil y la evidencia discrepan más de un 5 % (apartado 2);
- o el atleta lo pide desde los ajustes («Quiero calibrar mis zonas»).

**Qué prueba se sugiere**, según el historial:

| Situación | Prueba | Qué mide |
| --- | --- | --- |
| Corre con regularidad (6 o más carreras en 6 semanas) y sin dolor | **30 min a tope y constante** por llano, tras 15 min suaves con 4 rectas | Ritmo medio de los últimos 20 min = ritmo umbral; pulso medio de esos 20 min = pulso de umbral (VT2); VT1 ≈ 88 % del pulso de umbral |
| Prefiere una carrera corta o tiene un 5K popular cerca | **5 km a tope** (vale una carrera popular o un parkrun) | Ritmo umbral ≈ velocidad del 5K × 0,94; pulso medio de los últimos 15 min ≈ pulso de umbral |
| Principiante, vuelta tras parón, dolor reciente o más de 60 años sin historial de esfuerzos | **30 min suaves de conversación**, sin esfuerzo máximo | Ritmo y pulso de la zona suave; el plan va por sensaciones y repite la prueba de 30 min tras 4 semanas de base |

En ciclismo la prueba equivalente es la de 20 min que ya existe (FTP = potencia media × 0,95).

**Cómo funciona:**

1. En la previsualización, el plan dice por qué conviene calibrar y ofrece dos opciones:
   - **Hacer primero la prueba**: el plan queda en espera y la prueba aparece como única sesión de calidad
     de la semana, con sus instrucciones (y se puede enviar al reloj vía intervals.icu, como los
     entrenamientos de bici).
   - **Empezar ya con zonas provisionales**: el plan se genera con la mejor estimación disponible, marca los
     ritmos como provisionales y pone la prueba en la primera sesión de calidad.
2. Cuando la actividad de la prueba se sincroniza (una carrera de 25 min o más en el día de la prueba, o la
   que el atleta marque como prueba), el backend calcula los valores con sus vueltas o su serie de datos.
   Si faltan vueltas, usa el ritmo y el pulso medios con un aviso.
3. Se muestran los resultados frente a los anteriores («Ritmo umbral 4:51/km, antes 4:30/km») y se proponen
   dos cambios, cada uno con confirmación: actualizar el perfil y regenerar el plan con las zonas nuevas.
   Nada se cambia solo.
4. **Validez de la prueba**: se descarta, con aviso, si el ritmo de los últimos 20 min varía más de un 8 %
   entre la primera y la segunda mitad (salida demasiado rápida), si hubo pausas de más de 1 min o si el
   desnivel supera 10 m/km.
5. **Recalibración**: se propone repetir la prueba al empezar cada bloque de construcción y, como mínimo,
   cada 8 semanas, o antes si el atleta completa las series claramente por encima o por debajo del ritmo
   (más de un 4 % en 3 sesiones seguidas).

## 3. Zonas de ritmo

Porcentaje de la velocidad umbral (no del ritmo). Ejemplo con un umbral de 4:51/km:

| Zona | % velocidad umbral | Ejemplo | Pulso | Sensación |
| --- | --- | --- | --- | --- |
| Suave / recuperación (Z1–Z2) | 75–85 % | 5:42–6:28 | por debajo del VT1 | RPE 2–3, conversación fluida |
| Ritmo maratón | ritmo de la meta o de la predicción | ≈5:13 (maratón en 3:40) | VT1 a mitad VT1–VT2 | RPE 4–5 |
| Ritmo media | ídem | ≈5:00 | cerca del VT2 | RPE 6 |
| Umbral (Z4) | 97–102 % | 4:45–5:00 | 95–100 % del VT2 | RPE 7 |
| Ritmo 10K | ídem o 102–105 % | ≈4:40 | por encima del VT2 | RPE 7–8 |
| VO2máx / ritmo 5K (series de 2–5 min) | 105–110 % | 4:25–4:37 | manda la sensación | RPE 8–9 |
| Rectas y cuestas cortas (15–30 s) | 115–125 % | — | — | rápido y relajado |

Los ritmos de carrera (maratón, media, 10K, 5K) salen de la meta de tiempo o de la predicción, no de los
porcentajes. En trail se usa pulso o sensación por defecto, porque el ritmo no sirve en subida; el ritmo solo
aparece en sesiones por llano.

**Meta ambiciosa.** Si el ritmo de la meta es más de un 5 % más rápido que la predicción, el plan avisa
(«La meta pide 4:58/km y tu predicción es 5:13/km»). Con más de un 10 %, las sesiones específicas usan el
ritmo de la predicción y la meta queda como reto, con aviso.

## 4. Volumen, frecuencia y fondo

**Carga.** Se mantiene la carga semanal en TSS del planificador. La carga de cada sesión de carrera se estima
como `horas × IF² × 100`, con IF = velocidad de la sesión / velocidad umbral.

**Tiempo de carrera semanal.** Además del tope de TSS, el tiempo corriendo no sube más de un 10 % por semana
(el impacto limita más que la carga cardiovascular). Punto de partida: la media de las últimas 4 semanas.

**Días de carrera por semana** (los fija la disponibilidad; el plan avisa si son menos del mínimo):

| | 5K / 10K | Media | Maratón | Trail |
| --- | --- | --- | --- | --- |
| Mínimo recomendado | 3 | 3 | 4 | 3 |
| Sesiones de calidad (construcción y específico) | 2 | 2 | 2 (una dentro del fondo) | 2 (una en cuesta) |

Los días que sobran hasta las horas disponibles son rodajes suaves o, si lo eliges, bici suave
(entrenamiento cruzado, sin impacto).

**Fondo largo:**

- **Punto de partida**: la carrera más larga de las últimas 8 semanas, con un mínimo de 50 min.
- **Progresión**: +10 min por semana de construcción o específico; las de recuperación hacen el 65 %.
- **Techo** por distancia: 5K 75 min, 10K 90 min, media 1 h 50 (≈ 20–22 km), maratón 2 h 45 sin pasar de
  32 km, trail el 70 % de la duración estimada sin pasar de 3 h 30.
- **Peso en la semana**: el fondo no pasa del 30 % del tiempo de carrera semanal (35 % en maratón y trail).
- **Maratón**: los fondos de más de 1 h 45 incluyen 30–60 g de hidratos por hora; los 3 últimos fondos del
  específico llevan bloques a ritmo maratón (por ejemplo 2×6 km, 2×8 km y 14–16 km seguidos).
- **Trail**: el fondo busca la densidad de desnivel de la prueba («Fondo de 2 h 30 con ≈900 m positivos»).

## 5. Sesiones por distancia y fase (plantillas)

| Fase | 5K | 10K | Media | Maratón | Trail |
| --- | --- | --- | --- | --- | --- |
| Base | Rectas 6×20 s en 2 rodajes; 1 fartlek suave | ídem | ídem; tempo progresivo de 20 min | ídem | Cuestas cortas 8×30 s; rodajes por pista |
| Construcción 1 | VO2: 5×3 min, rec. 2 min | Umbral 3×10 min, rec. 2 min | Umbral 3×10 min | Umbral 3×10 min | Cuestas 6×3 min |
| Construcción 2 | Umbral 3×8 min | VO2: 5×1000 m a ritmo 5K | VO2 cada 2 semanas: 5×1000 m | Fondo con 2×15 min a ritmo maratón | Umbral 3×10 min por llano |
| Específico 1 | 5×1000 m a ritmo 5K, rec. 2 min | 4×2 km a ritmo 10K, rec. 2 min | 3×4 km a ritmo media, rec. 3 min | Umbral 2×15 min | Subida larga 3×10 min a ritmo de carrera |
| Específico 2 | 10×400 m más rápido que 5K | Umbral 2×15 min | Fondo con los últimos 5 km a ritmo media | Fondo con bloques a ritmo maratón (apartado 4) | Fondo con desnivel y bajadas técnicas |
| Afinado | 4×1000 m a ritmo 5K | 3×2 km a ritmo 10K | 2×3 km a ritmo media | 2×5 km a ritmo maratón | 3×5 min en subida |

Todas las sesiones de calidad llevan 15 min de calentamiento con 4 rectas y 10 min de vuelta a la calma.

## 6. Afinado y semana de carrera

| | 5K / 10K | Media | Maratón | Trail |
| --- | --- | --- | --- | --- |
| Semanas de afinado (antes de la semana de carrera) | 0 | 1 al 75 % | 2 al 80 % y 65 % (1 al 70 % si el bloque tiene menos de 12 semanas) | 1 al 70 % |
| Semana de carrera | 60 % | 50 % | 45 % | 50 % |
| Sin calidad en los días previos | 3 | 4 | 5 | 4 |

- Se mantiene la intensidad (series cortas) y se baja el volumen.
- El día anterior: 20–30 min suaves con 4 rectas de 20 s.
- Después de la carrera: 3 días sin carrera (o bici suave) en 5K/10K, 5 en media, 7 en maratón y trail; la
  semana siguiente es de recuperación.
- Objetivo B: 3–4 días más suaves (85 % de la carga de la semana). Objetivo C: solo se cambia el día anterior
  por la activación.
- Dos objetivos A cercanos: se reutiliza el bloque doble, pero con un maratón el mínimo entre los dos es
  de 6 semanas; si están más cerca, el plan avisa y prioriza el primero.

## 7. Sin ritmo: pulso o sensaciones

Igual que en ciclismo (`intensity_mode`: `pace`, `hr` o `rpe`):

- Por defecto, ritmo si hay ritmo umbral de trabajo; si no, pulso si hay umbrales; si tampoco, sensaciones.
  En trail, por defecto pulso.
- Zonas de pulso con las mismas fuentes que ciclismo (VT1 y VT2 del perfil, umbral de lactato, Karvonen).
- En series de menos de 3 min, la sensación manda sobre el pulso.

## 8. Dolor, fatiga y limitaciones

- **Dolor** (nuevo motivo de ajuste `pain`, con zona opcional): durante 7 días las carreras se cambian por
  bici o elíptica a la misma duración y en zona suave, sin calidad. Si el dolor sigue más de 3 días, el plan
  recomienda ir al fisio. Al volver, la primera semana corre al 50 % del tiempo y sin calidad.
- **Fatiga y mal sueño**: lo que ya existe (modo controlado o descarga).
- **Vuelta tras parón**: sin carreras en las 3 últimas semanas, el plan empieza con 2 semanas de base al 50 %
  del tiempo de carrera anterior, sin series.
- **Limitaciones en los ajustes**: número máximo de días de carrera y fondo máximo. El plan las respeta y
  avisa si no llegan al mínimo de la distancia.

## 9. Mínimos y casos no admitidos

- **Historial mínimo**: 6 carreras en las últimas 6 semanas. Con menos, solo base y construcción suave
  (sin VO2máx), con aviso.
- **Semanas mínimas recomendadas**: 5K/10K 6, media 8, maratón 12 (16 ideales), trail 10. Con menos, se
  recorta la construcción y se avisa. Con menos de 3 semanas, solo mantenimiento y afinado.
- **Maratón**: si en las últimas 8 semanas no hay una carrera de 1 h 15 o más y quedan menos de 12 semanas,
  el plan avisa y propone meta «terminar».
- **No admitido** (aviso, sin plan): ultras de asfalto (> 45 km), trail de más de 50 km o de más de
  3.000 m positivos, carreras por etapas, pista y obstáculos (Hyrox será la Stage 7).

## 10. Carrera como deporte secundario en un plan de ciclismo

Para quien tiene objetivos de bici y también corre (las carreras por semana salen de su disponibilidad y de
su historial, no de un valor fijo).

- Las carreras secundarias son rodajes suaves de 40–50 min con ritmo, pulso o sensación (apartado 3).
- En base y construcción, una a la semana lleva 6 rectas de 20 s.
- No hay series de carrera; la calidad la pone la bici.
- Nunca una carrera el día antes del fondo largo ni de un objetivo A. El día antes de una calidad de bici, solo
  una carrera corta (35 min) y sin rectas: con 2 calidades y un fondo por semana, prohibirla dejaría una sola
  carrera. En el afinado, como mucho 2 carreras cortas.
- El tiempo corriendo tampoco sube más de un 10 % por semana.

## 11. Validación del plan generado

`running.validate(sessions, ctx)` devuelve avisos y nunca guarda nada. Comprueba que:

- el tiempo de carrera de la semana no sube más de un 10 %;
- el fondo no pasa del techo ni del 30 % (35 %) del tiempo semanal;
- no hay 2 días duros seguidos (contando calidad de bici y de carrera, y el fondo con bloques);
- no hay calidad en los días previos a un objetivo A (apartado 6);
- los días de carrera llegan al mínimo de la distancia, o hay aviso;
- cada sesión tiene un objetivo en el modo elegido (min/km, lpm o RPE);
- ningún ritmo de serie es más rápido que el 110 % de la velocidad umbral, salvo rectas y cuestas cortas.

## 12. Pruebas (una por regla)

- Categoría por distancia y por nombre; trail y km-esfuerzo; distancia ausente.
- Duración estimada: meta de tiempo, Riegel desde el umbral, trail.
- Ritmo umbral: indicado al crear el plan; perfil frente a evidencia más lenta (> 5 %) y más rápida; lactato
  de Garmin; sin fuentes (modo pulso o sensaciones).
- Prueba de calibración: cuándo se pide; elección de la prueba según el historial; cálculo desde la prueba de
  30 min, del 5K y de la de conversación; prueba no válida (salida rápida, pausas, desnivel); propuesta de
  perfil y de plan solo con confirmación; recalibración.
- Zonas de ritmo y ritmos de carrera; meta ambiciosa (> 5 % y > 10 %).
- Fondo: punto de partida, progresión, techo por distancia, peso en la semana, bloques a ritmo maratón.
- Plantillas por distancia y fase.
- Afinado por distancia; días sin calidad; descanso tras la carrera; objetivos B y C; dos maratones cercanos.
- Dolor, vuelta tras parón, limitaciones, historial insuficiente, pocas semanas, casos no admitidos.
- Carrera secundaria en plan de bici (sin series, sin carrera antes del fondo; corta antes de la calidad de bici).
- Regresión: los planes de ciclismo no cambian.
- Atletas sintéticos de distintos niveles (principiante con 3 días, intermedio con 4, avanzado con 6) para
  cada distancia: los ritmos y volúmenes cambian con sus datos y ningún valor queda fijo.
- Comprobación con datos reales de la cuenta de Carlos (solo lectura), como un caso más, no como referencia.

## Datos y despliegue

- Backend: la lista de campos de actividades que lee el planificador añade `distance_km`, `pace`,
  `avg_hr` y si fue competición. Las predicciones y el umbral de lactato de Garmin ya llegan en el documento
  de sync (`physiology`). Sin migración.
- Backend: el cálculo de la prueba necesita las vueltas o la serie de la actividad. Las vueltas de Garmin ya
  las lee el coach del Mac; habrá que guardarlas en la actividad o calcular el resultado en el Mac y enviarlo.
- Web: aviso «Calibra tus zonas» en la previsualización con las dos opciones, resultado de la prueba con
  confirmación, ritmo umbral en los ajustes del plan, selector ritmo, pulso o sensaciones, motivo de ajuste «Dolor» y
  límites de días de carrera y fondo máximo.
- Mac: puede necesitar un cambio para la prueba de calibración (vueltas), siempre con aprobación previa. La exportación de entrenamientos de carrera a intervals.icu queda para después.
