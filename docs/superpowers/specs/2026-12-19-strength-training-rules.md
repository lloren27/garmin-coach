# Reglas de fuerza según el objetivo (Stage 7)

Estado: **borrador v2 para aprobación de Carlos** (19-12-2026). Incorpora los siete cambios, los tres
ejemplos y los ocho casos de prueba de su
[revisión](../../2026-12-19-stage7-revision-fuerza.md), que se acepta entera.

Cambio de orden acordado el 19-12-2026: la Stage 7 deja de ser el generador de Hyrox y pasa a ser la fuerza
orientada al objetivo del usuario (running o ciclismo), como parte de su perfil y de su plan semanal. Hyrox
pasa a la **Stage 8**, donde todo el plan de la semana girará en torno a la prueba.

Ámbito: fuerza complementaria para objetivos de running (5K, 10K, media, maratón y trail hasta 50 km, como
en la Stage 5) y de ciclismo (carretera, gran fondo, gravel y MTB, como en la Stage 6), y fuerza general
cuando no hay objetivo activo. El planificador sigue siendo determinista (`apps/bot/app/goal_planner.py`);
este documento fija las reglas del módulo nuevo `apps/bot/app/planning/strength.py`. Ollama no decide
ningún ejercicio, serie ni carga.

**Principio: todo se adapta a cada persona.** Ningún peso, ejercicio, número de series ni día está fijado para
un atleta concreto. Y la adaptación no sale de datos indirectos (la distancia de la prueba, la edad o el número
de registros), sino de **qué ejercicios domina la persona, qué carga ha tolerado y cómo llega a su siguiente
sesión importante**. Las cifras de este documento son ejemplos para comprobar las reglas; los márgenes de
días y los porcentajes son valores conservadores del producto, no conclusiones de la evidencia.

**Criterio de éxito.** La fuerza funciona si la persona progresa o mantiene la fuerza en una variante estable
**y puede completar sus sesiones clave** de carrera o bici (series, intervalos, tirada o salida larga). Si sube
el 1RM estimado pero recorta una y otra vez las series del jueves por piernas cargadas, el plan ajusta el día o
la dosis (apartado 8).

**Lo que hay hoy y cambia:**

- El plan pone hasta 3 sesiones de fuerza (`strength_sessions`, por defecto 1) de 40 min fijos, siempre con
  el mismo texto («Fuerza general: sentadilla, peso muerto rumano, zancadas y core. 3 series»), opcionales y
  solo en base, construcción y recuperación. En el específico y el afinado desaparece.
- Da igual el objetivo: la sesión es la misma. No hay series, repeticiones, esfuerzo, carga ni progresión.
- El registro de Telegram (`/fuerza`, `apps/bot/app/strength.py`) tiene dos circuitos fijos (A y B), calcula
  volumen y una puntuación de carga muscular, y el coach la usa para la recuperación. El planificador no lee
  ese registro y la web no permite registrar fuerza. Cada entrada admite varias series con un único RIR.
- Las actividades de fuerza de Garmin y Zepp llegan como deporte `strength`, solo con duración.

Se mantiene: el ajuste `strength_sessions` (0 a 3), que la fuerza cuente dentro de las horas semanales, el
trabajo por repeticiones en reserva (RIR), no poner fuerza el día antes de una calidad de carrera, un registro
común, y la previsualización y guardado solo con confirmación.

## 1. Perfil de fuerza: asistencia, experiencia y capacidad por separado

Nueva sección «Fuerza» en `/perfil`, guardada en el documento `athlete_profile` (sin migración). Todos los
campos son opcionales. Lo que falta queda como **desconocido**, nunca se rellena con una suposición.

| Campo | Valores | Si falta |
| --- | --- | --- |
| `strength_load_experience` | experiencia declarada con cargas: ninguna · algo (técnica básica) · entreno con cargas de forma habitual | desconocida |
| `strength_jump_experience` | experiencia declarada con saltos: ninguna · comba o saltos suaves · pliometría habitual | ninguna |
| `strength_equipment` | peso corporal · bandas · mancuernas o kettlebell (pesos disponibles) · barra y discos · máquinas (cuáles) · cajón o banco | peso corporal |
| `strength_session_minutes` | 20 · 30 · 45 | 30 |
| `strength_limitations` | lista de entradas (abajo) | ninguna |
| `strength_same_day_ok` | puede hacer fuerza el mismo día que una sesión de calidad | no |

