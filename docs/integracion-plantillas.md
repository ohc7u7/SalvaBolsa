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

Aplicar el esquema base y la migración 001 antes de iniciar la API.
Las variables PGHOST, PGPORT, PGDATABASE, PGUSER y PGPASSFILE de entorno.ps1
configuran psycopg. El valor de referencia se almacena en pesos enteros.

## Sesión y prueba local

El adaptador de esta rama acepta tokens RS256 con sub y cid de tipo UUID,
rol COMERCIANTE y exp vigente. Configurar SALVABOLSA_JWT_PUBLIC_KEY con el
contenido PEM de la clave pública del emisor. Las claves privadas corresponden
al emisor. El equipo de autenticación debe confirmar el algoritmo de firma y los controles de sesión
antes de la integración con el login real; el contrato solo prescribe JWT y
sus claims. Para cambiar de verificador, integrar la dependencia comercio_actual.

## Pruebas de integración

Preparar una base exclusiva de pruebas con el esquema inicial y la migración 001.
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
base. La integración con el emisor real y los clientes Vue y Flutter se prueba por separado.
