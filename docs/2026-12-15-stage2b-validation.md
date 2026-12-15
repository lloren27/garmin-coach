# Stage 2b: validación local

Base `b8ac79f`; rama `integration/stage2b`. Las pruebas PostgreSQL usaron exclusivamente un servidor temporal en loopback, con datos sintéticos, detenido y eliminado al terminar. No se conectó Railway ni se aplicaron migraciones a una base operativa.

- Migración: seis pruebas enfocadas correctas de backfill, equivalencia de deportes, repetición, aislamiento, rollback, compatibilidad Stage 2a.1 y rechazo de multisport nativo.
- Backend: suite completa con PostgreSQL 395 pruebas, 394 correctas y una omitida por requerir Linux; sin PostgreSQL, 395 pruebas, 246 correctas y 149 omitidas por requisitos de entorno. Estas cifras corresponden a la ejecución amplia; después se añadieron escenarios funcionales y se ejecutaron con la suite enfocada (24 correctas).
- Worker: 463 pruebas correctas. Capturas semanales: prueba sintética específica de contextos antiguos y nuevos, con cambios de componentes y vínculos posteriores, y suite de concurrencia de capturas correctas.
- Web: 55 pruebas Vitest correctas y build Vite correcto con Node 23.
- Escenarios sintéticos: running y ciclismo sencillos, sesión partida, brick completo y parcial, sustitución rechazada y confirmada, desvinculación, planes históricos, flag apagado y dos clientes HTTP concurrentes con resultados 200 y 409.

La primera ejecución amplia coincidió con el build aún no generado y detectó una incompatibilidad del contrato de capacidades desactivadas; ambos problemas se corrigieron y las suites amplias anteriores son las repeticiones satisfactorias. La primera ejecución de Vitest con Node 14 falló por incompatibilidad de la versión de Node; la repetición con Node 23 fue correcta.

La validación se ha realizado con pruebas automatizadas de servicio, HTTP con TestClient y componentes Vue; no se ha hecho una sesión manual de navegador integrada. Las actividades multisport nativas siguen fuera de alcance. Las sesiones con varios componentes se muestran como evidencia insuficiente en la valoración automática; no se comparan duraciones del conjunto contra un único tramo. La reversión y el despliegue coordinado están descritos en `2026-12-15-stage2b-migration.md` y requieren aprobación posterior.
