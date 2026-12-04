# Guía para configurar y crear un plan con `/plan nuevo`

Esta guía describe el comportamiento implementado en el bot. `/plan nuevo` crea y guarda un plan de siete días; `/plan` muestra el plan guardado sin cambiarlo. El plan es una ventana móvil de siete días, no necesariamente una semana de lunes a domingo.

## Preparación desde Telegram

1. **Comprueba los datos disponibles.** Envía `/estado` para ver la fecha de la última sincronización y el estado de las fuentes. Si falta una sincronización Garmin, envía `/sync` y espera a que termine antes de crear el plan. `/sync` solicita el trabajo; su respuesta no significa que ya haya datos nuevos. `/sync zepp` y `/sync cmf` son otras modalidades de sincronización, pero `/plan nuevo` exige que exista la sincronización Garmin principal.
2. **Revisa el perfil.** Envía `/perfil`. Para fijar el tiempo objetivo de maratón, por ejemplo, envía `/perfil objetivo_maraton 3:40`. El bot permite actualizar campos sueltos y responde con el perfil guardado. Usa `/perfil ayuda` para ver todos los campos admitidos.
3. **Registra las molestias actuales, si las hay.** Por ejemplo, `/checkin molestia gemelo derecho nota aparece al subir ritmo`. Si quieres dejar constancia de que no las hay, usa `/checkin sin molestias nota piernas normales`. El plan consulta el check-in más reciente entre los cinco cargados; un registro posterior puede cambiar el modo de un plan nuevo.
4. **Crea el plan.** Envía exactamente `/plan nuevo`. El bot genera las sesiones, guarda el plan y lo devuelve en la respuesta.
5. **Comprueba lo guardado.** Envía `/plan` para volver a verlo. Si terminó, el bot mostrará su fecha final y te indicará que uses `/plan nuevo`.

Secuencia de ejemplo:

```text
/estado
/sync
/estado
/perfil
/perfil objetivo_maraton 3:40
/checkin sin molestias nota piernas normales
/plan nuevo
/plan
```

Si la sincronización ya está actualizada, no hace falta solicitar otra solo para repetir el plan. Sí conviene revisar la fecha de los datos antes de crearlo.

## Qué puedes configurar hoy

| Entrada | Cómo cambiarla | Efecto directo en `/plan nuevo` |
| --- | --- | --- |
| Tiempo objetivo de maratón | `/perfil objetivo_maraton H:MM` | Se convierte en ritmo objetivo para las sesiones que lo usan. Si no existe, se toma el ritmo objetivo de la carrera en la sincronización; si tampoco existe, se muestra «ritmo maratón». |
| Molestias o dolor | `/checkin ...` | Una molestia o dolor en el check-in más reciente activa el modo `descarga` al crear el siguiente plan. La nota añade contexto al registro, pero por sí sola no activa ese modo. |
| Entrenamiento y recuperación recientes | Actualiza Garmin con `/sync` y comprueba `/estado` | El resumen de carga, fatiga, carrera y bienestar de la sincronización influye en el modo y en la distancia de la tirada larga. |
| Datos generales del perfil | `/perfil` o `/perfil ayuda` | Se guardan para otras funciones del coach. En el generador actual, `objetivo_maraton` es el campo del perfil que modifica directamente el plan. |

`/perfil` admite `sexo`, `edad`, `altura`, `peso`, `fcmax`, `fcreposo`, `fcumbral`, `ftp`, `ritmo_umbral`, `objetivo_maraton`, `marca_maraton` y `nota`. No es necesario rellenarlos todos para ejecutar `/plan nuevo`. Ejemplo de actualización parcial: `/perfil peso 71.5 ftp 235`.

La carrera u objetivo que aparece en el encabezado procede del nombre de carrera incluido en la sincronización. Si no hay nombre, se usa el tiempo objetivo de maratón del perfil; si tampoco existe, aparece «Entrenamiento general». Actualmente no hay un comando de Telegram para establecer directamente el nombre o la fecha de la carrera de este plan.

