# Backend local para Flutter web

Desde la raíz de la rama `develop`, instala las dependencias y prepara una base **vacía de desarrollo** con PostgreSQL 17 siguiendo la [guía de instalación](instalacion.md). Aplica `db/SalvaBolsa_PostgreSQL.sql` y las migraciones 001, 002 y 003 en ese orden. Las pruebas automáticas usan otra base.

## Iniciar la API y el planificador

En PowerShell, conserva las variables de conexión `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER` y `PGPASSFILE` de tu instalación. Comprueba el destino antes de iniciar los procesos.

```powershell
psql -X -Atc 'SELECT current_database(), current_user, inet_server_port()'
$python = (Resolve-Path .venv/Scripts/python.exe).Path
$claves = Join-Path $env:LOCALAPPDATA 'SalvaBolsa/claves-web-local'
& $python scripts/claves_dev.py --dir $claves
if ($LASTEXITCODE) { throw 'Revisa el directorio de claves.' }
$env:SALVABOLSA_JWT_PRIVATE_KEY = Get-Content "$claves/privada.pem" -Raw
$env:SALVABOLSA_JWT_PUBLIC_KEY = Get-Content "$claves/publica.pem" -Raw
$env:SALVABOLSA_QR_PRIVATE_KEY = Get-Content "$claves/qr_privada.pem" -Raw
$env:SALVABOLSA_QR_PUBLIC_KEY = Get-Content "$claves/qr_publica.pem" -Raw
$env:SALVABOLSA_CODIGO_KEY = (Get-Content "$claves/codigo.key" -Raw).Trim()
$env:SALVABOLSA_QR_KID = 'sb-qr-1'
$env:SALVABOLSA_WEB_URL = 'http://localhost:5173'
$env:SALVABOLSA_WEB_ORIGINS = 'http://localhost:5173'
$env:SALVABOLSA_CORREO_CONSOLA = '1'
Remove-Item Env:SALVABOLSA_SMTP_HOST -ErrorAction SilentlyContinue
$env:SALVABOLSA_GEOCODIFICACION = 'simulador'
$env:SALVABOLSA_PASARELA = 'simulador'
```

Las claves de sesión y QR son distintas. Reutiliza el directorio en los siguientes arranques. El correo de consola permite confirmar vecinos sin enviar mensajes externos. El simulador de geocodificación permite dar de alta locales ficticios en las comunas del piloto.

```powershell
$planificador = Start-Process -FilePath $python -ArgumentList '-m','app.jobs.planificador' -WindowStyle Hidden -PassThru
try {
    & $python -m uvicorn app.main:app --host 127.0.0.1 --port 8062
} finally {
    if (-not $planificador.HasExited) { $planificador.Kill(); $planificador.WaitForExit() }
}
```

El planificador hereda las mismas variables. Cada diez segundos revisa retenciones, bolsas, liquidaciones, reembolsos y retiros de fondos. PostgreSQL coordina la ejecución mediante un bloqueo de sesión. El planificador accede directamente a la base. `SALVABOLSA_SCHEDULER_KEY` corresponde a las llamadas manuales a las rutas internas.

Abre `http://127.0.0.1:8062/docs`. Para la web, usa el origen exacto permitido y la URL completa de la API. Desde el proyecto Flutter:

```powershell
flutter run -d edge --web-hostname=localhost --web-port=5173 --dart-define=API_URL=http://127.0.0.1:8062/api/v1
```

## Crear las cuentas de prueba

En otra terminal PowerShell, prepara las solicitudes. Usa la contraseña solo para estas cuatro cuentas ficticias. Debe tener entre 8 y 72 caracteres e incluir letras y números. Los correos y RUT del ejemplo deben estar disponibles en la base de desarrollo.

```powershell
$api = 'http://127.0.0.1:8062/api/v1'
$segura = Read-Host 'Contraseña local de prueba' -AsSecureString
$clave = [System.Net.NetworkCredential]::new('', $segura).Password
function Enviar($ruta, $datos) {
    $json = $datos | ConvertTo-Json -Depth 5
    Invoke-RestMethod -Method Post -Uri "$api/$ruta" -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($json))
}
```

Registra y confirma cada vecino. La consola de la API imprime un enlace dirigido al correo correspondiente. Copia el valor de `token` del enlace cuando lo pida la terminal.

```powershell
foreach ($i in 1,2) {
    $correo = "vecino$i@example.com"
    $cuenta = Enviar 'auth/registro/vecino' @{
        nombre = "Vecino de prueba $i"; email = $correo; telefono = '+56912345678'
        password = $clave; comuna = 'TEMUCO'; barrio = 'Centro'; aceptaTerminos = $true
    }
    $token = Read-Host "Token enviado a $correo"
    $confirmada = Enviar 'auth/verificacion-email/confirmar' @{ token = $token }
    $confirmada | Select-Object email, rol, estado
}
```

Cada comercio se registra con su responsable, patente y horario. La API lo crea **activo** y envía un mensaje de bienvenida. La confirmación por token corresponde al vecino.

```powershell
$ruts = '10000013-K','10000004-0'
foreach ($i in 1,2) {
    $comercio = Enviar 'auth/registro/comercio' @{
        responsable = @{ nombre = "Responsable $i"; email = "comercio$i@example.com"; telefono = '+56912345678'; password = $clave }
        rutComercial = $ruts[$i - 1]
        credencialHabilitante = @{ tipo = 'PATENTE_COMERCIAL'; numero = "12345$i" }
        local = @{
            nombreComercial = "Local de prueba $i"; direccion = "Alemania 12$i"; comuna = 'TEMUCO'
            telefonoContacto = '+56912345678'; horaCierre = '21:00'
            horarioHabitualRetiro = @{ inicio = '19:00'; fin = '20:00' }
        }
        aceptaTerminos = $true
    }
    $comercio | Select-Object nombreComercial, rol, estado
}
```

Comprueba las cuatro sesiones con una lectura autenticada por cuenta. Los vecinos deben recibir su propio perfil y los comercios su catálogo, incluso si está vacío.

```powershell
foreach ($tipo in 'vecino','comercio') {
    foreach ($i in 1,2) {
        $correo = "$tipo$i@example.com"
        $sesion = Enviar 'auth/login' @{ email = $correo; password = $clave }
        $ruta = if ($tipo -eq 'vecino') { 'vecinos/me' } else { 'comercios/me/plantillas' }
        $respuesta = Invoke-WebRequest -UseBasicParsing -Uri "$api/$ruta" -Headers @{ Authorization = "Bearer $($sesion.accessToken)" }
        [pscustomobject]@{ Correo = $correo; Rol = $sesion.rol; HTTP = $respuesta.StatusCode }
    }
}
Remove-Variable clave, segura, token, sesion, respuesta
```

Un comercio recién registrado debe obtener HTTP 200 al consultar sus plantillas, aunque todavía no haya creado ninguna. Para crear la primera desde Flutter, consulta la [integración de plantillas](integracion-plantillas.md).

Detén la API con **Ctrl+C** en la primera terminal para cerrar también el planificador.
