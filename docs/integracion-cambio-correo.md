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

En `app/servicios/usuarios_comercios.py`, Orlando puede reemplazar el cuerpo de
`verificar_cambio_correo` (incluido su final provisional) por:

```python
from .correo_cuenta import enviar_seguro, solicitar_cambio_correo

def verificar_cambio_correo(conn, usuario, correo):
    return solicitar_cambio_correo(conn, usuario, correo)
```

En `actualizar_perfil`, inicializar `envio = None` antes del `with` y capturar
el retorno de la solicitud. Si se desea rechazar explícitamente el correo actual,
llamar también cuando coincide; el servicio devuelve 400:

```python
envio = None
with psycopg.connect(row_factory=dict_row) as conn:
    # Mantener la lectura y el bloqueo actuales de la cuenta.
    if datos.email is not None:
        envio = verificar_cambio_correo(conn, usuario, datos.email)
    # Mantener las actualizaciones actuales del perfil y sus preferencias.
    respuesta = leer_perfil(conn, usuario)
enviar_seguro(envio)
return respuesta
```

El ejemplo sustituye el `return leer_perfil(...)` dentro del `with` por una
respuesta local y envío posterior al commit. `enviar_seguro` maneja fallos del transporte
sin registrar secretos; el usuario puede reenviar si falla el envío.

Las rutas existentes de confirmar y reenviar ya llaman al servicio ampliado.
Confirmar devuelve CuentaRegistrada con el nuevo correo; conserva ACTIVA, fallos
de login y sesiones. Ante correo ocupado, incluso por carrera de unicidad, revierte
sin consumir el token. No hay rutas nuevas ni restricciones de rol adicionales
para estos enlaces públicos. El GET del perfil existente ya muestra el destino
pendiente y deja de mostrarlo al consumirse el token.

Pruebas: `.venv/Scripts/python.exe -m pytest -q tests/test_cambio_correo.py`.
Las pruebas PostgreSQL requieren `SALVA_TEST_POSTGRES=1` y una base desechable
con permiso para crear/eliminar su esquema aislado `t5_<uuid>`; lo eliminan al terminar.
