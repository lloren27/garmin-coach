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
