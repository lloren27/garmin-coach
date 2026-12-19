# Reglas de fuerza según el objetivo (Stage 7)

Estado: **borrador para aprobación de Carlos** (19-12-2026).

Cambio de orden acordado el 19-12-2026: la Stage 7 deja de ser el generador de Hyrox y pasa a ser la fuerza
orientada al objetivo del usuario (running o ciclismo), como parte de su perfil y de su plan semanal. Hyrox
pasa a la **Stage 8**, donde todo el plan de la semana girará en torno a la prueba.

Ámbito: fuerza complementaria para objetivos de running (5K, 10K, media, maratón y trail hasta 50 km, como
en la Stage 5) y de ciclismo (carretera, gran fondo, gravel y MTB, como en la Stage 6), y fuerza general
cuando no hay objetivo activo. El planificador sigue siendo determinista (`apps/bot/app/goal_planner.py`);
este documento fija las reglas del módulo nuevo `apps/bot/app/planning/strength.py`. Ollama no decide
ningún ejercicio, serie ni carga.

**Principio: todo se adapta a cada persona.** Ningún peso, ejercicio, número de series ni día está fijado para
un atleta concreto. Todo sale del perfil de fuerza de quien crea el plan (apartado 1), de su objetivo, de su
material y de lo que registra en sus sesiones, y se recalcula cada vez que se genera o ajusta el plan. Las
cifras de este documento son ejemplos para comprobar las fórmulas; las pruebas usan atletas sintéticos de
varios niveles (apartado 12).

**Lo que hay hoy y cambia:**

- El plan pone hasta 3 sesiones de fuerza (`strength_sessions`, por defecto 1) de 40 min fijos, siempre con
  el mismo texto («Fuerza general: sentadilla, peso muerto rumano, zancadas y core. 3 series»), opcionales y
  solo en base, construcción y recuperación. En el específico y el afinado desaparece.
- Da igual que el objetivo sea un 5K, un maratón, un trail o un gran fondo en bici: la sesión es la misma.
- No hay series, repeticiones, esfuerzo ni carga propuestos, ni progresión de una semana a otra.
- El registro de Telegram (`/fuerza`, `apps/bot/app/strength.py`) tiene dos circuitos fijos (A y B), calcula
  volumen y una puntuación de carga muscular, y el coach la usa para la recuperación. Pero el planificador no
  lee ese registro, y la web no permite registrar fuerza.
- Las actividades de fuerza de Garmin y Zepp ya llegan como deporte `strength`, solo con duración.

Lo que ya existe y se mantiene: el ajuste `strength_sessions` (0 a 3), que la fuerza cuente dentro de las
horas semanales, la regla de no poner fuerza el día antes de una calidad de carrera, el registro de Telegram
y su puntuación de carga, y la previsualización y guardado solo con confirmación.

## 1. Perfil de fuerza

Nueva sección «Fuerza» en `/perfil`, guardada en el mismo documento `athlete_profile` (sin migración). Todos
los campos son opcionales; si faltan, se aplica el valor por defecto con un aviso para completarlos.

| Campo | Valores | Por defecto |
| --- | --- | --- |
| `strength_experience` | ninguna · menos de 6 meses · regular (6 meses a 2 años) · más de 2 años | se deduce del registro (abajo) |
| `strength_equipment` | lista: peso corporal · bandas · mancuernas o kettlebell · barra y discos · máquinas de gimnasio · cajón o banco | peso corporal |
| `strength_dumbbell_max_kg` | peso de la mancuerna más pesada disponible (si entrena en casa) | sin límite |
| `strength_session_minutes` | 20 · 30 · 45 | 30 |
| `strength_limitations` | zonas con molestias o lesión previa: rodilla · tobillo y Aquiles · cadera · lumbar · hombro · otra (texto) | ninguna |
| `strength_same_day_ok` | puede hacer fuerza el mismo día que una sesión de calidad (doble sesión) | no |

El número de sesiones por semana sigue siendo el ajuste del plan (`strength_sessions`). La edad del perfil
se usa en el apartado 4; el sexo no cambia ninguna regla.

