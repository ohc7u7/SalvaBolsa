param(
    [string]$DirectorioPostgres = $env:SALVABOLSA_POSTGRES_DIR,
    [switch]$SoloConexion
)

if (-not $DirectorioPostgres) {
    $DirectorioPostgres = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'SalvaBolsa'
}
$archivoClave = Join-Path $DirectorioPostgres 'app.pgpass'
if (-not (Test-Path -LiteralPath $archivoClave -PathType Leaf)) {
    throw "No se encuentra app.pgpass en '$DirectorioPostgres'. Indica la carpeta con -DirectorioPostgres."
}
if (-not $SoloConexion) {
    $control = Join-Path $DirectorioPostgres 'postgres/package/native/bin/pg_ctl.exe'
    $datos = Join-Path $DirectorioPostgres 'data'
    if (-not (Test-Path -LiteralPath $control -PathType Leaf)) { throw "Falta pg_ctl en '$DirectorioPostgres'." }
    & $control -D $datos status | Out-Null
    if ($LASTEXITCODE -ne 0) {
        & $control -D $datos -l (Join-Path $DirectorioPostgres 'postgres.log') -w start
        if ($LASTEXITCODE -ne 0) { throw 'No se pudo iniciar PostgreSQL.' }
    }
}
$env:PGHOST = '127.0.0.1'
$env:PGPORT = '55432'
$env:PGDATABASE = 'salvabolsa'
$env:PGUSER = 'salvabolsa'
$env:PGPASSFILE = (Resolve-Path -LiteralPath $archivoClave).Path
