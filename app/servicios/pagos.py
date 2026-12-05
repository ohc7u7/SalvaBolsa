"""Inicio de pago en tres fases; cada conexión se cierra antes de la pasarela."""
from uuid import UUID, NAMESPACE_URL, uuid5

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.esquemas.pago import SesionPago
from app.integraciones import pasarela
from app.nucleo.errores import ErrorAPI
from app.servicios.compras_pagos import ESTADO_API
from . import auditoria, idempotencia, reloj
from .carrito import vecino_existente

OPERACION = 'iniciarPago'


def auditar(conn, vecino, entidad, identificador, anterior, nuevo):
    auditoria.registrar(conn, actor_tipo='VECINO', actor_usuario_id=vecino,
        accion='CAMBIAR_ESTADO', entidad=entidad, entidad_id=identificador,
        antes={'estado': anterior}, despues={'estado': nuevo})


def bloquear(conn, vecino, pedido_id):
    vecino_existente(conn, vecino, bloquear=True)
    pedido = conn.execute('SELECT * FROM salvabolsa.pedidos WHERE id=%s FOR UPDATE',
                          (pedido_id,)).fetchone()
    if pedido is None:
        raise ErrorAPI(404, 'RECURSO_NO_ENCONTRADO', 'No se encontró el pedido.')
    if pedido['vecino_id'] != vecino:
        raise ErrorAPI(403, 'RECURSO_AJENO', 'El pedido pertenece a otro vecino.')
    return pedido


def validar_pedido(conn, pedido, instante):
    if pedido['estado'] != 'EN_CARRITO':
        estado = ESTADO_API[pedido['estado']]
        raise ErrorAPI(409, 'TRANSICION_NO_PERMITIDA', 'El pedido no está en carrito',
            [{'campo': 'estado', 'motivo': 'Estado actual ' + estado, 'valor': estado}])
    if conn.execute("SELECT id FROM salvabolsa.pagos WHERE pedido_id=%s AND estado='APROBADO'",
                    (pedido['id'],)).fetchone():
        raise ErrorAPI(409, 'TRANSICION_NO_PERMITIDA', 'El pedido ya fue pagado.')
    if pedido['vence_retencion_at'] <= instante:
        raise ErrorAPI(409, 'RETENCION_VENCIDA', 'Tu retención venció y las bolsas volvieron a la venta',
            [{'campo': 'retencionExpiraEn', 'motivo': 'Vencida según hora del servidor',
              'valor': pedido['vence_retencion_at'].astimezone(reloj.SANTIAGO).isoformat()}])


def registro_clave(conn, vecino, clave):
    return conn.execute("""SELECT * FROM salvabolsa.idempotencia
        WHERE usuario_id=%s AND operacion=%s AND clave=%s FOR UPDATE""",
        (vecino, OPERACION, clave)).fetchone()


def cerrar(conn, vecino, clave, estado, cuerpo):
    conn.execute("""UPDATE salvabolsa.idempotencia SET estado_http=%s, respuesta=%s
        WHERE usuario_id=%s AND operacion=%s AND clave=%s""",
        (estado, Jsonb(cuerpo), vecino, OPERACION, clave))
    return idempotencia.Respuesta(estado, cuerpo, False)