**Nivel de fuerza** (decide volumen, ejercicios y si hay pliometría), por orden:

1. `strength_experience` del perfil.
2. El registro de las últimas 8 semanas: sesiones de `/fuerza` (o de la web, apartado 9) y actividades de
   fuerza de los relojes. 12 o más sesiones = regular; de 4 a 11 = menos de 6 meses; menos de 4 = ninguna.
3. Sin perfil ni registro: «ninguna».

**Discrepancia.** Si el perfil dice regular o más de 2 años y no hay ninguna sesión de fuerza en 4 semanas,
el plan empieza con 2 semanas de adaptación (apartado 3) y avisa: «Llevas un mes sin fuerza registrada:
empiezo con 2 semanas suaves antes de cargar».

## 2. Cargas: cómo se calcula el peso de cada ejercicio

No se pide un test de 1RM. El peso se calcula con lo que la persona registra.

- **1RM estimado** de cada ejercicio, con la mejor serie de las últimas 6 semanas (Epley con las repeticiones
  en reserva): `1RM ≈ peso × (1 + (repeticiones + RIR) / 30)`. Si solo hay RPE, `RIR = 10 − RPE`. Sin RIR ni
  RPE, se supone RIR 2.
- **Peso propuesto** para unas repeticiones y un RIR objetivo: `peso = 1RM / (1 + (reps + RIR) / 30)`,
  redondeado hacia abajo al incremento del material (2,5 kg con barra, 2 kg con mancuernas, o la mancuerna
  disponible más cercana sin pasar de `strength_dumbbell_max_kg`).
  Ejemplo: sentadilla registrada a 60 kg × 8 con RIR 2 → 1RM ≈ 80 kg; para 5 repeticiones con RIR 2 propone
  80 / 1,233 ≈ 64,9 → 62,5 kg.
- **Sin registro** de ese ejercicio: la primera sesión es de calibración y la sesión dice «elige un peso con el
  que terminarías la serie con 2–3 repeticiones de margen y anótalo». Desde la siguiente ya hay propuesta.
- **Peso corporal** (zancadas sin carga, plancha, saltos): se progresa por repeticiones, tiempo o variante
  (apartado 5), no por kilos. Si el peso corporal no basta para el rango de repeticiones (más de 15 con
  RIR 3), se propone la variante siguiente o añadir carga si hay material.

**Progresión (doble progresión):**

- Si en las 2 últimas sesiones de ese ejercicio se completaron todas las series en el tope del rango con el
  RIR objetivo o más margen, se sube: +5 % en ejercicios de pierna y bisagra, +2,5 % en tren superior,
  redondeado al incremento del material (como mínimo un incremento).
- Si en 2 sesiones seguidas faltaron repeticiones o el RIR fue 2 o más por debajo del objetivo, se baja un 5 %.
- En otro caso se mantiene. Ningún cambio supera un incremento por semana.
- Si la mancuerna disponible ya no permite subir, se pasa a la variante unilateral o más difícil, o se suben
  repeticiones dentro del rango, con aviso de que más material permitiría progresar.

## 3. Fases de fuerza ligadas a las fases del plan

La fuerza sigue las fases que ya calcula el planificador. Volumen por ejercicio principal (series ×
repeticiones, RIR objetivo):

| Fase del plan | Objetivo de la fuerza | Sesiones recomendadas | Principales | Pliometría o potencia |
| --- | --- | --- | --- | --- |
| Adaptación (primeras 2 semanas si el nivel es «ninguna», o tras parón) | aprender la técnica | 2 | 2×10–12, RIR 3–4 | no |
| Base | fuerza | 2 | 3×6–10, RIR 2–3 | desde la 3.ª semana, si cumple los requisitos (apartado 5) |
| Construcción | fuerza máxima y potencia | 2 | 3–4×4–6, RIR 2 | sí, volumen medio |
| Específico | mantenimiento | 1 | 2×4–6, RIR 2–3 (pesado y poco volumen) | sí, volumen bajo |
| Afinado | mantenimiento corto | 1 solo en la primera semana de un afinado de 2 semanas; 0 en los demás | 2×3–5, RIR 3 | no |
| Semana de carrera | — | 0 | — | — |
| Recuperación (cada 4 semanas) | descarga | 1 | mitad de series, RIR 4 | no |
| Sin objetivo activo | fuerza general | 2 (3 si el nivel es «más de 2 años») | 3–4×5–8, RIR 2 | según requisitos |

