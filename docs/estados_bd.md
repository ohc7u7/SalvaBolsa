# Estados y restricciones de PostgreSQL

## Aplicación

En PostgreSQL 14 o superior, sobre una base vacía y con las variables de conexión
`PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER` y `PGPASSWORD` configuradas:

```sh
psql -v ON_ERROR_STOP=1 -f db/SalvaBolsa_PostgreSQL.sql
psql -v ON_ERROR_STOP=1 -f migrations/001_fechas_plantillas.sql
```

El SQL base se aplica en una transacción y falla si ya existe `salvabolsa`.
No inserta plantillas ni crea sus columnas `creada_at` y `actualizada_at`: las agrega
la migración 001, que exige que la tabla esté vacía.
Los importes son pesos enteros `bigint`; las fechas con hora usan `timestamptz`.
El script fija `America/Santiago` para su sesión. Configurar también esa zona en
el servicio alojado o en cada conexión de la aplicación: `SET TIME ZONE` no cambia
la configuración permanente del servidor ni la de futuras conexiones.

Para las pruebas de integración, aplicar ambos archivos en una base desechable,
configurar las variables `PG*` y ejecutar `.venv/Scripts/python.exe -m pytest -q`
con `SALVA_TEST_POSTGRES=1`. Sin ese valor, las pruebas nuevas se omiten y no conectan.
Cada prueba revierte sus datos; los errores esperados se aíslan con transacciones anidadas.

## Valores y equivalencias

En la columna API, «iguales» significa que el contrato usa los mismos valores;
«sin equivalente» indica que no se define una representación pública.
Las equivalencias se apoyan en `docs/openapi.yaml`, `app/repositorios/pedidos.py` y los
adaptadores actuales. Una equivalencia del contrato no implica que la ruta esté implementada.

| Tabla / campo | Valores BD | Equivalente API |
| --- | --- | --- |
| usuarios.rol | VECINO, COMERCIO | VECINO, COMERCIANTE |
| usuarios.estado | PENDIENTE, ACTIVA, BLOQUEADA, ELIMINADA | PENDIENTE_VERIFICACION, ACTIVA, BLOQUEADA_TEMPORAL; ELIMINADA sin representación en el perfil actual |
| tokens_cuenta.proposito | VERIFICAR_EMAIL, CAMBIAR_EMAIL, RESTABLECER_PASSWORD | Sin equivalente enumerado |
| consentimientos.tipo | TERMINOS, PRIVACIDAD, UBICACION | Sin equivalente enumerado |
| solicitudes_privacidad.tipo | ACCESO, RECTIFICACION, SUPRESION, OPOSICION, PORTABILIDAD, BLOQUEO | Sin equivalente enumerado |
| solicitudes_privacidad.estado | PENDIENTE, RESUELTA, RECHAZADA | Sin equivalente |
| auditoria.actor_tipo | VECINO, COMERCIO, SISTEMA, PASARELA | COMERCIO corresponde al rol COMERCIANTE; resto sin enumeración pública de actores |
| preferencias_canal.canal | PUSH, EMAIL, SMS | Iguales |
| dispositivos_push.plataforma | ANDROID, IOS, WEB | Sin equivalente enumerado |
| notificaciones.estado | PENDIENTE, ENVIADA, FALLIDA, CANCELADA | Sin equivalente |
| envios_notificacion.canal | PUSH, EMAIL, SMS | Iguales |
| envios_notificacion.estado | PENDIENTE, ENVIADO, FALLIDO | Sin equivalente |
| bolsas.estado | DISPONIBLE, RESERVADA, RETIRADA, EXPIRADA, DESPUBLICADA | Iguales |
| pedidos.estado | EN_CARRITO, CONFIRMADO, RETIRADO, NO_RETIRADO, ANULADO, CANCELADO_REEMBOLSO | RESERVADA, CONFIRMADA, RETIRADA, EXPIRADA_NO_SHOW, ANULADA, CANCELADA_REEMBOLSADA, respectivamente |
| reservas.estado | RETENIDA, ADJUDICADA, RETIRADA, NO_RETIRADA, LIBERADA, VENCIDA | En items del historial: RETENIDA/ADJUDICADA → RESERVADA; RETIRADA → RETIRADA; NO_RETIRADA → EXPIRADA; en pedidos anulados o cancelados con reembolso, LIBERADA/VENCIDA → DISPONIBLE si se liberó antes del fin de la ventana, EXPIRADA desde ese instante |
| pagos.estado | CREADO, PENDIENTE, APROBADO, RECHAZADO, VENCIDO | CREADO → PENDIENTE; restantes iguales |
| validaciones_retiro.metodo | QR, CODIGO_RESPALDO | Iguales |
| validaciones_retiro.resultado | VALIDA, RECHAZADA, CONFIRMADA | Sin equivalente enumerado |
| liquidaciones.tipo | RETIRO, NO_RETIRO | Sin equivalente directo |
| reembolsos.motivo | PAGO_TARDIO, NO_RETIRO, COBRO_DUPLICADO | PAGO_TARDIO_100, NO_RETIRO_30, COBRO_DUPLICADO_100; el adaptador actual del historial solo traduce los dos primeros |
| reembolsos.estado | PENDIENTE, ENVIADO, REINTENTANDO, CONFIRMADO, FALLIDO | PENDIENTE/ENVIADO → SOLICITADO; CONFIRMADO → COMPLETADO; restantes iguales |
| transferencias.estado | EN_TRANSFERENCIA, TRANSFERIDO, FALLIDO_REVERTIDO | Iguales |
| movimientos_financieros.origen / destino | EXTERNO, EN_CUSTODIA, DISPONIBLE, EN_TRANSFERENCIA, TRANSFERIDO, REEMBOLSADO | EXTERNO sin equivalente; restantes iguales a los estados de fondos |
| operaciones_pasarela.tipo | PAGO, REEMBOLSO, TRANSFERENCIA | Sin equivalente directo |
| operaciones_pasarela.estado | PENDIENTE, ENVIADA, REINTENTANDO, CONFIRMADA, FALLIDA | Sin equivalente |
| intentos_pasarela.resultado | EN_CURSO, ACEPTADA, RECHAZADA, SIN_RESPUESTA | Sin equivalente directo |
| eventos_pasarela.estado | RECIBIDO, PROCESADO, IGNORADO, FALLIDO | Sin equivalente |

