# Stage 2b: migración de componentes

`20261215_create_training_plan_components.sql` se aplica después de las migraciones de actividades, vínculos Stage 2a y contextos Stage 2a.1. Es transaccional y repetible sobre los datos admitidos. Crea un componente por sesión histórica, conserva las posiciones de los vínculos y asigna cada vínculo al componente de su propia sesión y propietario. No modifica resultados, revisiones ni auditoría anterior y conserva `completed_activity_id`. Si un vínculo histórico no tiene deporte equivalente o es una actividad multisport nativa, aborta toda la transacción para su revisión; no decide una sustitución por el usuario.

La comparación de deportes reproduce las categorías normalizadas de `garmin_sync.sync.sport`; las variantes reconocidas de carrera, ciclismo, natación, fuerza y multisport se agrupan antes de comparar. Los demás valores se comparan sin espacios exteriores ni distinción de mayúsculas. Las reglas SQL y de ingestión deberán mantenerse alineadas.

## Transición y reversión

La migración impone `component_id NOT NULL`. El backend Stage 2a anterior no puede escribir vínculos tras aplicarla y no crea componentes para sesiones nuevas. La transición prevista requiere detener API, worker y cualquier otro escritor de planes; hacer copia de seguridad consistente; aplicar la migración en una transacción; arrancar únicamente el código Stage 2b compatible; y comprobar lectura, creación de sesión y vinculación antes de reabrir las escrituras. Este documento no autoriza ejecutar esa operación.

Desactivar el flag de Stage 2b no revierte el esquema ni hace compatible el código anterior. Si fuera necesario volver al código anterior, hay que detener los escritores y restaurar conjuntamente una copia consistente de la base y del código anterior, teniendo en cuenta que eso pierde las escrituras realizadas después de la copia. Una reversión que conserve datos nuevos requiere una migración inversa específicamente diseñada y validada; no existe todavía.