El número de sesiones por semana sigue siendo el ajuste del plan (`strength_sessions`). **La edad y el sexo no
cambian ninguna regla.**

**Tres cosas distintas que el plan guarda por separado:**

1. **Asistencia**: sesiones de fuerza hechas (fecha y duración). La acreditan el reloj, Telegram y la web.
   Mide constancia, no capacidad: doce actividades de reloj pueden ser doce sesiones de core.
2. **Experiencia declarada** con cargas y con saltos (los dos campos de arriba).
3. **Capacidad por ejercicio**: para cada variante (por ejemplo «prensa en máquina», «sentadilla goblet»,
   «step-up con mancuernas»), las series confirmadas con peso, repeticiones y esfuerzo (apartado 2), y si la
   persona la marca como «la domino» y «la tolero bien». Solo una serie confirmada de esa variante da kilos.

**Sin registros recientes.** Si hay sesiones antiguas pero ninguna en 4 semanas, el plan no manda a
adaptación directamente: pregunta «¿Has seguido entrenando fuerza sin registrarlo?». Si sí, mantiene los
datos de capacidad y la primera sesión confirma los pesos. Si no, o no contesta, empieza con adaptación
(apartado 3) en las variantes sin series recientes.

**Una sesión, un registro.** Una misma sesión puede llegar del reloj, completarse en la web y verse en
Telegram. Se vincula a la sesión del plan del mismo día y cuenta una sola vez. Si hay dos candidatas
(dos sesiones de fuerza el mismo día, o una actividad de reloj sin sesión del plan), se pide confirmación
antes de vincular.

**Limitaciones.** Cada entrada tiene zona o movimiento, y un tipo:

| Tipo | Qué hace el plan |
| --- | --- |
| Antecedente resuelto | Nada por sí solo; no veta ningún patrón. Queda como contexto. |
| Movimiento que hoy provoca síntomas | Omite ese movimiento y su progresión (apartado 7). |
| Restricción indicada por un profesional | Se respeta tal como la escribe la persona (movimientos o cargas prohibidos). |

## 2. Una sola regla para «¿qué peso pongo hoy?»

No se pide un test de 1RM. La carga sale de lo que la persona confirma que ha hecho.

**Registro de cada serie.** El esfuerzo se anota como RIR de la última serie o RIR por serie, y queda claro cuál
de los dos es (hoy «8/7/6, RIR 2» es ambiguo). El RPE se convierte a RIR (`RIR = 10 − RPE`) solo si es el RPE de
la serie en la escala de repeticiones en reserva; un esfuerzo global de la sesión («8/10») no se convierte.
El peso se guarda con la variante, si es por mano o total, la máquina y los incrementos disponibles. Las series
propuestas o precargadas solo pasan al historial cuando la persona confirma lo realizado.

**Regla de la siguiente carga** (en este orden, la primera que aplica decide):

1. **Mantener o bajar** si la semana lo pide (apartado 8) o si en la última sesión comparable faltaron
   repeticiones o el RIR quedó 2 o más por debajo del objetivo: se repite el peso (o −5 % si pasó dos veces
   seguidas).
2. **Esfuerzo desconocido** (sin RIR fiable): se repite el peso; si no hay peso, se calibra.
3. **Subir (doble progresión)**: si en las 2 últimas sesiones comparables de esa variante se completaron todas
   las series en el tope del rango con el RIR objetivo o más margen, se busca una subida del 2,5–5 %. Si el
   siguiente peso disponible supone más de un 10 % (por ejemplo, de dos mancuernas de 8 kg a dos de 10 kg,
   un 25 %), **no se fuerza**: se progresa dentro del rango (una repetición más por serie o una serie más) o se
   repite la carga. Nunca hay «como mínimo un incremento».
4. **En otro caso**, se repite el último peso bien tolerado de esa variante.

- La referencia es siempre **el último peso bien tolerado de la misma variante** y las últimas exposiciones
  comparables. Una serie excepcional de hace semanas no empuja la carga.
- El **1RM estimado** (Epley con RIR, `peso × (1 + (reps + RIR) / 30)`) solo se usa para orientar un cambio de
  rango de repeticiones (por ejemplo, de 3×8 a 3×5 al pasar a construcción), y solo con una serie reciente y
  fiable (RIR anotado de esa serie, 3 o menos). Ejemplo: 60 kg × 8 con RIR 2 → 1RM ≈ 80 kg; para 5
  repeticiones con RIR 2 orienta 80 / 1,233 ≈ 65 kg, redondeado hacia abajo al material (62,5 kg con barra).
