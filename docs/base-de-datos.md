# Base de datos del backend

PostgreSQL 17. Las consultas de la aplicación están en `app/repositorios/` y usan el esquema `salvabolsa`. El equipo de base de datos distribuye el esquema inicial `SalvaBolsa_PostgreSQL.sql` y su guía `Guia_y_diccionario.md` por separado. Esta tabla identifica las columnas que intervienen en las operaciones implementadas.

| Tabla | Columnas utilizadas |
| --- | --- |
| usuarios | id, nombre, email, telefono, estado |
| vecinos | id, comuna, barrio, recordatorio_id |
| opciones_recordatorio | id, minutos, activa |
| preferencias_canal | usuario_id, canal, habilitado |
| tokens_cuenta | id, usuario_id, email_destino, proposito, consumido_at, expira_at, creado_at |
| comercios | id, nombre, comuna |
| categorias | id, nombre |
| plantillas_bolsa | id, comercio_id, categoria_id, nombre, contenido_posible, alergenos, valor_referencia_clp, archivada_at, creada_at, actualizada_at |
| publicaciones | id, comercio_id, plantilla_id, categoria_id, nombre, cantidad_inicial, precio_clp, valor_minimo_clp, inicio_at, fin_at |
| pedidos | id, numero, vecino_id, comercio_id, estado, total_clp, direccion_retiro_snapshot, vence_retencion_at, inicio_retiro_at, limite_retiro_at, cierre_at, creado_at, actualizado_at |
| detalles_pedido | id, pedido_id, publicacion_id, precio_clp, valor_minimo_clp, quitado_at, agregado_at |
| reservas | id, detalle_id, bolsa_id, estado, retenida_at, vence_at, cerrada_at |
| pagos | id, pedido_id, aplicado, estado, aprobado_at, sesion_externa_id, transaccion_externa_id, creado_at |
| reembolsos | id, pago_id, liquidacion_id, motivo, estado, monto_clp, creado_at, confirmado_at |
| liquidaciones | id, comercio_clp, vecino_clp, reembolso_pct, total_clp, creada_at |
| operaciones_pasarela | id, reembolso_id |
| intentos_pasarela | operacion_id |

## Fechas y alérgenos de plantillas

Después del esquema inicial, aplicar una vez `migrations/001_fechas_plantillas.sql`. Añade las marcas de creación y actualización con zona horaria. Un disparador conserva la fecha original y actualiza la segunda al cambiar la fila. Si existen plantillas anteriores a la migración, el script se detiene para que el equipo recupere las fechas históricas.

La API recibe y devuelve `alergenos` como lista. En PostgreSQL la plantilla conserva una columna `text` con un arreglo JSON de códigos, por ejemplo `["GLUTEN","HUEVO"]`. Al copiar la plantilla a una publicación se conserva la lista y su orden.

## Transacciones

Cada servicio abre la transacción que necesita. Al editar un perfil se bloquea la cuenta para actualizarla y se mantiene un bloqueo compartido sobre el recordatorio elegido. El historial usa `REPEATABLE READ` para que el total, la página y sus bolsas, pagos y devoluciones pertenezcan a la misma lectura.
