import json
from datetime import datetime
from zoneinfo import ZoneInfo

from ..esquemas.categorias import CATEGORIAS, CODIGO_POR_CATEGORIA
from ..esquemas.plantillas import PlantillaSalida
from ..esquemas.publicaciones import BorradorSimilar, DatosBorrador
from ..nucleo.conexion import conexion
from ..nucleo.errores import ErrorAPI
from ..repositorios import catalogo


SANTIAGO = ZoneInfo("America/Santiago")


def convertir(fila):
    fila["alergenos"] = json.loads(fila["alergenos"])
    fila["categoria"] = CODIGO_POR_CATEGORIA[fila["categoria"]]
    return PlantillaSalida.model_validate(fila)


def leer(conn, plantilla_id, comercio):
    fila = catalogo.buscar(conn, plantilla_id)
    if fila is None:
        raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró la plantilla.")
    if fila["comercio_id"] != comercio:
        raise ErrorAPI(403, "RECURSO_AJENO", "La plantilla pertenece a otro comercio.")
    return convertir(fila)


def valores_plantilla(datos):
    return (CATEGORIAS[datos.categoria], datos.nombre, datos.descripcionContenido,
            json.dumps(datos.alergenos), datos.valorReferencia)


def crear(datos, comercio):
    with conexion() as conn:
        plantilla_id = catalogo.insertar(conn, comercio, valores_plantilla(datos))
        return leer(conn, plantilla_id, comercio)


def obtener(plantilla_id, comercio):
    with conexion() as conn:
        return leer(conn, plantilla_id, comercio)


def listar(incluir_archivadas, comercio):
    with conexion() as conn:
        return [convertir(fila) for fila in catalogo.listar(conn, comercio, incluir_archivadas)]


def editar(plantilla_id, datos, comercio):
    with conexion() as conn:
        catalogo.editar(conn, plantilla_id, comercio, valores_plantilla(datos))
        plantilla = leer(conn, plantilla_id, comercio)
        if plantilla.archivada:
            raise ErrorAPI(409, "TRANSICION_NO_PERMITIDA", "No es posible editar una plantilla archivada")
        return plantilla


def archivar(plantilla_id, comercio):
    with conexion() as conn:
        catalogo.archivar(conn, plantilla_id, comercio)
        return leer(conn, plantilla_id, comercio)


def horario_de_hoy(horario_original: datetime, ahora: datetime) -> datetime:
    hora_local = horario_original.astimezone(SANTIAGO).time()
    return datetime.combine(ahora.date(), hora_local, tzinfo=SANTIAGO)


def preparar_borrador(publicacion_id, origen, ahora):
    inicio = horario_de_hoy(origen["inicio_at"], ahora)
    fin = horario_de_hoy(origen["fin_at"], ahora)
    vigente = ahora < fin
    return BorradorSimilar(
        publicacionOrigenId=publicacion_id,
        borrador=DatosBorrador(
            plantillaId=origen["plantilla_id"], cantidad=origen["cantidad_inicial"],
            precioRemate=origen["precio_clp"], valorMinimoGarantizado=origen["valor_minimo_clp"],
            ventanaInicio=inicio, ventanaFin=fin,
        ),
        horarioValido=vigente,
        advertencias=[] if vigente else ["El horario copiado ya terminó hoy; ingresa uno nuevo."],
    )


def obtener_borrador_similar(publicacion_id, comercio):
    with conexion() as conn:
        origen = catalogo.publicacion(conn, publicacion_id)
    if origen is None:
        raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró la publicación.")
    if origen["comercio_id"] != comercio:
        raise ErrorAPI(403, "RECURSO_AJENO", "La publicación pertenece a otro comercio.")

    return preparar_borrador(publicacion_id, origen, datetime.now(SANTIAGO))