`notificaciones.tipo`, `eventos_pasarela.tipo`, `validaciones_retiro.motivo` y
`auditoria.accion/entidad` son texto sin catálogo CHECK. Las demás tablas no
tienen estados, motivos, tipos, orígenes ni destinos enumerados.

## Unicidad parcial e inmutabilidad

| Índice único parcial | Condición y motivo |
| --- | --- |
| ux_pedidos_carrito | `(vecino_id, comercio_id)` con EN_CARRITO: un carrito por pareja. |
| ux_reservas_bolsa_activa | `(bolsa_id)` con RETENIDA/ADJUDICADA: impide adjudicar la misma bolsa dos veces. |
| ux_reservas_detalle_activa | `(detalle_id)` con RETENIDA/ADJUDICADA: un detalle tiene una sola reserva activa. |
| ux_pagos_pedido_aplicado | `(pedido_id)` cuando aplicado: un solo cobro aplicado por pedido, sin limitar sesiones pendientes. |
| ux_pagos_sesion_externa | `(proveedor, sesion_externa_id)` no NULL: evita repetir una sesión externa conocida. |
| ux_pagos_transaccion_externa | `(proveedor, transaccion_externa_id)` no NULL: evita repetir una transacción externa conocida. |
| ux_credenciales_retiro_pedido_activa | `(pedido_id)` sin invalidada_at: una credencial activa por pedido. |
| ux_credenciales_retiro_codigo_activo | `(comercio_id, codigo_hmac)` sin invalidada_at: evita códigos activos ambiguos en un comercio. |
| ux_validaciones_retiro_confirmada | `(pedido_id)` con CONFIRMADA: un pedido se confirma una sola vez. |
| ux_cuentas_abono_activa | `(comercio_id)` sin desactivada_at: una cuenta de abono activa por comercio. |
| ux_transferencias_en_curso | `(comercio_id)` con EN_TRANSFERENCIA: una transferencia en curso por comercio. |

Las tres tablas usan la misma función `salvabolsa.rechazar_cambio()` y triggers
por fila que rechazan UPDATE y DELETE (SQLSTATE `55000`):

- `auditoria`: conserva la evidencia original de cada acción.
- `politicas_negocio`: conserva las reglas históricas; los cambios requieren otra fila con otra fecha de vigencia.
- `movimientos_financieros`: conserva el libro de movimientos; las correcciones se registran como nuevos movimientos.

Los servicios deben escribir cada cambio de estado y su auditoría en la misma
transacción, bloqueando primero vecino, después pedido y después bolsas por id
(`FOR UPDATE SKIP LOCKED` donde corresponda). El esquema base no implementa esos servicios.

## Valores definidos en este esquema

- Reservas: `LIBERADA` y `VENCIDA` cierran la reserva y quedan fuera de la unicidad activa.
- Reembolsos: motivo `COBRO_DUPLICADO`, equivalente contractual `COBRO_DUPLICADO_100`.
- Operaciones: `PENDIENTE`, `ENVIADA`, `REINTENTANDO`, `CONFIRMADA`, `FALLIDA`.
- Eventos: `RECIBIDO`, `PROCESADO`, `IGNORADO`, `FALLIDO`.
- Notificaciones: `PENDIENTE`, `ENVIADA`, `FALLIDA`, `CANCELADA`.
- Envíos: `PENDIENTE`, `ENVIADO`, `FALLIDO`.
- Privacidad: `PENDIENTE`, `RESUELTA`, `RECHAZADA`.
- Fondos: `EXTERNO` identifica el origen o destino externo al circuito de fondos.
- Recordatorios iniciales: 15 y 60 minutos, además de 30; todos activos.
- Regla de patente o credencial comercial inicial: `^[0-9]{4,10}$`, almacenada en la política para validación de aplicación; no es un CHECK de RUT.
- Validaciones de retiro: `VALIDA`, `RECHAZADA`, `CONFIRMADA`; solo CONFIRMADA lleva confirmada_at, y toda validación no rechazada exige pedido_id.