- **Cambio respecto a hoy:** en el específico hay 1 sesión corta de mantenimiento en lugar de ninguna (sin
  ella, la fuerza ganada se pierde en 4–6 semanas, justo antes de la prueba).
- La última sesión con pierna es como mínimo 7 días antes de un objetivo A (5 días si es un 5K o 10K) y
  3 días antes de un objetivo B. Un objetivo C no cambia la fuerza.
- Después de la prueba, sin fuerza de pierna los mismos días sin carrera de la Stage 5 (3 a 7 días según la
  distancia) o 4 días tras una prueba de bici de más de 4 h; luego, una semana de mantenimiento.
- **Sesiones por semana** = `min(strength_sessions, recomendadas de la fase)`. Si el ajuste es menor que lo
  recomendado en base o construcción, un aviso único: «Con 1 sesión por semana mantienes la fuerza, pero
  ganarás poca». Con `strength_sessions = 0` no hay fuerza ni aviso.

## 4. Ejercicios según el objetivo

Cada sesión tiene un calentamiento de 5–8 min (movilidad y una serie suave de los dos primeros ejercicios) y
se construye por **patrones**, no por ejercicios fijos. El ejercicio concreto sale del material disponible y
de las limitaciones (apartado 7).

**Running** (prioridad de arriba abajo):

| Patrón | Por qué | Ejemplos según material |
| --- | --- | --- |
| Pierna unilateral | estabilidad y fuerza por pierna, como en la zancada | sentadilla búlgara, step-up, zancada atrás |
| Bisagra de cadera | cadena posterior e isquios | peso muerto rumano, puente a una pierna, hip thrust |
| Gemelo y sóleo | el tejido más cargado al correr | elevación de talones de pie (rodilla recta) y sentado o con rodilla flexionada (sóleo) |
| Pierna bilateral pesada | fuerza máxima | sentadilla goblet o con barra, peso muerto con trap bar, prensa |
| Cadera lateral | control de rodilla y pelvis | abducción en el suelo, monster walk con banda, Copenhague corto |
| Core antirrotación | postura al final de la carrera | Pallof press, dead bug, plancha lateral |
| Pliometría | economía de carrera y rigidez del tobillo | saltos de comba, pogo, saltos al cajón, multisaltos |

Por distancia:

- **5K y 10K**: más potencia; la pliometría llega al volumen alto del apartado 5.
- **Media y maratón**: más gemelo y sóleo (2 ejercicios) y fuerza máxima; pliometría a volumen medio como mucho.
- **Trail**: añade excéntricos para las bajadas (step-down lento, sentadilla con bajada en 3–4 s) y step-up
  con carga para las subidas; equilibrio sobre una pierna para tobillo.

**Ciclismo** (prioridad de arriba abajo):

| Patrón | Por qué | Ejemplos según material |
| --- | --- | --- |
| Pierna bilateral pesada | fuerza máxima en el pedaleo | sentadilla, prensa, peso muerto con trap bar |
| Pierna unilateral | el pedaleo es de una pierna cada vez | sentadilla búlgara, step-up |
| Bisagra de cadera | glúteo e isquios, postura | peso muerto rumano, hip thrust |
| Core antiextensión y lumbar | horas en la bici sin dolor lumbar | plancha, rueda abdominal, bird dog, extensiones lumbares |
| Tracción y tren superior | postura, manejo de la bici | remo, jalón o dominadas, face pull, flexiones |
| Impacto | salud ósea (el ciclismo no tiene impacto) | saltos al cajón, saltos de comba, kettlebell swing |

