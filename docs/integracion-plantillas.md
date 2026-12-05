# Integración de plantillas

El comercio crea una plantilla con POST /comercios/me/plantillas (201) y la
consulta con GET /comercios/me/plantillas/{plantillaId} (200). Ambas operaciones
requieren Authorization: Bearer y toman el comercio del claim cid firmado.
Guardar una plantilla no publica bolsas. Un UUID mal formado devuelve 400, un
recurso de otro comercio devuelve 403 y un UUID inexistente devuelve 404.

## Persistencia y publicaciones

La columna alergenos de salvabolsa.plantillas_bolsa conserva el tipo text. Su
contenido es un arreglo JSON de códigos, por ejemplo ["GLUTEN", "HUEVO"].
Los clientes envían y reciben el arreglo directamente. Al copiar datos a una
publicación, preservar la lista y su orden; no dividir el texto por comas.
SIN_ALERGENOS_DECLARADOS solo puede aparecer como único elemento.
Esta implementación espera filas en ese formato; antes de importar registros
históricos en texto libre, el equipo debe acordar su conversión.

Para levantar el backend completo, aplica el esquema base y las migraciones 001 a 003.
La [guía para Flutter web](web-local.md) muestra cómo iniciar sesión con un comercio
y consultar su catálogo en `GET /api/v1/comercios/me/plantillas`.
Las variables PGHOST, PGPORT, PGDATABASE, PGUSER y PGPASSFILE de entorno.ps1
configuran psycopg. El valor de referencia se almacena en pesos enteros.

## Sesión y prueba local

El adaptador exige tokens RS256 con sub, cid y sid de tipo UUID,
rol COMERCIANTE y exp vigente. sid identifica una sesión existente, no revocada
y vigente por inactividad; el usuario, rol y comercio deben coincidir con la base.
Cada solicitud autenticada renueva la actividad de la sesión. Configurar
SALVABOLSA_JWT_PUBLIC_KEY y SALVABOLSA_JWT_PRIVATE_KEY con el contenido PEM de
las claves pública y privada del emisor. El login real está en /api/v1/auth/login;
la renovación rota el refresh token y el cierre revoca la sesión.

## Pruebas de integración

Preparar una base exclusiva de pruebas con el esquema inicial y las migraciones 001 a 003.
Configurar el host, el puerto, el rol y el archivo de contraseñas siguiendo la
[guía de instalación](instalacion.md). Si se usa el entorno portátil, cargar
`entorno.ps1` antes de seleccionar la base de pruebas.

Desde la raíz del backend, con una base de pruebas llamada `salvabolsa_pruebas`:

    $env:PGDATABASE = 'salvabolsa_pruebas'
    psql -Atc 'SELECT current_database()'
    if ($LASTEXITCODE -ne 0) { throw 'Revisa la conexión a la base de pruebas.' }
    $env:SALVA_TEST_POSTGRES = '1'
    .\.venv\Scripts\python.exe -m pytest -q

La prueba firma credenciales temporales y ejecuta las rutas FastAPI sobre esa
base. La integración con el emisor real y el cliente Flutter se prueba por separado.
