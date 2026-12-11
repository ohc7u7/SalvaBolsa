# Backend de SalvaBolsa

Desde la raíz del repositorio, en PowerShell, usar Python con las dependencias
fijadas en `requirements.txt`:

```powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
```

Configurar `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER` y `PGPASSWORD` en el entorno
local, sin guardar secretos en el repositorio. Se requiere PostgreSQL 14 o superior.
Sobre una base vacía, aplicar una vez y en este orden:

```powershell
psql -v ON_ERROR_STOP=1 -f db/SalvaBolsa_PostgreSQL.sql
psql -v ON_ERROR_STOP=1 -f migrations/001_fechas_plantillas.sql
psql -v ON_ERROR_STOP=1 -f migrations/002_idempotencia.sql
psql -v ON_ERROR_STOP=1 -f migrations/003_numero_pedido.sql
```

La migración 001 exige plantillas vacías. Configurar la zona del servidor/base
en `America/Santiago`; las fechas llevan zona y los importes son pesos enteros.
Los estados admitidos están en `docs/estados_bd.md`.

Generar las claves de desarrollo fuera del repositorio y cargar su contenido:

```powershell
.venv/Scripts/python.exe scripts/claves_dev.py
$clavesSalva = Join-Path $env:LOCALAPPDATA 'SalvaBolsa/claves'
$env:SALVABOLSA_JWT_PRIVATE_KEY = Get-Content (Join-Path $clavesSalva 'privada.pem') -Raw
$env:SALVABOLSA_JWT_PUBLIC_KEY = Get-Content (Join-Path $clavesSalva 'publica.pem') -Raw
$env:SALVABOLSA_QR_PRIVATE_KEY = Get-Content (Join-Path $clavesSalva 'qr_privada.pem') -Raw
$env:SALVABOLSA_QR_PUBLIC_KEY = Get-Content (Join-Path $clavesSalva 'qr_publica.pem') -Raw
$env:SALVABOLSA_CODIGO_KEY = Get-Content (Join-Path $clavesSalva 'codigo.key') -Raw
$env:SALVABOLSA_GEOCODIFICACION = 'simulador'
$env:SALVABOLSA_PASARELA = 'simulador'
```

Configurar también secretos distintos para `SALVABOLSA_PASARELA_SECRETO`
(firma HMAC de eventos) y `SALVABOLSA_SCHEDULER_KEY` (procesos internos).
Para las cuentas de abono, configurar `SALVABOLSA_CUENTA_ABONO_KEY` con una
clave independiente de 32 bytes codificada en base64url. `SALVABOLSA_CUENTA_ABONO_KID`
identifica su versión (por defecto `ca-1`; de 1 a 40 caracteres ASCII imprimibles).
Conservar la clave y su identificador para poder leer las cuentas ya registradas.
Para correo usar `SALVABOLSA_SMTP_HOST`, `SALVABOLSA_SMTP_PORT` (587 por defecto),
`SALVABOLSA_SMTP_FROM`, `SALVABOLSA_SMTP_USER` y `SALVABOLSA_SMTP_PASSWORD`;
STARTTLS está habilitado salvo `SALVABOLSA_SMTP_TLS=0`. Los enlaces de verificación
se reciben por correo. No registrar tokens, códigos ni contraseñas.
`SALVABOLSA_WEB_ORIGINS` admite orígenes CORS separados por comas.

```powershell
.venv/Scripts/python.exe -m uvicorn app.main:app --reload
# En otra terminal con el mismo entorno:
.venv/Scripts/python.exe -m app.jobs.planificador
```

API: `http://127.0.0.1:8000/api/v1`; documentación interactiva: `/docs`.

El detalle público de una bolsa (`GET /api/v1/publicaciones/{publicacionId}`)
acepta `?comuna=TEMUCO` o `?comuna=PADRE_LAS_CASAS` como origen de la distancia
aproximada. El backend da prioridad a `lat` y `lng`, luego a la comuna del
perfil de un vecino autenticado y después a `comuna`. Sin origen, el detalle
se devuelve sin `distanciaMetros`. El contrato está en [OpenAPI](docs/openapi.yaml).
Contrato versionado: `docs/openapi.yaml`; esquema publicado: `/openapi.json`.
El login es `POST /api/v1/auth/login`. El planificador procesa retenciones,
expiración de bolsas, cierre y reembolsos cada 10 segundos; un bloqueo asesor
en PostgreSQL mantiene una única instancia activa. Los endpoints de
`/api/v1/internal/procesos/` requieren `X-Scheduler-Key`.

Pruebas sin base (omiten las integraciones PostgreSQL):

```powershell
$env:SALVA_TEST_POSTGRES = '0'
$temporalSalva = Join-Path ([IO.Path]::GetTempPath()) ('salvabolsa-pytest-' + [guid]::NewGuid())
.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --basetemp $temporalSalva
```

Para integración, configurar `PG*` apuntando a una **base desechable** con el
esquema y las tres migraciones aplicados y permisos para crear/eliminar esquemas.
Establecer `SALVA_TEST_POSTGRES=1` y ejecutar el mismo comando con una carpeta
temporal nueva. Los fixtures de T18 crean y eliminan su propio esquema aislado.
No ejecutar el planificador externo contra esa base durante las pruebas.

Para ejecutar solo T18, añadir los tres archivos al comando de pytest:
`tests/test_flujo_completo.py tests/test_concurrencia.py tests/test_contrato_rutas.py`.
La prueba `test_mil_intentos[RNF20-1000-max120s]` usa 20 trabajadores y un proceso
supervisor con límite de 115 segundos; se selecciona con `-k test_mil_intentos`.
Si el supervisor termina el proceso por tiempo, descartar la base de pruebas:
la limpieza del esquema del proceso interrumpido puede no completarse.
Las diferencias de contrato se reportan como fallos, sin exclusiones automáticas;
las operaciones aún no publicadas tienen un inventario explícito en la prueba.