Por modalidad:

- **Carretera y gran fondo**: más core lumbar (resistencia, planchas largas) para pruebas de más de 4 h.
- **Gravel y MTB**: añade agarre y tren superior (farmer's carry, remo con una mano) y antirrotación.
- **Pruebas cortas o con sprints** (criterium, si se añade en el futuro): más potencia (saltos, swing).

**Plan con dos deportes** (objetivo de bici y carrera secundaria, apartado 10 de la Stage 5): se usan los
patrones del deporte del objetivo y se añade gemelo y sóleo si corre 2 o más días por semana.

**Estructura de una sesión según su duración:**

| Duración | Ejercicios | Notas |
| --- | --- | --- |
| 20 min | 3 (unilateral o bilateral, bisagra, core) en circuito, 2 series | sin pliometría salvo 1 serie de comba |
| 30 min | 4–5 | pliometría al principio si toca |
| 45 min | 5–6 | pliometría al principio; tren superior al final |

Descansos: 2–3 min en los principales de 3–6 repeticiones, 60–90 s en el resto. Se alternan dos sesiones,
**A** (bilateral pesada y bisagra) y **B** (unilateral y potencia), para que una persona con 2 sesiones toque
todos los patrones cada semana. Con 1 sesión, se combina lo más prioritario de las dos.

**Edad** (del perfil):

- 50 años o más: la fuerza pesada (RIR 2) se mantiene todo el año, con 2 sesiones también en el específico si
  el ajuste lo permite; la pliometría empieza con la mitad de contactos.
- 65 años o más: se añade un ejercicio de equilibrio, sin saltos desde altura (solo comba y pogo bajo).

## 5. Pliometría y potencia

Requisitos (todos): al menos 4 semanas de fuerza registradas, sin dolor activo en rodilla, tobillo, Aquiles
o lumbar, y en running, haber corrido sin dolor las últimas 2 semanas. Si no se cumplen, no hay saltos y la
sesión dice por qué.

Volumen en contactos con el suelo por sesión:

| Volumen | Contactos | Cuándo |
| --- | --- | --- |
| Bajo | 30–40 | primeras 2 semanas, específico, 50 años o más al empezar |
| Medio | 50–80 | base desde la 3.ª semana, construcción en media y maratón |
| Alto | 80–120 | construcción de 5K y 10K, solo con nivel regular o más |

Progresión: de saltos en el sitio (comba, pogo) a saltos al cajón (subiendo, sin bajar saltando) y después a
multisaltos. Los contactos no suben más de 20 por semana. En ciclismo, el máximo es el volumen medio.

## 6. Colocación en la semana

Reglas, en este orden:

1. Nunca el día antes de una calidad (de carrera o de bici), del fondo largo ni de un objetivo A o B.
2. Dos sesiones de fuerza separadas al menos 48 h.
3. Por defecto, en días suaves o libres, después de un día suave. Si `strength_same_day_ok` es sí, se prefiere
   el mismo día que una calidad, después de ella y con un aviso de dejar 6 h si puede («días duros, duros;
   días suaves, suaves»).
4. El día después del fondo largo solo cabe una sesión sin pierna (core y tren superior, 15–20 min).
5. Si no hay días válidos para todas las sesiones, se ponen las que quepan y se avisa: «Solo cabe 1 sesión
   de fuerza esta semana sin pisar tus series».
6. Dentro de un día con otra sesión, la fuerza va después y las dos cuentan para las horas del día.

La fuerza sigue contando dentro de `weekly_hours` (como hoy), pero con su duración real
(`strength_session_minutes` en lugar de 40 fijos).

## 7. Limitaciones y dolor

Si el perfil marca una zona en `strength_limitations`, o hay un ajuste de dolor (`pain`, Stage 5) con zona,
se cambian los ejercicios que la cargan:

| Zona | Se quita | Se pone |
| --- | --- | --- |
| Rodilla | sentadilla profunda, zancada, saltos | sentadilla isométrica en pared o con banda, puente y hip thrust, step-up bajo, peso muerto rumano |
| Tobillo y Aquiles | saltos, gemelo de pie con peso | gemelo isométrico (5×30–45 s), sóleo sentado ligero, trabajo de cadera |
| Cadera | zancada profunda, Copenhague | puente, abducción sin carga, rango corto |
| Lumbar | peso muerto pesado, sentadilla con barra | hip thrust, sentadilla goblet, bird dog, dead bug, prensa |
| Hombro | press por encima de la cabeza, dominadas | remo, face pull con banda, flexiones en plano inclinado |
| Otra (texto) | — | el plan avisa de que revise los ejercicios con un profesional y no cambia nada solo |

- Con **dolor activo** (ajuste `pain` en los últimos 7 días): la sesión pasa a RIR 4, sin saltos y con la
  sustitución de la tabla. Si el dolor dura más de 3 días, se mantiene la recomendación de fisio de la
  Stage 5.
- Con una limitación del perfil (sin dolor activo), solo se sustituye; el volumen no baja.

## 8. Fatiga y sesiones perdidas

- **Fatiga** (modo controlado o descarga del planificador por TSB, VFC, pulso en reposo o cansancio
  indicado): la fuerza pasa a mantenimiento (mitad de series, RIR 4, sin saltos).
- **Carga muscular alta** la semana anterior, con la puntuación que ya calcula `strength.py`
  (`strength_recovery_risk` de 2 o más): la semana siguiente baja un 30 % el número de series.
- **Sesiones perdidas**: si en 2 semanas no se registra ninguna sesión de fuerza, se baja un escalón
  (de construcción a base, de base a adaptación). Con 4 semanas sin fuerza, se vuelve a la adaptación.
- La fuerza es opcional en la semana (`optional: true`, como hoy), pero en base y construcción la web la
  marca como «recomendada» y no como «opcional».

## 9. Registro y seguimiento

Para calcular cargas y progresión hace falta registrar lo que se hace.

- **Registro en la web**: en cada sesión de fuerza del plan, un botón «Registrar» con la lista de ejercicios
  propuestos ya rellena (series, repeticiones y peso propuestos), para corregir lo que cambió y añadir el RIR.
  Se guarda en el mismo registro que `/fuerza` de Telegram, con el mismo formato de entrada, y la sesión del
  plan queda como hecha.
- **Telegram**: `/fuerza` sigue igual. `/fuerza hoy` muestra la sesión del plan de ese día e `iniciar` la
  usa en lugar de los circuitos A y B. Los circuitos A y B siguen para quien no tiene plan.
- **Relojes**: una actividad de fuerza de Garmin o Zepp el día de una sesión de fuerza la marca como hecha
  (solo duración); el plan pide completar las series para poder calcular la progresión.
- Los ejercicios nuevos de la biblioteca (apartado 4) se añaden con sus alias y su grupo muscular al lector de
  entradas (`strength.py`), para que la puntuación de carga los clasifique bien.
- El registro hoy es un documento único con un `owner_id` de Telegram por persona. Para la web hay que
  enlazar la cuenta web con ese `owner_id` (o pasar a la cuenta) sin perder el historial.

## 10. Lo que ve el usuario

- En `/plan`, cada sesión de fuerza muestra título («Fuerza A · pierna pesada y cadera», «Fuerza de
  mantenimiento», «Core y tren superior»), duración y una tabla: ejercicio, series × repeticiones, peso
  propuesto o «elige un peso con RIR 2–3», RIR objetivo y descanso. Cada ejercicio tiene una línea de técnica.
- La descripción en texto (para intervals.icu y Telegram) resume lo mismo en una línea por ejercicio.
- En la previsualización del plan, una línea por semana: fase de fuerza, sesiones y si hay saltos.
- Avisos del apartado 1 (perfil incompleto, discrepancia), 3 (pocas sesiones) y 6 (no caben).

## 11. Validación del plan generado

`strength.validate(sessions, ctx)` devuelve avisos y nunca guarda nada. Comprueba que:

- no hay fuerza de pierna el día antes de una calidad, del fondo largo ni de un objetivo A o B;
- hay al menos 48 h entre dos sesiones de fuerza;
- se respetan los días mínimos antes de un objetivo A o B y después de una prueba (apartado 3);
- ningún ejercicio carga una zona marcada en limitaciones o con dolor activo;
- no hay saltos si no se cumplen los requisitos, y los contactos no pasan del volumen de la fase;
- ningún ejercicio necesita material que la persona no tiene;
- ningún peso propuesto sube más de un incremento respecto a la semana anterior;
- la duración de la sesión cabe en `strength_session_minutes`.

## 12. Pruebas (una por regla)

- Perfil: valores por defecto, nivel deducido del registro, discrepancia perfil–registro.
- Cargas: 1RM estimado con RIR y con RPE, peso propuesto y redondeo por material, mancuerna máxima, sesión de
  calibración sin registro, progresión (subir, mantener, bajar) y el tope de un incremento por semana.
- Fases: volumen y sesiones por fase, mantenimiento en el específico, días antes de objetivos A y B, días
  después de la prueba, sin objetivo activo, `strength_sessions` 0, 1, 2 y 3.
- Ejercicios: patrones por deporte y por distancia o modalidad, plan con dos deportes, sesiones de 20, 30 y
  45 min, alternancia A/B, edad 50+ y 65+.
- Pliometría: requisitos, volumen por fase, progresión de contactos, tope en ciclismo.
- Colocación: cada regla del apartado 6, con 3, 4 y 6 días disponibles y con doble sesión.
- Limitaciones y dolor: cada zona de la tabla y la zona «otra».
- Fatiga, carga muscular alta y sesiones perdidas.
- Registro: desde la web y desde Telegram con la sesión del plan, actividad de reloj que marca hecha.
- Regresión: con `strength_sessions = 0`, los planes de running y ciclismo no cambian.
- Atletas sintéticos: principiante de 10K sin material con 1 sesión; corredor de maratón intermedio con
  mancuernas de 12 kg y 2 sesiones; trail avanzado con molestia de rodilla; ciclista de gran fondo de 58
  años en gimnasio; gravel de 67 años en casa con bandas. Los ejercicios, pesos y días cambian con sus datos
  y ningún valor queda fijo.
- Comprobación con los datos reales de la cuenta de Carlos (solo lectura), como un caso más, no como
  referencia.

## Datos y despliegue

- **Backend**: campos nuevos del perfil (apartado 1) en `web_profile.FIELDS` (sin migración, el perfil es un
  documento). Biblioteca de ejercicios (patrón, material, zonas que carga, técnica) y reglas en
  `apps/bot/app/planning/strength.py`; el planificador sustituye los dos bloques actuales de fuerza
  (running y ciclismo) por una llamada al módulo. El planificador lee el registro de fuerza para cargas,
  nivel y progresión. Cada sesión guarda su lista de ejercicios en el documento de la sesión.
- **Registro**: endpoint web para registrar una sesión de fuerza en el registro existente y enlace de la
  cuenta web con el `owner_id` de Telegram.
- **Web**: sección «Fuerza» en `/perfil`, tabla de ejercicios en `/plan`, botón «Registrar», línea de fuerza
  en la previsualización y duración de la sesión en los ajustes del plan.
- **Telegram**: `/fuerza hoy` e `iniciar` con la sesión del plan.
- **Mac**: sin cambios (las actividades de fuerza ya se sincronizan). Las series de las actividades de fuerza
  de Garmin y el envío de sesiones de fuerza al reloj vía intervals.icu quedan para después.

## Fuera de alcance

- **Hyrox**: Stage 8. El plan entero girará en torno a la prueba (carrera, estaciones y fuerza específica).
- Powerlifting, culturismo o fuerza como objetivo principal.
- Rehabilitación de lesiones: el plan sustituye ejercicios y deriva al fisio, pero no prescribe tratamiento.
- Natación y triatlón.