## Cómo decide el contenido

- **Fechas:** empieza en la fecha más tardía entre el día actual en `Europe/Madrid` y el día siguiente a la fecha de referencia de la sincronización. Termina seis días después. Por eso puede empezar a mitad de semana y cruzar al mes siguiente.
- **Modo `normal`:** usa la plantilla de construcción equilibrada, con dos sesiones de fuerza. Se elige cuando los indicadores evaluados no activan los otros modos.
- **Modo `controlada`:** usa una plantilla de asimilación con una sesión de fuerza. Puede activarse por fatiga media, carga de carrera elevada, relación de carga aguda/crónica superior a 1,3 o señales de recuperación desfavorables.
- **Modo `descarga`:** usa una plantilla de recuperación sin calidad ni fuerza pesada. Puede activarse por molestias o dolor registrados, fatiga alta, pico alto de carga de carrera o riesgo de recuperación elevado.
- **Tirada larga:** su distancia se calcula a partir de las semanas recientes o, si faltan, de las tiradas más largas disponibles. El modo y la cercanía de la carrera aplican límites. No se configura una distancia exacta mediante `/plan nuevo`.
- **Sesiones:** cada modo tiene una distribución predefinida por día de la semana. La generación rellena siete fechas consecutivas con esa plantilla; no construye desde cero un calendario personalizado con los días libres del usuario.

El plan incluye deporte, tipo, descripción y, cuando procede, duración, distancia, intensidad, ritmo objetivo y carácter opcional de cada sesión. Una tirada larga puede tener objetivo de distancia sin rango de duración.

## Qué no acepta el comando

`/plan nuevo` no admite argumentos adicionales: mensajes como `/plan nuevo tres días de bici` no configuran preferencias. Tampoco existen hoy parámetros de Telegram para fijar días de descanso, número de sesiones, días de fuerza, duración exacta, distancia exacta de la tirada larga, fecha de inicio o prohibición de un deporte. Esos cambios requieren ampliar el producto o revisar las plantillas del código.

Crear otro plan con `/plan nuevo` deja el anterior como `superseded` y guarda uno nuevo como activo. Los planes anteriores se conservan para poder interpretar consultas históricas. Cambiar `/perfil`, registrar un `/checkin` o sincronizar datos **no modifica** el plan ya guardado: esos datos se tendrán en cuenta cuando crees otro. `/ajustar` solicita una propuesta, pero no aplica por sí solo cambios a las sesiones guardadas.

## Si el resultado no es el esperado

| Situación | Qué comprobar |
| --- | --- |
| «Necesito una sincronización Garmin» | Ejecuta `/sync`, espera a que finalice y verifica `/estado` antes de repetir `/plan nuevo`. |
| El plan empieza más tarde de lo previsto | Revisa la fecha de la última sincronización: el inicio nunca es anterior al día siguiente de su fecha de referencia ni a hoy en Madrid. |
| Aparece `descarga` | Revisa el último `/checkin` y las señales de carga y recuperación de la sincronización. Un registro de dolor o molestias prevalece en la selección del modo. |
| El objetivo o ritmo no coincide | Revisa `/perfil`, especialmente `objetivo_maraton`, y la información de carrera de la sincronización. |
| `/plan` muestra un plan antiguo | `/plan` consulta; solo `/plan nuevo` genera y guarda otro plan. |

## Referencia de implementación

- Enrutado y requisitos de los comandos: [`apps/bot/app/main.py`](../apps/bot/app/main.py).
- Cálculo del modo, fechas y sesiones: [`apps/bot/app/coach.py`](../apps/bot/app/coach.py), funciones `_weekly_plan_mode`, `_planned_week_sessions` y `build_week_plan`.
- Guardado y conservación de versiones: [`apps/bot/app/store.py`](../apps/bot/app/store.py), función `save_training_plan`.