- **Ningún máximo se transfiere entre variantes**, gimnasios o máquinas. Al cambiar de variante, la primera
  sesión calibra.
- **Sin registro de esa variante**: «elige un peso con el que terminarías cada serie con 2–3 repeticiones de
  margen y anótalo».
- **Material insuficiente**: se ofrece la variante entrenable más exigente y la sesión dice qué estímulo da.
  Una sentadilla sin carga que admite veinte repeticiones cómodas se presenta como «resistencia muscular de
  pierna», no como fuerza máxima aunque la fase sea de construcción, y se sugiere qué material permitiría
  progresar.

## 3. Fases: la fase pone el techo, la experiencia decide qué parte se hace

La fuerza sigue las fases que ya calcula el planificador. Cada fase fija un **techo** de sesiones y de
exigencia; lo que la persona hace dentro de ese techo depende de su capacidad por ejercicio.

| Fase del plan | Techo de la fuerza | Sesiones (techo) | Principales (techo) |
| --- | --- | --- | --- |
| Base | fuerza | 2 | 3×6–10, RIR 2–3 |
| Construcción | fuerza máxima | 2 | 3–4×4–6, RIR 2 |
| Específico | mantenimiento: ejercicios conocidos y tolerados, poco volumen | 1 (2 si ya las venía tolerando y caben) | 2–3×4–6, RIR 2–3 |
| Afinado | mantenimiento corto, sin ejercicios nuevos | 1 solo en la primera semana de un afinado de 2 semanas; 0 en los demás | 2×3–5, RIR 3 |
| Semana de carrera | — | 0 | — |
| Recuperación (cada 4 semanas) | descarga | 1 | mitad de series, RIR 3–4 |
| Sin objetivo activo | fuerza general | 2 (3 si la experiencia con cargas es habitual) | 3×6–10, RIR 2–3 |

**Adaptación** (prevalece sobre la tabla): para cada variante sin series confirmadas, o con experiencia con
cargas «ninguna» o desconocida, 2×10–12 a RIR 3–4 hasta tener **4 sesiones confirmadas** de esa variante con
RIR anotado y marcada como «la domino». Solo entonces puede pasar a los rangos de la fase. El calendario de la
carrera no adelanta ese paso: un principiante que entra en mitad del específico hace la adaptación con el techo
de sesiones del específico.

- **Una sesión semanal es una opción válida**, no un mínimo. Mensaje: «Con una sesión semanal priorizaremos
  los ejercicios principales y seguiremos tu progreso». No hay aviso de que «ganarás poca fuerza».
- **Sesiones por semana** = `min(strength_sessions, techo de la fase)`. Con `strength_sessions = 0` no hay
  fuerza ni aviso.
- **Margen antes de una prueba** (valores conservadores del producto): la última sesión con pierna es como
  mínimo 7 días antes de un objetivo A (5 días si es un 5K o 10K) y 3 días antes de un objetivo B. Un objetivo
  B largo o con mucha bajada (trail con más de 1.000 m negativos, o una prueba de bici de más de 4 h) usa el
  margen de un A. Un objetivo C no cambia la fuerza.
- **Después de la prueba**: sin fuerza de pierna los mismos días sin carrera de la Stage 5 (3 a 7 días según la
  distancia) o 4 días tras una prueba de bici de más de 4 h; luego, una semana con ejercicios conocidos y la
  mitad de series.
- **Prioridad de restricciones**: primero objetivos A/B y sus márgenes, después dolor y restricciones, después
  la fase (techo) y por último la capacidad por ejercicio. Si una semana es a la vez de carrera y de descarga,
  manda la de carrera.

## 4. Ejercicios según el objetivo

Las sesiones se construyen por **patrones**. El ejercicio concreto sale del material, de las variantes que la
persona domina y tolera, y de sus limitaciones. Se prefieren siempre las variantes conocidas.

**Running** (prioridad de arriba abajo):

