# Reglas de entrenamiento de ciclismo (Stage 6)

Estado: **aprobada por Carlos el 18-12-2026**, con el FTP de trabajo según la evidencia reciente (apartado 3).

Ámbito: pruebas de un día en carretera (gran fondo, marcha), gravel y MTB maratón, de 2 a 9 horas.
El planificador sigue siendo determinista (`apps/bot/app/goal_planner.py`); este documento fija las
reglas que añade el módulo de ciclismo (`apps/bot/app/planning/cycling.py`). Ollama no decide ningún número.

Lo que ya existe y se mantiene: fases (base, construcción, específico, afinado, carrera), una semana de
recuperación cada 4 de construcción, subida de carga limitada al 8 % y a 40 TSS por semana, tope de carga
por horas (≈65 TSS por hora de trabajo aeróbico), estado de forma (TSB, VFC, pulso en reposo) y bloque
doble cuando dos objetivos A están a 5 semanas o menos.

## 1. Perfil del recorrido: distancia y desnivel

**Fuente.** El recorrido elegido en el objetivo (`course_name`) dentro de `event.courses`
(`distance_km`, `elevation_m`). Si el objetivo no elige recorrido y el evento tiene varios, se usa el más
largo y se avisa. Si falta el desnivel, el plan se genera como llano y se avisa: «Añade el desnivel del
recorrido para ajustar el plan».

**Densidad de desnivel** (m por km) y tipo de recorrido:

| Densidad | Tipo | Efecto |
| --- | --- | --- |
| < 8 m/km | llano | Sin cambios. |
| 8–18 m/km | rompepiernas | Un bloque del fondo en subida; las series de umbral se hacen en subidas de 8–12 min si las hay. |
| > 18 m/km | montaña | Las dos sesiones de calidad se hacen en subida; el fondo busca el desnivel objetivo (abajo). |

**Duración estimada de la prueba** (sustituye a los 240 min fijos de ahora):

`horas = distancia / velocidad_base + desnivel / 1000 × 0,3`

con velocidad base 30 km/h en carretera, 24 km/h en gravel y 18 km/h en MTB. Si el objetivo tiene meta
de tiempo, se usa esa meta. Ejemplos:

| Prueba | Datos | Densidad | Duración estimada |
| --- | --- | --- | --- |
| Castellón Gravel Race (21-02-2027) | 100 km, 2.700 m | 27 m/km, montaña | 100/24 + 0,81 ≈ **5 h** |
| The Millars UCI Gran Fondo (14-03-2027) | ≈158 km, ≈2.200 m | 14 m/km, rompepiernas | 158/30 + 0,66 ≈ **5 h 55** |

Castellón: datos de castellongravelrace.com (edición 2027), confirmados por Carlos. Millars: datos de
granfondoguide.com, pendientes de confirmar (puede tener también un recorrido corto). Los dos deben estar en
el recorrido del evento en la web.

La carga de carrera pasa a ser `horas × 0,75² × 100` (IF 0,75), en lugar de 256 TSS fijos.

## 2. Horas por semana

- Se mantiene el tope por horas que ya existe.
- **Mínimo recomendado**, solo como aviso: `max(6, duración estimada × 1,5)` horas por semana en las
  fases de construcción y específico. Para Millars serían ≈9 h. Si se planifica con menos, el plan
  avisa: «Con 7 h por semana llegarás justo a una prueba de 6 h: el fondo no podrá pasar de 4 h».
- Reparto: el fondo largo ocupa como mucho el 45 % de las horas semanales y la calidad el 25 %. El resto es
  rodaje suave, deporte secundario y fuerza.

## 3. FTP: qué valor usa el plan

Fuentes posibles, por orden de prioridad:

1. **FTP que indicas al crear el plan** (ajuste en la web). Siempre gana y no genera aviso.
2. **FTP del perfil** (en tu caso 308 W, del test de laboratorio, VT2).
3. **FTP de Garmin** (329 W).
4. **Evidencia reciente**, de los últimos 90 días:
   - el eFTP de intervals.icu (`rolling_ftp`) de la actividad más reciente, si existe;
   - si no, la mejor potencia de 20 min × 0,95.

**Regla de discrepancia** (cuando no indicas un FTP al crear el plan):

- Si el FTP del perfil supera la evidencia en más de un 8 %, el plan usa la evidencia como
  **FTP de trabajo** y avisa. En tu caso: mejor 20 min ≈266 W, así que el FTP de trabajo es 266 × 0,95 ≈
  **253 W**. El perfil (308 W) supera esa cifra en un 22 %.
