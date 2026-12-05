from datetime import time

from app.nucleo.errores import ErrorAPI
from app.repositorios import comercios as repo, cuentas_abono as repo_cuentas, retiros_fondos
from . import auditoria, cuentas_abono, geo
from .registro_comercio import geolocalizar


ESTADO_API = {"ACTIVA": "ACTIVA", "PENDIENTE": "PENDIENTE_VERIFICACION", "BLOQUEADA": "BLOQUEADA_TEMPORAL"}


def _perfilar(conn, fila):
    cuenta = retiros_fondos.cuenta_activa(conn, fila["id"], bloquear=False)
    return dict(
        comercioId=fila["id"], rutComercial=fila["rut"], nombreComercial=fila["nombre"],
        direccion=fila["direccion"], comuna=geo.comuna_api(fila["comuna"]),
        ubicacion=dict(lat=float(fila["latitud"]), lng=float(fila["longitud"])),
        telefonoContacto=fila["telefono"], horaCierre=fila["cierre_habitual"].strftime("%H:%M"),
        horarioHabitualRetiro=dict(inicio=fila["retiro_inicio_habitual"].strftime("%H:%M"),
                                   fin=fila["retiro_fin_habitual"].strftime("%H:%M")),
        cuentaAbono=cuentas_abono.enmascarada(cuenta) if cuenta else None,
        estado=ESTADO_API[fila["estado"]],
    )


def _local(conn, comercio_id, *, bloquear=False):
    fila = repo.perfil(conn, comercio_id, bloquear=bloquear)
    if fila is None:
        raise ErrorAPI(404, "RECURSO_NO_ENCONTRADO", "No se encontró el comercio.")
    return fila


def obtener(conn, comercio_id):
    return _perfilar(conn, _local(conn, comercio_id))


def _restringir(conn, comercio_id, campos):
    if not campos:
        return
    if retiros_fondos.en_curso(conn, comercio_id):
        motivo = "Retiro de fondos EN_TRANSFERENCIA"
    elif pendientes := repo_cuentas.pedidos_pendientes(conn, comercio_id):
        motivo = f"{pendientes} pedidos confirmados pendientes de retiro"
    else:
        return
    raise ErrorAPI(409, "CAMBIO_RESTRINGIDO", "Hay operaciones pendientes que impiden estos cambios.",
                   [dict(campo=campo, motivo=motivo, valor=str(valor)) for campo, valor in campos.items()])


def actualizar(conn, comercio_id, datos):
    actual = _local(conn, comercio_id, bloquear=True)
    perfil = actual.copy()
    campos = datos.model_dump(exclude_unset=True)
    for campo, columna in (("nombreComercial", "nombre"), ("direccion", "direccion"),
                           ("telefonoContacto", "telefono")):
        if campo in campos:
            perfil[columna] = campos[campo]
    if datos.comuna is not None:
        perfil["comuna"] = geo.comuna_bd(datos.comuna)
    if datos.horaCierre is not None:
        perfil["cierre_habitual"] = time.fromisoformat(datos.horaCierre)
    if datos.horarioHabitualRetiro is not None:
        perfil["retiro_inicio_habitual"] = time.fromisoformat(datos.horarioHabitualRetiro.inicio)
        perfil["retiro_fin_habitual"] = time.fromisoformat(datos.horarioHabitualRetiro.fin)

    restringidos = {campo: campos[campo] for campo, columna in (
        ("direccion", "direccion"), ("comuna", "comuna"), ("horaCierre", "cierre_habitual"),
    ) if perfil[columna] != actual[columna]}
    _restringir(conn, comercio_id, restringidos)

    inicio, fin, cierre = (perfil[campo] for campo in (
        "retiro_inicio_habitual", "retiro_fin_habitual", "cierre_habitual"))
    if inicio >= fin:
        raise ErrorAPI(422, "VENTANA_INVALIDA", "El inicio debe ser anterior al fin.",
                       [dict(campo="horarioHabitualRetiro", motivo="Inicio igual o posterior al fin",
                             valor=f"{inicio:%H:%M}-{fin:%H:%M}")])
    if fin > cierre:
        raise ErrorAPI(422, "HORARIO_POSTERIOR_AL_CIERRE",
                       "El horario habitual debe terminar a más tardar al cierre.",
                       [dict(campo="horarioHabitualRetiro.fin", motivo="Posterior a la hora de cierre",
                             valor=f"{fin:%H:%M}")])

    if "direccion" in restringidos or "comuna" in restringidos:
        ubicacion = geolocalizar(perfil["direccion"], geo.comuna_api(perfil["comuna"]), "direccion")
        perfil.update(latitud=ubicacion.lat, longitud=ubicacion.lng)
    if perfil != actual:
        repo.actualizar(conn, comercio_id, perfil)
        auditoria.registrar(conn, actor_tipo="COMERCIO", actor_usuario_id=actual["usuario_id"],
                            accion="ACTUALIZAR_PERFIL_LOCAL", entidad="comercios", entidad_id=comercio_id,
                            despues={"campos": sorted(campos)})
        perfil = _local(conn, comercio_id)
    return _perfilar(conn, perfil)
