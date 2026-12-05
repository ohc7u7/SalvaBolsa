# Instalar el backend

## Requisitos

Git, Python 3.12, uv y un servidor PostgreSQL 17 con las herramientas `psql` y `createdb`. Los ejemplos usan PowerShell. Ejecutar desde la raíz del repositorio.

```powershell
git clone https://github.com/ohc7u7/SalvaBolsa.git
cd SalvaBolsa
git switch develop
uv venv --python 3.12 .venv
uv pip install --python .venv/Scripts/python.exe -r requirements.txt
```

Para revisar una rama de trabajo, seleccionar esa rama antes de instalar.

## Preparar una base vacía

El administrador crea una base vacía y asigna como propietario el rol de desarrollo. Configurar la conexión para esa base. El archivo de contraseñas de libpq se guarda fuera del repositorio.

```powershell
$env:PGHOST = '127.0.0.1'
$env:PGPORT = '5432'
$env:PGUSER = Read-Host 'Rol propietario'
$env:PGDATABASE = Read-Host 'Nombre de la base vacía'
$env:PGPASSFILE = Read-Host 'Ruta del archivo de contraseñas PostgreSQL'
psql -X -Atc 'SELECT current_database(), current_user'
```

Desde la raíz del repositorio, aplicar el esquema inicial y luego las migraciones en orden. Cada archivo se aplica una vez a esa base.

```powershell
foreach ($archivo in @(
    'db/SalvaBolsa_PostgreSQL.sql'
    'migrations/001_fechas_plantillas.sql'
    'migrations/002_idempotencia.sql'
    'migrations/003_numero_pedido.sql'
)) {
    psql -X -v ON_ERROR_STOP=1 -f $archivo
    if ($LASTEXITCODE -ne 0) { throw "Falló $archivo" }
}
```

Si se restaura una copia, comprobar qué migraciones contiene antes de aplicar las pendientes. [Detalle de las migraciones](../migrations/README.md).

En Windows, si el equipo ya dispone del entorno portátil con `app.pgpass`, se puede cargar con `. .\entorno.ps1 -DirectorioPostgres $carpeta`. El script usa el puerto 55432 y la base y rol `salvabolsa`. Acepta `SALVABOLSA_POSTGRES_DIR` para elegir la carpeta por defecto y `-SoloConexion` cuando el servidor ya está levantado.

## Iniciar la API

La API firma los tokens RS256 con `SALVABOLSA_JWT_PRIVATE_KEY` y verifica su firma con `SALVABOLSA_JWT_PUBLIC_KEY`. Ambas variables contienen el PEM completo. Para preparar las claves de desarrollo, desde la raíz del repositorio:

```powershell
.\.venv\Scripts\python.exe scripts/claves_dev.py
```

Ejecutar en la terminal que iniciará la API las asignaciones PowerShell que imprime el script. También prepara un par EC para las credenciales QR, su identificador y una clave para cifrar el código de retiro. Por defecto guarda los archivos en `%LOCALAPPDATA%\SalvaBolsa\claves`. Para otra carpeta, usar `--dir` con una ruta externa al repositorio. En los siguientes arranques, cargar las mismas claves con las asignaciones anteriores. El script protege las claves existentes frente a sobrescrituras.

### Correo y enlaces de verificación

| Variable | Uso |
| --- | --- |
| `SALVABOLSA_WEB_URL` | URL base de la web para los enlaces. Por defecto, `http://localhost:5173`. |
| `SALVABOLSA_SMTP_HOST` | Servidor SMTP para enviar los mensajes. |
| `SALVABOLSA_SMTP_PORT` | Puerto SMTP. Por defecto, `587`. |
| `SALVABOLSA_SMTP_TLS` | STARTTLS está activo por defecto. El valor `0` lo desactiva. |
| `SALVABOLSA_SMTP_USER` y `SALVABOLSA_SMTP_PASSWORD` | Credenciales para servidores que requieren autenticación. |
| `SALVABOLSA_SMTP_FROM` | Dirección del remitente. Si se omite, se usa `SALVABOLSA_SMTP_USER`. |
| `SALVABOLSA_CORREO_CONSOLA` | Con valor `1` y sin host SMTP, muestra el mensaje y su enlace en la consola local. |

Para probar el registro en desarrollo con correo de consola:

```powershell
$env:SALVABOLSA_WEB_URL = 'http://localhost:5173'
$env:SALVABOLSA_CORREO_CONSOLA = '1'
```

### Arranque

Para la web, `SALVABOLSA_WEB_ORIGINS` admite orígenes separados por comas. Los valores de desarrollo predeterminados son `http://localhost:5173` y `http://127.0.0.1:5173`.

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Abrir `http://127.0.0.1:8000/docs`. Para un móvil físico en la red de desarrollo, iniciar con `--host 0.0.0.0` y usar la IP del PC desde el cliente.

La [guía para Flutter web](web-local.md) incluye el planificador, la configuración local y el alta de cuentas de prueba.

## Pruebas

El contrato versionado está en `docs/openapi.yaml`. Para ejecutar también las verificaciones de la exportación anterior, solicitar la exportación privada de OpenAPI y colocarla en `contracts/salvabolsa.openapi.json`. Sin ese archivo pytest omite las pruebas que lo consultan.

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Para integración, crear una base **exclusiva de pruebas**, por ejemplo `salvabolsa_pruebas`, con el mismo propietario. Establecer `PGDATABASE` con ese nombre y aplicar allí el esquema inicial y las migraciones 001 a 003 con el bloque anterior. Comprobar que el archivo de contraseñas permite el acceso a esa base.

```powershell
$env:PGDATABASE = 'salvabolsa_pruebas'
psql -Atc 'SELECT current_database()'
$env:SALVA_TEST_POSTGRES = '1'
.\.venv\Scripts\python.exe -m pytest -q
```

Las pruebas HTTP crean sus propios vecinos, comercios y pedidos. La clave pública del emisor real y las cuentas de desarrollo del equipo son independientes de estas pruebas.
