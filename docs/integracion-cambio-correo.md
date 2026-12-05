# Integración del cambio de correo

`solicitar_cambio_correo(conn, usuario_id: UUID, correo_nuevo: str) -> EnvioPendiente`
vive en `app.servicios.correo_cuenta`. Normaliza a minúsculas, exige cuenta ACTIVA,
rechaza el correo actual (400) y el ocupado (409), anula enlaces anteriores y crea
un CAMBIAR_EMAIL de 24 horas con auditoría sin correo ni token.

Usa la transacción del llamador: no hace commit ni envía. Bloquea usuario antes
de tokens; conservar ese orden en el llamador. No intervienen pedidos ni bolsas.
Un rollback revierte solicitud y auditoría. Enviar únicamente al salir con éxito
del contexto de conexión. No se requiere una clave de idempotencia: cada solicitud
invalida el enlace anterior, según el contrato.

El PATCH de `/api/v1/vecinos/me` solicita el cambio si el nuevo correo difiere del actual.
En `app/servicios/usuarios_comercios.py`, el servicio de perfil actualiza el resto de los campos en la misma transacción y devuelve
el correo vigente y el pendiente. Una vez confirmado el commit, entrega el enlace a
`enviar_seguro`. Si falla el transporte, la cuenta puede solicitar el reenvío.

Las rutas existentes de confirmar y reenviar ya llaman al servicio ampliado.
Confirmar devuelve CuentaRegistrada con el nuevo correo; conserva ACTIVA, fallos
de login y sesiones. Ante correo ocupado, incluso por carrera de unicidad, revierte
sin consumir el token. No hay rutas nuevas ni restricciones de rol adicionales
para estos enlaces públicos. El GET del perfil existente ya muestra el destino
pendiente y deja de mostrarlo al consumirse el token.

Pruebas: `.venv/Scripts/python.exe -m pytest -q tests/test_cambio_correo.py`.
Las pruebas PostgreSQL requieren `SALVA_TEST_POSTGRES=1` y una base desechable
con permiso para crear/eliminar su esquema aislado `t5_<uuid>`; lo eliminan al terminar.