| Patrón | Para qué | Ejemplos según material |
| --- | --- | --- |
| Principal de pierna | producir fuerza, progresar y repetir con técnica estable; bilateral o unilateral, la que se pueda cargar | prensa, sentadilla goblet o con barra, peso muerto con trap bar, sentadilla búlgara, step-up con carga |
| Gemelo y sóleo | el tejido más cargado al correr | elevación de talones de pie, o sentado / con rodilla flexionada |
| Bisagra de cadera | cadena posterior | peso muerto rumano, puente a una pierna, hip thrust |
| Cadera lateral y core | control de pelvis | abducción con banda, Pallof press, plancha lateral |
| Saltos (opcional) | economía de carrera en determinadas condiciones | según el apartado 5 |

- **5K y 10K**: más prioridad al principal pesado. Los saltos se ofrecen según experiencia, tolerancia y la
  semana real, sin cuota por la distancia.
- **Media y maratón**: gemelo y sóleo entre las prioridades, con un ejercicio. Un segundo solo si cabe y la
  respuesta en la tirada larga lo aconseja (piernas bien al día siguiente, sin molestias de pantorrilla).
- **Trail**: el generador mira el **desnivel negativo** de la semana (planificado y de los últimos 7 días,
  cuando esté disponible). Los excéntricos (step-down lento) se introducen poco a poco en semanas con poco
  descenso. Si la bajada en el monte sube mucho (más de un 30 % sobre la media de 4 semanas, o un fondo con
  bajada larga), se quita primero el excéntrico del gimnasio. Sin datos de desnivel negativo, el excéntrico
  solo aparece en base y nunca en la semana de un fondo de montaña.

**Ciclismo** (prioridad de arriba abajo):

| Patrón | Para qué | Ejemplos según material |
| --- | --- | --- |
| Principal dominante de rodilla | fuerza pesada de piernas (la evidencia más directa: eficiencia y rendimiento) | prensa, sentadilla, sentadilla búlgara |
| Principal de cadera | segundo movimiento pesado | peso muerto rumano, hip thrust, peso muerto con trap bar |
| Core y tren superior | postura y manejo | plancha, bird dog, remo, flexiones |
| Agarre o tracción (gravel y MTB) | solo si el terreno, una dificultad que cuenta el ciclista y el tiempo lo justifican | farmer's carry, remo con una mano, dominadas |
| Saltos (opcional) | finalidad explícita: salud ósea (el ciclismo no tiene impacto) | según el apartado 5 |

- El **kettlebell swing** es potencia de cadera (bisagra balística con los pies apoyados), **no impacto**.
- No hay regla de planchas largas por la duración de la prueba ni promesas de evitar dolor lumbar.
- **Dos deportes** (objetivo de bici y carrera secundaria): patrones del deporte del objetivo; gemelo y sóleo si
  corre 2 o más días por semana y cabe.

**Presupuesto de tiempo de la sesión.** Cada sesión se calcula sumando calentamiento (5 min), series de
aproximación del principal, series de trabajo (por lado si es unilateral), descansos (2–3 min en el principal,
60–90 s en el resto) y 30–60 s de transición por cambio de ejercicio. Se añaden ejercicios por orden de
prioridad mientras quepan en `strength_session_minutes`. **Se quitan accesorios antes de acortar los descansos
del principal.** Si solo cabe un principal bien hecho y un complemento breve, esa es la sesión. No hay circuito
obligatorio: un circuito convierte la fuerza en otro esfuerzo de resistencia. El tiempo sobrante no obliga a
añadir accesorios.

Con 2 sesiones se alternan **A** (principal de rodilla y bisagra) y **B** (principal unilateral, pantorrilla o
tren superior y saltos si tocan). Con 1, lo más prioritario de las dos.

## 5. Saltos: por tipo de ejercicio y por respuesta

Los saltos son opcionales y nunca una cuota por distancia. Requisitos: experiencia con saltos declarada (o una
exposición previa confirmada), sin síntomas activos en el movimiento, y en running haber corrido sin dolor las
2 últimas semanas. Si no se cumplen, se omiten y la sesión dice por qué. La comba también pasa este filtro.

- **Biblioteca por ejercicio**: cada salto tiene su unidad de recuento (contactos, saltos o repeticiones por
  pierna), si es bilateral o unilateral y su exigencia (1 baja: comba, pogo; 2 media: saltos al cajón subiendo,
  saltos laterales; 3 alta: multisaltos, saltos unilaterales). Treinta contactos de comba y treinta multisaltos
  no son lo mismo.