- Si la evidencia supera el perfil en más de un 5 %, se usa la evidencia y se sugiere actualizar el perfil.
- En cualquier otro caso se usa el perfil.
- **Test de FTP.** Cuando hay discrepancia, la primera sesión de calidad de la siguiente semana de base o
  de construcción pasa a ser un test de 20 min. El FTP no se cambia solo: tras el test, actualizas el perfil.

**Por qué propongo el valor más bajo.** Con 308 W, el umbral de 3×12 min pide 277–308 W. Eso es más de lo
que has sostenido 20 min en 90 días: las series no se pueden completar y la carga planificada se infla.
Con 253 W pide 228–253 W, que es exigente pero realizable. El VT2 de un test en rampa suele quedar por
encima del FTP de 1 hora, y la falta de un esfuerzo máximo reciente de 20 min hace que la evidencia quede
corta. El test resuelve la duda en 2 o 3 semanas.

Texto del aviso: «Tu perfil dice 308 W (test de laboratorio) y tu mejor 20 min de los últimos 90 días es
266 W. Uso 253 W para que las series sean realizables y te propongo un test de 20 min el martes. Si
prefieres otro valor, indícalo en los ajustes del plan».

**Dato necesario.** Hoy el backend no guarda la mejor potencia de 20 min (solo la calcula el coach del Mac
cuando se le pregunta). La sync del Mac añadirá `best_20min_power` a cada salida de Garmin, desde el campo
`maxAvgPower_1200` del resumen de la actividad. Hasta que el Mac se actualice, el planificador usa
`rolling_ftp` de intervals.icu si lo hay. Si no hay ninguna evidencia, usa el perfil sin aviso.

## 4. Intensidad

Zonas (% del FTP de trabajo), igual que las de ahora:

| Sesión | Potencia | Pulso (sin potenciómetro) | Sensación (RPE 1–10) |
| --- | --- | --- | --- |
| Rodaje suave, Z1–Z2 | 55–75 % | por debajo del VT1 | 2–3, conversación fluida |
| Tempo, Z3 | 76–87 % | del VT1 al punto medio VT1–VT2 | 4–5, frases cortas |
| Sweet spot | 88–94 % | 92–97 % del VT2 | 6, pocas palabras |
| Umbral, Z4 | 90–100 % | 95–100 % del VT2 | 7, solo palabras sueltas |
| VO2máx, Z5 | 106–118 % | por encima del VT2 (el pulso tarda en subir: manda la sensación) | 8–9 |

Reparto por fase (se mantiene): base 1 sesión de calidad (tempo); construcción 2 (umbral y VO2máx);
específico 2 (ritmo de carrera); afinado 1 recordatorio corto; recuperación y semana de carrera 0.
Las sesiones de calidad están separadas al menos 48 h entre sí y del fondo duro.

Específico por terreno:

- **Montaña** (> 18 m/km): umbral en subidas de 10–15 min; específico con 3×20 min en subida a 88–94 %.
- **Gravel**: el específico añade cambios de ritmo de 30 s al 120 % (repechos y salidas de curva). Una vez
  por semana, en construcción y específico, el rodaje suave se hace por pista.
- **Gran fondo largo** (> 5 h): el específico incluye bloques de 30–40 min a 80–85 % al final del fondo.

## 5. Fondo largo

- **Punto de partida**: la salida más larga de las últimas 8 semanas, con un mínimo de 2 h. Ahora es un
  valor fijo de 3 h.
- **Progresión**: +15 min por semana de construcción o específico. Las semanas de recuperación hacen el
  65 % y no cuentan para la progresión.
- **Techo**: 85 % de la duración estimada de la prueba, sin pasar de 5 h. Para Castellón serían ≈4 h 15 y
  para Millars 5 h.
- **Desnivel del fondo**: densidad de la prueba × distancia estimada del fondo, hasta el 100 % del desnivel
  de la prueba en las 2 últimas semanas del específico. Por ejemplo: «Fondo de 4 h con ≈2.000 m de
  desnivel».
- **Nutrición**: los fondos de más de 2 h 30 incluyen el recordatorio de 60–90 g de hidratos por hora,
  para practicar lo que se tomará en carrera.
- El fondo de las 2 últimas semanas antes del afinado es un ensayo de carrera: material, comida y ritmo.

## 6. Afinado (tapering)

- **Objetivo A aislado** (con 12 o más semanas de bloque): 2 semanas, al 75 % y al 60 % de la carga pico.
  Con menos de 12 semanas, 1 semana al 60 %. Se mantiene la intensidad (series cortas) y se baja el volumen.
