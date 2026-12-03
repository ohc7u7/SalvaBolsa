$local = Join-Path $env:LOCALAPPDATA 'SalvaBolsa'
$ctl = Join-Path $local 'postgres/package/native/bin/pg_ctl.exe'
& $ctl -D "$local/data" status | Out-Null
if ($LASTEXITCODE -ne 0) {
    & $ctl -D "$local/data" -l "$local/postgres.log" -w start
    if ($LASTEXITCODE -ne 0) { throw 'No se pudo iniciar PostgreSQL' }
}
$env:PGHOST = '127.0.0.1'
$env:PGPORT = '55432'
$env:PGDATABASE = 'salvabolsa'
$env:PGUSER = 'salvabolsa'
$env:PGPASSFILE = Join-Path $local 'app.pgpass'