- **Empezar**: una exposición breve y conocida (por ejemplo 2–3 series de 10 contactos de exigencia 1), al
  principio de la sesión tras calentar.
- **Progresar una dimensión cada vez** (volumen o exigencia, no las dos), solo si la persona confirma buena
  ejecución, sin molestias al día siguiente y su siguiente sesión clave completada con normalidad.
- Las cuestas, las series rápidas y las bajadas cuentan como contexto de carga de esa semana (pueden hacer que
  se omitan los saltos), sin inventar equivalencias en contactos.
- En ciclismo puro, los saltos son una opción con finalidad explícita (salud ósea), de exigencia 1–2.

## 6. Colocación en la semana

1. Nunca el día antes de una calidad (de carrera o de bici), del fondo largo ni de un objetivo A o B.
2. Dos sesiones de fuerza separadas al menos 48 h.
3. Por defecto, en días suaves o libres. Si `strength_same_day_ok` es sí, puede ir el mismo día que una calidad:
   **primero la sesión deportiva prioritaria** y después la fuerza; dejar unas horas entre las dos es una
   recomendación práctica, no una regla. Los saltos no se ponen detrás de una sesión de resistencia el mismo día
   (la interferencia pesa más en la fuerza explosiva).
4. El día después del fondo largo solo cabe una sesión sin pierna (core y tren superior).
5. Si no hay días válidos para todas las sesiones, se ponen las que quepan y se explica.

La fuerza cuenta dentro de `weekly_hours` con la duración real calculada en el apartado 4.

## 7. Limitaciones y dolor

La zona del dolor no dice la causa ni qué ejercicio se tolera, así que **no hay sustituciones ni protocolos
automáticos por zona**.

- **Antecedente resuelto**: no cambia nada.
- **Movimiento que provoca síntomas** (en el perfil o en un ajuste de dolor `pain` de la Stage 5 con zona): se
  omiten ese movimiento y su progresión. Solo se ofrece una alternativa si la persona la tiene marcada como
  tolerada; si no, ese bloque queda fuera y la sesión explica el motivo.
- **Restricción profesional**: se respeta tal cual.
- **Dolor nuevo que empeora o limita la función**: el plan recomienda valoración profesional en ese momento, sin
  esperar a un umbral de días. Lo mismo para la zona «otra».
- Si la alternativa también provoca síntomas, se omite el bloque. El validador comprueba las restricciones y las
  respuestas individuales, no una lista fija de ejercicios por zona.

## 8. Respuesta del atleta, fatiga y una sola reducción

La puntuación de carga muscular que ya calcula `strength.py` (`strength_recovery_risk`) **no recorta nada por
sí sola**: hoy suma 2 puntos con 18 series de pierna en 7 días, y dos sesiones del propio plan con tres
ejercicios de pierna a tres series ya llegan. Pasa a ser una señal para revisar la respuesta.

**Qué se mira:**

- La carga hecha frente a la planificada y frente a las semanas que se toleraron bien.
- Dos preguntas cortas tras una sesión de fuerza y antes de la siguiente sesión clave: «¿Tienes agujetas que te
  limiten el movimiento?» y, tras la sesión clave, «¿Notaste las piernas cargadas por la fuerza?».
- Si la sesión clave siguiente se completó, se recortó o se cambió (lo que ya registra el plan).

**Qué se decide:**

- Si la carga superó lo habitual o la persona cuenta interferencia, se reducen **primero los accesorios** y
  después las series del principal. Si la interferencia se repite (2 sesiones clave afectadas en 3 semanas), se
  cambia el día de la fuerza o se baja la dosis, con la explicación.
- **Fatiga** del planificador (modo controlado o descarga por TSB, VFC, pulso en reposo o cansancio indicado):
  mitad de series, RIR 3–4, sin saltos.
- **Una sola reducción por semana**: si coinciden varios motivos (semana de recuperación, fatiga, carga alta,
  interferencia), se aplica la mayor de ellas, no la suma, y se explica la causa principal.
- **Sesiones perdidas**: sin sesiones confirmadas en 2 semanas, se repite el último peso tolerado. Con 4
  semanas, la pregunta del apartado 1.
- La fuerza sigue siendo `optional: true`; en base y construcción la web la marca como «recomendada».

## 9. Registro y seguimiento

