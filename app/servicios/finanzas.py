from datetime import datetime, time, timedelta

from app.nucleo.errores import ErrorAPI
from app.repositorios import finanzas as repo, retiros_fondos as repo_retiros
from . import cuentas_abono, movimientos, publicaciones, reloj, retiros_fondos


def medianoche(fecha):
    return datetime.combine(fecha, time.min, tzinfo=reloj.SANTIAGO)


def fin_exclusivo(fecha, dias=1):
    try:
        return medianoche(fecha + timedelta(days=dias))
    except OverflowError:
        raise ErrorAPI(422, "VENTANA_INVALIDA", "La fecha está fuera del rango admitido.") from None


def resumen_semanal(conn, comercio_id, fecha):
    retiros_fondos.comercio_existente(conn, comercio_id)
    hoy = reloj.ahora(conn).date()
    dia = fecha or hoy
    lunes = dia - timedelta(days=dia.weekday())
    inicio, fin = medianoche(lunes), fin_exclusivo(lunes, 7)
    ventas = repo.bolsas_vendidas(conn, comercio_id, inicio, fin)
    liquidaciones = {fila["tipo"]: fila for fila in repo.liquidaciones(conn, comercio_id, inicio, fin)}
    vacio = {"cantidad": 0, "liberado": 0, "total": 0, "bolsas": 0}
    retiro = liquidaciones.get("RETIRO", vacio)
    no_retiro = liquidaciones.get("NO_RETIRO", vacio)
    pendientes = repo.pendientes(conn, comercio_id, medianoche(hoy), fin_exclusivo(hoy))
    return dict(
        semanaInicio=inicio, semanaFin=fin - timedelta(seconds=1),
        ingresosBrutosLiberados=int(retiro["liberado"] + no_retiro["liberado"]),
        retirosValidados=dict(cantidad=retiro["cantidad"], montoLiberado=int(retiro["liberado"])),
        compensacionesNoRetiro=dict(cantidad=no_retiro["cantidad"], montoPedidos=int(no_retiro["total"]),
                                    montoLiberado=int(no_retiro["liberado"])),
        bolsasVendidas=ventas, bolsasRetiradas=int(retiro["bolsas"]), bolsasNoRetiradas=int(no_retiro["bolsas"]),
        retirosPendientesHoy=[
            dict(pedidoId=fila["id"], numeroPedido=fila["numero"],
                 vecinoNombre=publicaciones.nombre_abreviado(fila["nombre"]),
                 cantidadBolsas=fila["cantidad"], total=fila["total_clp"],
                 ventana=publicaciones.ventana_publicacion(fila))
            for fila in pendientes
        ],
    )


def saldo(conn, comercio_id):
    retiros_fondos.comercio_existente(conn, comercio_id)
    saldos = repo.saldo(conn, comercio_id)
    disponible = movimientos.saldo_disponible(conn, comercio_id)
    umbral = retiros_fondos.umbral_retiro(conn, reloj.ahora(conn))
    cuenta = repo_retiros.cuenta_activa(conn, comercio_id, bloquear=False)
    return dict(
        enCustodia=int(saldos["custodia"]), disponible=disponible,
        enTransferencia=int(saldos["en_transferencia"]), totalTransferido=int(saldos["transferido"]),
        umbralRetiro=umbral,
        retiroHabilitado=disponible >= umbral and cuenta is not None and saldos["en_transferencia"] == 0,
        cuentaAbono=cuentas_abono.enmascarada(cuenta) if cuenta else None,
    )


def listar_movimientos(conn, comercio_id, desde, hasta, tipo, page, size):
    if desde is not None and hasta is not None and desde > hasta:
        raise ErrorAPI(422, "VENTANA_INVALIDA", "La fecha inicial debe ser anterior o igual a la final.",
                       [dict(campo="hasta", motivo="Anterior a la fecha inicial", valor=hasta.isoformat())])
    retiros_fondos.comercio_existente(conn, comercio_id)
    inicio = medianoche(desde) if desde else None
    fin = fin_exclusivo(hasta) if hasta else None
    filas, total = repo.movimientos(conn, comercio_id, inicio, fin, tipo, page, size)
    for fila in filas:
        fila["fecha"] = fila["fecha"].astimezone(reloj.SANTIAGO)
    return dict(items=filas, meta=dict(page=page, size=size, totalItems=total, totalPages=(total + size - 1) // size))
