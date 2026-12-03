import json
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends
from psycopg.rows import dict_row

from .plantillas import PlantillaEntrada, PlantillaSalida
from .nucleo.errores import ErrorAPI
from .nucleo.sesion import comercio_actual

router = APIRouter(prefix="/comercios/me/plantillas", tags=["Bolsas"])
CATEGORIAS = {
    "LACTEOS": "Lácteos", "PANADERIA_PASTELERIA": "Panadería y pastelería",
    "ABARROTES": "Abarrotes", "FIAMBRERIA": "Fiambrería", "FRUTAS_VERDURAS": "Frutas y verduras",
}


CODIGO_POR_CATEGORIA = {nombre: codigo for codigo, nombre in CATEGORIAS.items()}

CONSULTA_PLANTILLAS = """
        SELECT p.id AS "plantillaId", p.comercio_id, p.nombre, c.nombre AS categoria,
               p.contenido_posible AS "descripcionContenido", p.alergenos,
               p.valor_referencia_clp AS "valorReferencia", p.archivada_at IS NOT NULL AS archivada,
               p.creada_at AS "creadaEn", p.actualizada_at AS "actualizadaEn"
          FROM salvabolsa.plantillas_bolsa p JOIN salvabolsa.categorias c ON c.id=p.categoria_id
"""


def leer(conn, plantilla_id, comercio):
    fila = conn.execute(CONSULTA_PLANTILLAS + " WHERE p.id=%s", (plantilla_id,)).fetchone()
    if fila is None:
        raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró la plantilla.")
    if fila["comercio_id"] != comercio:
        raise ErrorAPI(403, "RECURSO_AJENO", "La plantilla pertenece a otro comercio.")
    return convertir(fila)


def convertir(fila):
    fila["alergenos"] = json.loads(fila["alergenos"])
    fila["categoria"] = CODIGO_POR_CATEGORIA[fila["categoria"]]
    return PlantillaSalida.model_validate(fila)


@router.post("", response_model=PlantillaSalida, status_code=201, operation_id="crearPlantilla")
def crear(datos: PlantillaEntrada, comercio: UUID = Depends(comercio_actual)):
    with psycopg.connect(row_factory=dict_row) as conn:
        fila = conn.execute("""
            INSERT INTO salvabolsa.plantillas_bolsa
                (comercio_id, categoria_id, nombre, contenido_posible, alergenos, valor_referencia_clp)
            VALUES (%s, (SELECT id FROM salvabolsa.categorias WHERE nombre=%s), %s, %s, %s, %s)
            RETURNING id
        """, (comercio, CATEGORIAS[datos.categoria], datos.nombre, datos.descripcionContenido,
              json.dumps(datos.alergenos), datos.valorReferencia)).fetchone()
        return leer(conn, fila["id"], comercio)


@router.get("/{plantillaId}", response_model=PlantillaSalida, operation_id="obtenerPlantilla")
def obtener(plantillaId: UUID, comercio: UUID = Depends(comercio_actual)):
    with psycopg.connect(row_factory=dict_row) as conn:
        return leer(conn, plantillaId, comercio)


@router.get("", response_model=list[PlantillaSalida], operation_id="listarPlantillas")
def listar(incluirArchivadas: bool = False, comercio: UUID = Depends(comercio_actual)):
    with psycopg.connect(row_factory=dict_row) as conn:
        filas = conn.execute(CONSULTA_PLANTILLAS + """
            WHERE p.comercio_id=%s AND (%s OR p.archivada_at IS NULL)
            ORDER BY p.creada_at, p.id
        """, (comercio, incluirArchivadas))
        return [convertir(fila) for fila in filas]


@router.put("/{plantillaId}", response_model=PlantillaSalida, operation_id="editarPlantilla")
def editar(plantillaId: UUID, datos: PlantillaEntrada, comercio: UUID = Depends(comercio_actual)):
    with psycopg.connect(row_factory=dict_row) as conn:
        conn.execute("""
            UPDATE salvabolsa.plantillas_bolsa
               SET categoria_id=(SELECT id FROM salvabolsa.categorias WHERE nombre=%s),
                   nombre=%s, contenido_posible=%s, alergenos=%s, valor_referencia_clp=%s
             WHERE id=%s AND comercio_id=%s AND archivada_at IS NULL
        """, (CATEGORIAS[datos.categoria], datos.nombre, datos.descripcionContenido,
              json.dumps(datos.alergenos), datos.valorReferencia, plantillaId, comercio))
        plantilla = leer(conn, plantillaId, comercio)
        if plantilla.archivada:
            raise ErrorAPI(409, "TRANSICION_NO_PERMITIDA", "No es posible editar una plantilla archivada")
        return plantilla


@router.post("/{plantillaId}/archivar", response_model=PlantillaSalida, operation_id="archivarPlantilla")
def archivar(plantillaId: UUID, comercio: UUID = Depends(comercio_actual)):
    with psycopg.connect(row_factory=dict_row) as conn:
        conn.execute("""
            UPDATE salvabolsa.plantillas_bolsa SET archivada_at=statement_timestamp()
             WHERE id=%s AND comercio_id=%s AND archivada_at IS NULL
        """, (plantillaId, comercio))
        return leer(conn, plantillaId, comercio)
