# Stage 2b: validación funcional local en navegador

Validación ejecutada en Chrome headless contra el frontend real, el backend de la rama y PostgreSQL desechable local por HTTPS. Se usaron exclusivamente datos sintéticos. Las pruebas automáticas de navegador utilizaron una copia separada del plan preparado para la revisión personal, por lo que este conserva sus siete sesiones sin vínculos iniciales.

## Recorridos verificados

- Sesiones sencillas de carrera y ciclismo: vinculación sin confirmar automáticamente y confirmación de resultado.
- Fuerza: vinculación con resultado pendiente.
- Dos tramos de carrera: orden, selección de tramo y vínculo independiente para cada uno.
- Brick ciclismo/carrera: cobertura parcial, resultado parcial, reapertura, cobertura completa con resultado aún pendiente y confirmación explícita.
- Sustitución: el botón de vincular permanece desactivado sin aceptación; después de aceptarla se confirman vínculo y resultado. Se comprobó reapertura y desvinculación.
- Persistencia tras recargar, plan histórico visible, dos pestañas con respuesta HTTP 409 y actualización de revisión, y viewport móvil de 390 px sin desbordamiento horizontal.
- Con Stage 2b apagado y esquema nuevo: un vínculo sencillo de Stage 2a funciona y se rechaza una escritura ambigua de un brick con 409. Tras reactivar el flag, se compararon exactamente estado, componentes y vínculos del brick y de una sustitución confirmada: permanecieron sin cambios. La interfaz volvió a mostrarlos.

## Correcciones surgidas durante la revisión

Los selectores de tramos mostraban deportes en inglés y no distinguían dos tramos del mismo deporte. Ahora usan nombres en español y números de tramo; la lista ordenada no duplica el número y las actividades también muestran nombres legibles. Se añadieron comprobaciones en Vitest.

El 409 por intentar modificar una sesión multicomponente con Stage 2b apagado se explicaba como un conflicto de revisión. Ahora la API distingue este caso y la interfaz explica que debe activarse Stage 2b. La prueba HTTP verifica que no cambia la revisión y Vitest comprueba el mensaje; también se comprobó en Chrome.

Tras las correcciones: 25 pruebas enfocadas backend con PostgreSQL desechable correctas; 56 pruebas Vitest correctas; build Vite correcto. Una primera ejecución Vitest falló porque una expectativa anterior seguía esperando `running` en lugar de `Carrera`; se actualizó la expectativa y la suite completa pasó.

La revisión personal del usuario queda pendiente. El entorno de revisión utiliza una base temporal y no debe considerarse persistente. El certificado local existente se reutilizó en modo lectura. No se conectó Railway ni se cambiaron bases, contenedores o servicios operativos. La [propuesta de despliegue](2026-12-15-stage2b-deployment-proposal.md) queda para aprobación posterior.

## Estabilización posterior de la interfaz

La interfaz agrupa las actividades bajo cada tramo en orden, distingue lo previsto de lo realizado, destaca las sustituciones confirmadas y muestra el título original cuando el título visible describe varios deportes. Las métricas previstas se muestran a nivel de sesión y las realizadas junto a cada actividad cuando están disponibles; el contrato actual no proporciona objetivos por componente ni intensidad realizada. Los controles de corrección, reapertura y desvinculación están en un panel desplegable, y los controles de vinculación no aparecen en sesiones cerradas.

Se comprobó en Chrome sobre una copia sintética la vista de escritorio y móvil (390 px), sin desbordamiento horizontal; el selector de tramo tiene fondo oscuro. El flujo de edición de un brick incluyó reapertura, desvinculación, parcial, segundo vínculo y confirmación completa. Las pruebas previas de flags, histórica, sustitución y conflicto 409 siguen documentadas arriba.

Regresiones tras el cambio: 60 pruebas Vitest correctas y build Vite correcto; backend con PostgreSQL 399 pruebas, 398 correctas y una omitida por requerir Linux; backend sin PostgreSQL 399 pruebas, 246 correctas y 153 omitidas por requisitos de entorno; worker 463 correctas. Las verificaciones PostgreSQL usaron exclusivamente una instancia efímera. No se modificaron contratos API ni código de backend para esta estabilización.
