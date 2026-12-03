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

Solicitar al equipo `SalvaBolsa_PostgreSQL.sql`. El repositorio incluye la migración 001, que presupone el esquema inicial. También se necesita una cuenta PostgreSQL con acceso a la base. Configurar el host, puerto y rol según la instalación. Para autenticarse, usar un archivo de contraseñas de libpq fuera del repositorio, con una entrada para cada base autorizada.

```powershell
$env:PGHOST = '127.0.0.1'
$env:PGPORT = '5432'
$env:PGUSER = 'salvabolsa'
$env:PGPASSFILE = Read-Host 'Ruta del archivo de contraseñas PostgreSQL'
$env:PGDATABASE = 'salvabolsa'
$sqlBase = Read-Host 'Ruta del esquema SalvaBolsa_PostgreSQL.sql'
psql -v ON_ERROR_STOP=1 -f $sqlBase
psql -v ON_ERROR_STOP=1 -f migrations/001_fechas_plantillas.sql
```

El administrador debe crear primero la base vacía con el rol de desarrollo como propietario. Aplicar cada script una sola vez y comprobar su salida antes de continuar. Una copia restaurada que incluya la migración ya tiene ambas columnas de fecha. [Tablas y migración](base-de-datos.md).

En Windows, si el equipo ya dispone del entorno portátil con `app.pgpass`, se puede cargar con `. .\entorno.ps1 -DirectorioPostgres $carpeta`. El script usa el puerto 55432 y la base y rol `salvabolsa`. Acepta `SALVABOLSA_POSTGRES_DIR` para elegir la carpeta por defecto y `-SoloConexion` cuando el servidor ya está levantado.

## Iniciar la API

Para atender solicitudes autenticadas, configurar `SALVABOLSA_JWT_PUBLIC_KEY` con el contenido PEM de la clave pública del emisor RS256. Las pruebas generan su propia clave. Para Vue, `SALVABOLSA_WEB_ORIGINS` admite orígenes separados por comas. Los valores de desarrollo predeterminados son `http://localhost:5173` y `http://127.0.0.1:5173`.

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Abrir `http://127.0.0.1:8000/docs`. Para un móvil físico en la red de desarrollo, iniciar con `--host 0.0.0.0` y usar la IP del PC desde el cliente.

## Pruebas

Para ejecutar también las verificaciones del contrato, solicitar la exportación privada de OpenAPI y colocarla en `contracts/salvabolsa.openapi.json`. Sin ese archivo pytest omite las pruebas que lo consultan.

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Para integración, crear una base **exclusiva de pruebas**, por ejemplo `salvabolsa_pruebas`, con el mismo propietario. Establecer `PGDATABASE` con ese nombre y aplicar allí el esquema inicial y la migración como se indicó arriba. Comprobar que el archivo de contraseñas permite el acceso a esa base.

```powershell
$env:PGDATABASE = 'salvabolsa_pruebas'
psql -Atc 'SELECT current_database()'
$env:SALVA_TEST_POSTGRES = '1'
.\.venv\Scripts\python.exe -m pytest -q
```

Las pruebas HTTP crean sus propios vecinos, comercios y pedidos. La clave pública del emisor real y las cuentas de desarrollo del equipo son independientes de estas pruebas.
