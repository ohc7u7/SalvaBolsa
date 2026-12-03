# Fechas de plantillas

Al crear o consultar una plantilla, la API devuelve creadaEn y actualizadaEn. La migración
001_fechas_plantillas.sql añade su origen a salvabolsa.plantillas_bolsa.

| PostgreSQL | API | Comportamiento |
| --- | --- | --- |
| creada_at | creadaEn | Hora de la inserción, con zona. Se conserva en cada edición. |
| actualizada_at | actualizadaEn | Misma hora al insertar. Cambia al modificar datos o archivar. |

Aplicar una vez después del esquema base SalvaBolsa_PostgreSQL.sql y antes de
aceptar escrituras de plantillas. Con psql conectado a la base de desarrollo:

    psql -v ON_ERROR_STOP=1 -f migrations/001_fechas_plantillas.sql

La migración es transaccional. Si ya existen plantillas se detiene para que
el equipo acuerde cómo recuperar las fechas históricas. PostgreSQL gestiona las
marcas de tiempo: los clientes omiten ambas al crear y las reciben al leer.

Para verificar en el entorno local Windows, cargar entorno.ps1, establecer
SALVA_TEST_POSTGRES=1 y ejecutar python -m pytest con el entorno virtual activo.
La prueba de integración revierte los registros de prueba al finalizar.

## 002: Idempotencia

Aplicar `002_idempotencia.sql` despues de `001_fechas_plantillas.sql`.
Crea las reservas de idempotencia por usuario y operacion, con vigencia de 24 horas.

    psql -v ON_ERROR_STOP=1 -f migrations/002_idempotencia.sql

## 003: Número de pedido

Aplicar `003_numero_pedido.sql` después de 002, antes de habilitar el carrito:

    psql -v ON_ERROR_STOP=1 -f migrations/003_numero_pedido.sql

Crea `salvabolsa.pedidos_numero_seq`, iniciada después del mayor sufijo existente.
El servicio forma `P-AAAAMMDD-NNNN` con la fecha del servidor en America/Santiago
y un sufijo de al menos cuatro cifras. La secuencia no se reinicia cada día;
los rollbacks pueden dejar huecos. Aplicar una sola vez.