def preparar(vecino, pedido_id, datos, clave):
    cuerpo_hash = idempotencia._hash_cuerpo(dict(pedidoId=str(pedido_id), **datos.model_dump(mode='json')))
    with psycopg.connect(row_factory=dict_row) as conn:
        pedido = bloquear(conn, vecino, pedido_id)
        instante = reloj.ahora(conn)
        registro = registro_clave(conn, vecino, clave)
        if registro:
            # También se conserva la identidad de solicitudes todavía sin respuesta.
            if registro['cuerpo_hash'] != cuerpo_hash:
                raise ErrorAPI(409, 'IDEMPOTENCY_KEY_REUTILIZADA',
                    'La clave de idempotencia ya se usó con una solicitud distinta',
                    [{'campo': 'X-Idempotency-Key', 'motivo': 'Cuerpo distinto al original', 'valor': str(clave)}])
            if registro['estado_http'] is not None:
                return idempotencia.Respuesta(registro['estado_http'], registro['respuesta'], True)
        validar_pedido(conn, pedido, instante)
        faltantes = [{'campo': 'aceptaciones.' + campo, 'motivo': 'Debe ser true', 'valor': 'false'}
                     for campo, valor in datos.aceptaciones.model_dump().items() if not valor]
        if faltantes:
            raise ErrorAPI(422, 'CONDICIONES_NO_ACEPTADAS',
                           'Debes aceptar las condiciones de compra para continuar', faltantes)
        if registro:
            pago = conn.execute('SELECT * FROM salvabolsa.pagos WHERE id=%s FOR UPDATE',
                (UUID(registro['respuesta']['pagoId']),)).fetchone()
            if pago['estado'] not in {'CREADO', 'PENDIENTE'} or pago['vence_at'] <= instante:
                raise ErrorAPI(409, 'TRANSICION_NO_PERMITIDA', 'Este intento de pago ya terminó.')
        else:
            pago = conn.execute("""SELECT * FROM salvabolsa.pagos WHERE pedido_id=%s
                AND estado IN ('CREADO','PENDIENTE') AND vence_at>%s
                ORDER BY creado_at,id LIMIT 1 FOR UPDATE""", (pedido_id, instante)).fetchone()
        if pago is None:
            externa = uuid5(NAMESPACE_URL, f'salvabolsa:pago:{vecino}:{clave}')
            pago = conn.execute("""INSERT INTO salvabolsa.pagos
                (pedido_id,proveedor,idempotencia,monto_clp,vence_at,creado_at)
                VALUES (%s,%s,%s,%s,%s,%s) RETURNING *""",
                (pedido_id, pasarela.PROVEEDOR, externa, pedido['total_clp'],
                 pedido['vence_retencion_at'], instante)).fetchone()
            auditar(conn, vecino, 'pagos', pago['id'], None, 'CREADO')
            operacion = conn.execute("""INSERT INTO salvabolsa.operaciones_pasarela
                (tipo,pago_id,idempotencia,proveedor,reintentar_hasta,creada_at)
                VALUES ('PAGO',%s,%s,%s,%s,%s) RETURNING *""",
                (pago['id'], externa, pasarela.PROVEEDOR, pago['vence_at'], instante)).fetchone()
            auditar(conn, vecino, 'operaciones_pasarela', operacion['id'], None, 'PENDIENTE')
        else:
            operacion = conn.execute('SELECT * FROM salvabolsa.operaciones_pasarela WHERE pago_id=%s',
                                    (pago['id'],)).fetchone()
        conn.execute("""UPDATE salvabolsa.pedidos SET aceptacion_version='1.0', aceptacion_at=%s
            WHERE id=%s""", (instante, pedido_id))
        auditoria.registrar(conn, actor_tipo='VECINO', actor_usuario_id=vecino,
            accion='ACEPTAR_CONDICIONES', entidad='pedidos', entidad_id=pedido_id,
            despues={'aceptacion_version': '1.0', 'aceptacion_at': instante.isoformat()})
        if registro is None:
            # Con estado_http NULL, respuesta es una referencia interna, nunca una respuesta HTTP.
            conn.execute("""INSERT INTO salvabolsa.idempotencia
                (usuario_id,operacion,clave,cuerpo_hash,respuesta,creada_at,expira_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s + interval '24 hours')""",
                (vecino, OPERACION, clave, cuerpo_hash, Jsonb({'pagoId': str(pago['id'])}), instante, instante))
        intento = None
        if pago['sesion_externa_id'] is None:
            intento = conn.execute("""INSERT INTO salvabolsa.intentos_pasarela
                (operacion_id,numero,iniciado_at)
                SELECT %s,coalesce(max(numero),0)+1,%s FROM salvabolsa.intentos_pasarela
                WHERE operacion_id=%s RETURNING id""", (operacion['id'], instante, operacion['id'])).fetchone()['id']
            auditar(conn, vecino, 'intentos_pasarela', intento, None, 'EN_CURSO')
        return pedido, pago, intento