- **Web**: en cada sesión de fuerza del plan, «Registrar» con lo propuesto precargado (variante, series,
  repeticiones, peso por mano o total), para corregir lo hecho, anotar el RIR (de la última serie o por serie) y
  marcar «la domino» y «la tolero bien». Solo al confirmar pasa al historial. Se guarda en el mismo registro que
  `/fuerza`.
- **Telegram**: `/fuerza` sigue igual; `/fuerza hoy` muestra la sesión del plan e `iniciar` la usa. Los
  circuitos A y B siguen para quien no tiene plan. El lector de entradas añade el RIR por serie y por mano.
- **Relojes**: una actividad de fuerza el día de una sesión del plan la vincula (apartado 1) y acredita
  asistencia y duración; los kilos solo llegan al confirmar las series.
- **Regenerar el plan** el mismo día no vuelve a subir la carga: la regla usa sesiones confirmadas, no
  propuestas.
- Los ejercicios nuevos se añaden con sus alias y su grupo muscular al lector (`strength.py`).
- El registro es hoy un documento único con un `owner_id` de Telegram por persona: hay que enlazar la cuenta
  web con ese `owner_id` sin perder el historial.

## 10. Lo que ve el usuario

- En `/plan`, cada sesión de fuerza muestra título («Fuerza A · prensa y bisagra», «Mantenimiento», «Core y
  tren superior»), duración calculada y una tabla: ejercicio y variante, series × repeticiones, peso propuesto
  o «elige un peso con RIR 2–3», RIR objetivo, descanso y una línea de técnica; y, si se omitió algo, por qué
  («Sin saltos esta semana: fondo con bajada larga el sábado»).
- La descripción en texto (intervals.icu y Telegram) resume lo mismo, un ejercicio por línea.
- En la previsualización, una línea por semana con la fase de fuerza y las sesiones.

## 11. Ejemplos de salida esperada

Para personas ya familiarizadas con esos ejercicios (de la revisión de Carlos):

| Caso | Salida | Qué se observa después |
| --- | --- | --- |
| Corredora de 10K, una sesión de 20 min, tolera prensa y gemelo, sin experiencia con saltos | 5 min de calentamiento y aproximación, prensa 3×5 a RIR 2–3 con 2 min entre series, gemelo de pie 2×8 con 60–90 s. Sin saltos. | Si mantiene técnica y carga y completa su siguiente sesión de series con normalidad, se conserva la dosis. |
| Ciclista de gran fondo de 58 años, gimnasio, 30 min, fase específica, salida larga el domingo | Una sesión el martes si encaja con sus intervalos: prensa 3×5 a RIR 2–3 y peso muerto rumano 2×6 a RIR 3, con 2–3 min de descanso. El tiempo sobrante no obliga a añadir accesorios. | Si llega con piernas cargadas a los intervalos de forma repetida, se revisa primero el día y luego las series. La edad no añade otra sesión. |
| Corredor de trail con bajada larga prevista y poca exposición reciente a descensos | Al inicio de la semana, una sesión corta con ejercicios conocidos, sin step-down adicional. | La tolerancia a la bajada y la recuperación deciden si se reintroducen excéntricos la semana siguiente. |

## 12. Validación del plan generado

`strength.validate(sessions, ctx)` devuelve avisos y nunca guarda nada. Comprueba que:

- no hay fuerza de pierna el día antes de una calidad, del fondo largo ni de un objetivo A o B, y se respetan los
  márgenes antes y después de una prueba;
- hay al menos 48 h entre dos sesiones de fuerza;
- ningún ejercicio incluye un movimiento con síntomas o restringido, ni una alternativa no marcada como tolerada;
- no hay saltos sin los requisitos del apartado 5, y la progresión cambia una sola dimensión;
- ningún ejercicio necesita material que la persona no tiene;
- ninguna carga propuesta sube más de lo que permite el apartado 2, ni se transfiere entre variantes;
- la duración calculada (con lados, descansos y transiciones) cabe en `strength_session_minutes`;
- hay como mucho una reducción por semana, con su causa.

## 13. Pruebas

