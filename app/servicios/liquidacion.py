"""Cierre por pedido, con reparto histórico y efectos atómicos."""
import logging
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP, localcontext
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from app.nucleo.errores import ErrorAPI
from . import auditoria, credenciales, estados, movimientos, reembolsos, reloj

logger = logging.getLogger(__name__)


def repartir(total, porcentaje):
    if type(total) is not int or total <= 0 or type(porcentaje) not in (int, Decimal):
        raise ValueError('Importe o porcentaje inválido.')
    pct = Decimal(porcentaje)
    if not pct.is_finite() or not 0 <= pct <= 100:
        raise ValueError('Porcentaje inválido.')
    with localcontext() as contexto:
        contexto.prec = max(40, len(str(total)) + 10)
        vecino = ((total * int(pct) + 50) // 100 if pct == pct.to_integral_value()
                  else int((Decimal(total) * pct / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)))
    return total - vecino, vecino


def comprobar_cierre(conn, comercio_id, instante):
    comercio = conn.execute('SELECT cierre_habitual FROM salvabolsa.comercios WHERE id=%s',
                             (comercio_id,)).fetchone()
    if comercio is None:
        raise ErrorAPI(404, 'RECURSO_NO_ENCONTRADO', 'No se encontró el comercio.')
    # Los pedidos conservan su corte, aunque el comercio cambie su horario.
    pendiente = conn.execute("""SELECT coalesce(
        min(cierre_at) FILTER (WHERE estado='CONFIRMADO'),
        max(cierre_at) FILTER (WHERE estado IN ('NO_RETIRADO','RETIRADO'))) AS cierre
        FROM salvabolsa.pedidos WHERE comercio_id=%s""", (comercio_id,)).fetchone()['cierre']
    corte = pendiente or datetime.combine(instante.astimezone(reloj.SANTIAGO).date(),
                                          comercio['cierre_habitual'], reloj.SANTIAGO)
    if instante < corte:
        raise ErrorAPI(409, 'TRANSICION_NO_PERMITIDA', 'El corte de cierre del local aún no ocurre',
            [dict(campo='horaCierre', motivo='Hora del servidor anterior al cierre',
                  valor=corte.astimezone(reloj.SANTIAGO).strftime('%H:%M'))])


def liquidar_pedido(conn, candidato):
    vecino = conn.execute('SELECT id FROM salvabolsa.vecinos WHERE id=%s FOR UPDATE SKIP LOCKED',
                           (candidato['vecino_id'],)).fetchone()
    if vecino is None:
        return None
    pedido = conn.execute('SELECT * FROM salvabolsa.pedidos WHERE id=%s FOR UPDATE SKIP LOCKED',
                           (candidato['id'],)).fetchone()
    instante = reloj.ahora(conn)
    if pedido is None or pedido['estado'] != 'CONFIRMADO' or pedido['cierre_at'] > instante:
        return None
    pct = conn.execute('SELECT reembolso_no_retiro_pct FROM salvabolsa.politicas_negocio WHERE id=%s',
                       (pedido['politica_id'],)).fetchone()['reembolso_no_retiro_pct']
    comercio, vecino = repartir(pedido['total_clp'], pct)
    estados.no_retirar_pedido(conn, pedido, instante)
    credenciales.invalidar(conn, pedido['id'], instante)
    pago = conn.execute('SELECT * FROM salvabolsa.pagos WHERE pedido_id=%s AND aplicado',
                        (pedido['id'],)).fetchone()
    if pago is None:
        raise ErrorAPI(409, 'TRANSICION_NO_PERMITIDA', 'El pedido no tiene un pago aplicado.')
    fila = conn.execute("""INSERT INTO salvabolsa.liquidaciones
        (pedido_id,pago_id,tipo,total_clp,comercio_clp,vecino_clp,reembolso_pct,creada_at)
        VALUES (%s,%s,'NO_RETIRO',%s,%s,%s,%s,%s) RETURNING id""",
        (pedido['id'], pago['id'], pedido['total_clp'], comercio, vecino, pct, instante)).fetchone()
    auditoria.registrar(conn, actor_tipo='SISTEMA', accion='LIQUIDAR_NO_RETIRO',
        entidad='liquidaciones', entidad_id=fila['id'], monto_clp=pedido['total_clp'],
        despues={'tipo': 'NO_RETIRO', 'comercioClp': comercio, 'vecinoClp': vecino})
    movimientos.compensar_no_retiro(conn, pedido, pago['id'], fila['id'], comercio)
    if vecino:
        reembolsos.crear(conn, pago, vecino, 'NO_RETIRO', fila['id'])
    notificacion = conn.execute("""INSERT INTO salvabolsa.notificaciones
        (usuario_id,pedido_id,tipo,deduplicacion,programada_at)
        VALUES (%s,%s,'NO_RETIRO',%s,%s) RETURNING id""",
        (pedido['vecino_id'], pedido['id'], f"no-retiro:{pedido['id']}", instante)).fetchone()
    auditoria.registrar(conn, actor_tipo='SISTEMA', accion='PROGRAMAR_NOTIFICACION',
        entidad='notificaciones', entidad_id=notificacion['id'], despues={'estado': 'PENDIENTE'})
    porcentaje = int(Decimal(pct).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    resultado = dict(pedidoId=pedido['id'], numeroPedido=pedido['numero'], montoTotal=pedido['total_clp'],
        porcentajeComercio=100-porcentaje, porcentajeReembolso=porcentaje,
        compensacionComercio=comercio, reembolsoVecino=vecino,
        corteCierre=pedido['cierre_at'].astimezone(reloj.SANTIAGO), liquidadoEn=instante)
    if vecino:
        resultado['estadoReembolso'] = 'SOLICITADO'
    return resultado


def liquidar_no_retiro(comercio_id=None, *, limite=100, verificar=None):
    if type(limite) is not int or limite < 1:
        raise ValueError('El lote debe ser positivo.')
    with psycopg.connect(row_factory=dict_row) as conn:
        instante = reloj.ahora(conn)
        if comercio_id is not None:
            comprobar_cierre(conn, comercio_id, instante)
    resultado = dict(ejecutadoEn=instante, comerciosProcesados=0, liquidaciones=[],
                     totalCompensado=0, totalReembolsado=0)
    comercios, ultimo = set(), UUID(int=0)
    while True:
        if verificar:
            verificar()
        with psycopg.connect(row_factory=dict_row) as conn:
            candidatos = conn.execute("""SELECT id,vecino_id,comercio_id FROM salvabolsa.pedidos
                WHERE estado='CONFIRMADO' AND cierre_at<=%s AND id>%s
                AND (%s::uuid IS NULL OR comercio_id=%s) ORDER BY id LIMIT %s""",
                (instante, ultimo, comercio_id, comercio_id, limite)).fetchall()
        if not candidatos:
            return resultado
        for candidato in candidatos:
            ultimo = candidato['id']
            if verificar:
                verificar()
            try:
                with psycopg.connect(row_factory=dict_row) as conn:
                    liquidado = liquidar_pedido(conn, candidato)
                if liquidado:
                    resultado['liquidaciones'].append(liquidado)
                    resultado['totalCompensado'] += liquidado['compensacionComercio']
                    resultado['totalReembolsado'] += liquidado['reembolsoVecino']
                    comercios.add(candidato['comercio_id'])
                    resultado['comerciosProcesados'] = len(comercios)
            except Exception:
                logger.error('No se pudo liquidar un pedido.')