- **Semana de carrera**: 45 % de la carga pico más la carrera. Activación de 45 min el día anterior con
  3×1 min a ritmo de carrera. Sin calidad en los 4 días previos.
- **Dos objetivos A a 5 semanas o menos** (Castellón y Millars están a 3 semanas):
  - Antes del primero se afina solo la semana de carrera, para conservar la forma para el segundo.
  - La semana después del primero es de recuperación (75 % del pico): 2 o 3 días muy suaves y una sesión
    corta de calidad a partir del jueves.
  - Las semanas intermedias son de específico al 82 % del pico.
  - La semana del segundo es de carrera, como arriba.
  - Cambio respecto a ahora: si quedan 3 o más semanas entre los dos, la semana antes del segundo pasa a ser
    de afinado al 70 %. Con exactamente 3 semanas, como en tu caso, quedan recuperación, afinado y carrera.
- **Objetivo B**: 3–4 días más suaves (85 % de la carga de la semana), sin afinado completo. **Objetivo C**:
  95 %, solo se cambia la sesión del día anterior por una activación.

## 7. Sin potenciómetro

Opción en los ajustes del plan: **potencia**, **pulso** o **sensaciones** (`intensity_mode`).

- Por defecto se elige potencia si hay FTP de trabajo y alguna salida de los últimos 60 días con potencia.
  Si no, pulso si hay umbrales de pulso. Si tampoco, sensaciones.
- **Zonas de pulso**, por orden:
  1. VT1 y VT2 del perfil (test de laboratorio);
  2. umbral de lactato (`lactate_hr`) como VT2, con VT1 ≈ 88 % del VT2;
  3. Karvonen con la FC máxima y la de reposo (VT1 ≈ 70 % y VT2 ≈ 88 % de la reserva).
- Cada sesión muestra el rango de pulso y la sensación. En series de menos de 5 min, la sensación manda,
  porque el pulso no se estabiliza.
- La carga estimada de la sesión es la misma en los tres modos, porque sale de la intensidad prevista.
- Aviso en modo pulso: «El pulso sube con el calor, la deshidratación y las horas: en el fondo, si a igual
  sensación el pulso sube más de 10 lpm, baja el ritmo en lugar de perseguir la zona».

## 8. Mínimos y casos no admitidos

- **Historial mínimo**: 4 salidas en bici en las últimas 6 semanas. Con menos, se genera solo base
  (sin VO2máx) y se avisa.
- **Menos de 3 semanas hasta la prueba**: no se planifica construcción; solo mantenimiento y afinado, con aviso.
- **No admitido** (aviso, sin plan): pruebas de más de 9 h estimadas (ultras), pruebas por etapas, contrarreloj
  y pista. Triatlón sigue fuera de alcance.
- Si falta el FTP y no hay pulso: modo sensaciones, con aviso.

## 9. Validación del plan generado

`cycling.validate(plan)` devuelve avisos y nunca guarda nada. Comprueba que:

- ninguna semana supera el tope de carga por horas;
- el fondo no pasa del techo del apartado 5 ni del 45 % de las horas;
- no hay 2 sesiones duras en días consecutivos ni calidad en los 4 días previos a un objetivo A;
- en las sesiones de potencia, las del umbral no superan la mejor potencia de 20 min (si se conoce);
- cada sesión tiene un objetivo en el modo elegido (W, lpm o RPE).

## 10. Pruebas (una por regla)

- Densidad de desnivel y tipo de recorrido; recorrido elegido frente al más largo; desnivel ausente.
- Duración estimada (carretera, gravel, MTB, con meta de tiempo).
- FTP: valor indicado al crear el plan; perfil frente a evidencia por encima del 8 %; evidencia por encima
  del 5 %; sin evidencia; programación del test de 20 min.
- Zonas de pulso: VT1/VT2, solo lactato, Karvonen; modo sensaciones; elección automática del modo.
- Fondo: punto de partida, progresión, techo, desnivel e hidratos.
- Afinado: objetivo aislado de 12 o más semanas y de menos; doble A a 3 semanas (recuperación, afinado y
  carrera); objetivos B y C.
- Historial insuficiente, menos de 3 semanas y caso no admitido.
- Regresión: los planes de running y mixtos no cambian.
- Caso real: Castellón Gravel y Millars con CTL 63, 9 h por semana y FTP de trabajo 253 W.

## Despliegue

- Backend: solo código, sin migración (el desnivel ya está en `sport_events.courses`).
- Mac: la sync añade `best_20min_power`. Hace falta actualizar el runtime, siempre con aprobación previa.
- Web: selector de potencia, pulso o sensaciones en los ajustes del plan, y avisos del FTP y del desnivel.