**Reglas** (una por regla): perfil y desconocidos; asistencia frente a capacidad; pregunta tras 4 semanas sin
registros; vinculación de una sesión desde varias fuentes; regla de la siguiente carga en sus cuatro pasos;
incremento disponible mayor del 10 %; RIR por serie y de la última serie; RPE de serie frente a esfuerzo de
sesión; adaptación hasta 4 sesiones confirmadas; techo por fase y prioridad de restricciones; márgenes antes y
después de la prueba (incluido B largo o con bajada); patrones por deporte y modalidad; desnivel negativo en
trail; presupuesto de tiempo con 20, 30 y 45 min; saltos (requisitos, biblioteca, progresión de una
dimensión); colocación con 3, 4 y 6 días y con doble sesión; limitaciones por tipo; respuesta e interferencia;
una sola reducción; regresión con `strength_sessions = 0` (los planes de running y ciclismo no cambian).

**Casos de la revisión de Carlos:**

| Situación | Resultado esperado |
| --- | --- |
| Doce sesiones de reloj, sin detalle y sin experiencia declarada de saltos | Se reconoce asistencia. Ningún kilo deducido ni salto desbloqueado. |
| Una sesión importada que se completa en la web y se consulta en Telegram | Una sola exposición. Solo las series confirmadas alimentan la progresión. Regenerar el plan ese día no vuelve a subir la carga. |
| Cambia el gimnasio, el peso aparece por mano o la siguiente mancuerna sube un 25 % | No se transfieren máximos entre variantes ni se fuerza ese incremento. |
| Una deportista de 49 años cumple 50 en el bloque específico | Con los demás datos iguales, sigue recibiendo la dosis que toleraba. |
| Semana de descarga con fatiga y 18 series de pierna la semana anterior | Una sola reducción, con su causa. |
| Semana de carrera que también es de descarga, o principiante que entra en mitad del específico | Primero A/B y restricciones; la fase es un techo; la experiencia decide qué parte se hace. |
| Sesión de 20 min con un ejercicio unilateral y descansos largos | El tiempo incluye los dos lados y los descansos; los accesorios se omiten si no caben. |
| Molestia activa que también aparece con el sustituto, o registrada como «otra» | Se omite el bloque y se explica. Ningún protocolo de rehabilitación por zona. |

Además, atletas sintéticos de varios perfiles (sin material, mancuernas limitadas, gimnasio; con y sin
experiencia; con y sin limitaciones) para comprobar que ejercicios, pesos y días cambian con sus datos. Y la
cuenta de Carlos (solo lectura) como un caso más, no como referencia.

**Validación en uso** (durante un bloque, después de desplegar): asistencia real, evolución de repeticiones o
carga en una variante estable, y cuántas sesiones clave se modifican por piernas cargadas atribuidas a la fuerza.
Un 1RM estimado que sube no demuestra por sí solo mejora en carrera o bici.

## Datos y despliegue

- **Backend**: campos nuevos del perfil en `web_profile.FIELDS` (sin migración). Biblioteca de ejercicios y
  saltos (patrón, variante, material, unidad, exigencia, técnica) y reglas en `apps/bot/app/planning/strength.py`;
  el planificador sustituye sus dos bloques de fuerza por una llamada al módulo y lee el registro. Cada sesión
  guarda su lista de ejercicios. Registro con variante, peso por mano o total, RIR por serie o de la última
  serie, «la domino» y «la tolero», y vínculo con la sesión del plan.
- **Respuesta**: las dos preguntas del apartado 8 en la web (y en Telegram si es sencillo).
- **Registro web**: endpoint y enlace de la cuenta web con el `owner_id` de Telegram.
- **Web**: sección «Fuerza» en `/perfil`, tabla de ejercicios en `/plan`, «Registrar», preguntas de respuesta y
  duración de la sesión en los ajustes del plan.
- **Telegram**: `/fuerza hoy` e `iniciar` con la sesión del plan; RIR por serie.
- **Mac**: el desnivel negativo de las actividades (Garmin `elevationLoss`, intervals.icu) aún no se
  sincroniza. Hace falta para la regla de trail; es un cambio del sync del Mac, siempre con aprobación previa.
  Hasta entonces se aplica la regla sin datos del apartado 4. Las series de las actividades de fuerza de Garmin y
  el envío de sesiones de fuerza al reloj quedan para después.

## Fuera de alcance

- **Hyrox**: Stage 8. El plan entero girará en torno a la prueba.
- Powerlifting, culturismo o fuerza como objetivo principal.
- Rehabilitación: el plan omite movimientos y recomienda valoración, pero no prescribe tratamiento.
- Natación y triatlón.