def finalizar(vecino, pedido_id, clave, pago_id, intento, sesion):
    with psycopg.connect(row_factory=dict_row) as conn:
        pedido = bloquear(conn, vecino, pedido_id)
        instante = reloj.ahora(conn)
        pago = conn.execute('SELECT * FROM salvabolsa.pagos WHERE id=%s FOR UPDATE', (pago_id,)).fetchone()
        operacion = conn.execute('SELECT * FROM salvabolsa.operaciones_pasarela WHERE pago_id=%s FOR UPDATE',
                                (pago_id,)).fetchone()
        if intento is not None:
            resultado = 'ACEPTADA' if sesion else 'SIN_RESPUESTA'
            conn.execute("""UPDATE salvabolsa.intentos_pasarela SET terminado_at=%s,resultado=%s
                WHERE id=%s""", (instante, resultado, intento))
            auditar(conn, vecino, 'intentos_pasarela', intento, 'EN_CURSO', resultado)
        if sesion is not None:
            conn.execute('UPDATE salvabolsa.pagos SET sesion_externa_id=%s WHERE id=%s',
                         (sesion.sesion_id, pago_id))
            if pago['estado'] == 'CREADO':
                conn.execute("UPDATE salvabolsa.pagos SET estado='PENDIENTE' WHERE id=%s", (pago_id,))
                auditar(conn, vecino, 'pagos', pago_id, 'CREADO', 'PENDIENTE')
            conn.execute('UPDATE salvabolsa.operaciones_pasarela SET referencia_externa=%s WHERE id=%s',
                         (sesion.sesion_id, operacion['id']))
            if operacion['estado'] == 'PENDIENTE':
                conn.execute("UPDATE salvabolsa.operaciones_pasarela SET estado='ENVIADA' WHERE id=%s",
                             (operacion['id'],))
                auditar(conn, vecino, 'operaciones_pasarela', operacion['id'], 'PENDIENTE', 'ENVIADA')
        registro = registro_clave(conn, vecino, clave)
        if registro['estado_http'] is not None:
            return idempotencia.Respuesta(registro['estado_http'], registro['respuesta'], True)
        if sesion is None:
            # Salir normalmente confirma el intento fallido; el 503 se lanza fuera de la transacción.
            return None
        try:
            validar_pedido(conn, pedido, instante)
            if (pago['estado'] in {'RECHAZADO', 'VENCIDO'} or pago['vence_at'] <= instante
                    or pago['monto_clp'] != pedido['total_clp']):
                raise ErrorAPI(409, 'TRANSICION_NO_PERMITIDA', 'El pedido o el pago cambiaron durante el inicio.')
        except ErrorAPI as exc:
            return cerrar(conn, vecino, clave, exc.estado, dict(code=exc.codigo, message=exc.mensaje,
                details=exc.detalles, timestamp=instante.isoformat()))
        respuesta = SesionPago(sesionPagoId=sesion.sesion_id, pedidoId=pedido_id,
            numeroPedido=pedido['numero'], monto=pago['monto_clp'], moneda='CLP', urlPago=sesion.url,
            expiraEn=pago['vence_at'].astimezone(reloj.SANTIAGO), estado='CREADA')
        return cerrar(conn, vecino, clave, 201, respuesta.model_dump(mode='json'))


def iniciar(vecino, pedido_id, datos, clave):
    preparado = preparar(vecino, pedido_id, datos, clave)
    if isinstance(preparado, idempotencia.Respuesta):
        return preparado
    pedido, pago, intento = preparado
    sesion = None
    if pago['sesion_externa_id']:
        sesion = pasarela.SesionExterna(pago['sesion_externa_id'], pasarela.url_sesion(pago['sesion_externa_id']))
    else:
        try:
            sesion = pasarela.crear_sesion(pago_id=pago['id'], idempotencia=pago['idempotencia'],
                numero_pedido=pedido['numero'], monto=pago['monto_clp'], vence_at=pago['vence_at'],
                url_retorno=datos.urlRetorno)
        except pasarela.ErrorPasarela:
            pass
    respuesta = finalizar(vecino, pedido_id, clave, pago['id'], intento, sesion)
    if respuesta is None:
        raise ErrorAPI(503, 'PASARELA_NO_DISPONIBLE', 'La pasarela no está disponible. Reintenta con la misma clave.')
    return respuesta
