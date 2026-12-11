"""Verificación y entrega; la conexión del llamador delimita la transacción."""
from datetime import timedelta
from math import ceil
from time import sleep
from uuid import UUID

from psycopg.errors import LockNotAvailable

from app.esquemas.retiro import EntregaConfirmada, VerificacionRetiro
from app.nucleo.errores import ErrorAPI
from . import auditoria, carrito, credenciales, estados, idempotencia, movimientos, reloj


def detalle(campo, motivo, valor):
    return dict(campo=campo, motivo=motivo, valor=str(valor))


def bloqueo(hasta, instante):
    return ErrorAPI(429, 'VALIDACION_BLOQUEADA', 'Validación bloqueada temporalmente.',
        [detalle('desbloqueoEn', 'Bloqueo temporal del comercio', carrito.local(hasta).isoformat())],
        {'Retry-After': str(max(0, ceil((hasta - instante).total_seconds())))})


def comprobar_estado(pedido):
    if pedido['estado'] == 'RETIRADO':
        raise ErrorAPI(409, 'PEDIDO_YA_RETIRADO', 'Este pedido ya fue retirado.',
            [detalle('retiradoEn', 'Retiro ya registrado', carrito.local(pedido['actualizado_at']).isoformat())])
    if pedido['estado'] != 'CONFIRMADO':
        raise ErrorAPI(409, 'TRANSICION_NO_PERMITIDA', 'El pedido no admite una entrega.')


def comprobar_vigencia_credencial(credencial, instante):
    if credencial is None or credencial['invalidada_at'] is not None or instante >= credencial['expira_at']:
        raise ErrorAPI(409, 'CREDENCIAL_VENCIDA', 'La credencial ha vencido.')


def comprobar_horario(pedido, instante):
    segundo = int(instante.timestamp())
    if segundo < int(pedido['inicio_retiro_at'].timestamp()):
        raise ErrorAPI(422, 'VENTANA_NO_INICIADA', 'La ventana de retiro aún no comienza.',
            [detalle('ventana.inicio', 'Hora del servidor anterior al inicio', carrito.local(pedido['inicio_retiro_at']).isoformat())])
    if segundo > int(pedido['limite_retiro_at'].timestamp()):
        raise ErrorAPI(409, 'FUERA_DE_PLAZO_RETIRO', 'Fuera del plazo de retiro.',
            [detalle('limiteRetiro', 'Hora del servidor posterior al límite',
                     carrito.local(pedido['limite_retiro_at']).isoformat())])


def buscar_credencial(conn, comercio, datos):
    if datos.metodo == 'QR':
        claims = credenciales.verificar_qr(datos.qrToken, comprobar_vencimiento=False)
        return conn.execute("""SELECT * FROM salvabolsa.credenciales_retiro
            WHERE jti=%s AND pedido_id=%s AND comercio_id=%s""",
            (UUID(claims['jti']), UUID(claims['pid']), UUID(claims['cid']))).fetchone()
    clave = credenciales.configuracion()[3]
    # Incluir historial permite distinguir vencimiento/rotación y uso previo.
    # Si se reutilizó el código, la emisión más reciente tiene precedencia.
    return conn.execute("""SELECT * FROM salvabolsa.credenciales_retiro
        WHERE comercio_id=%s AND codigo_hmac=%s
        ORDER BY (invalidada_at IS NULL) DESC, emitida_at DESC, id DESC LIMIT 1""",
        (comercio, credenciales.huella(comercio, datos.codigoRespaldo, clave))).fetchone()


def verificar(conn, comercio, datos):
    # El contador exige FOR UPDATE sobre comercio. No esperar por vecino/pedido
    # mientras se retiene ese bloqueo: la entrega/cierre puede necesitar la FK
    # del comercio al insertar su movimiento. Reintentar libera ambos bloqueos.
    while True:
        try:
            with conn.transaction():
                return _verificar(conn, comercio, datos)
        except LockNotAvailable:
            sleep(0.01)


def _verificar(conn, comercio, datos):
    local = conn.execute('SELECT * FROM salvabolsa.comercios WHERE id=%s FOR UPDATE',
                         (comercio,)).fetchone()
    if local is None:
        raise ErrorAPI(404, 'RECURSO_NO_ENCONTRADO', 'No se encontró el comercio.')
    instante = reloj.ahora(conn)
    hasta = local['validacion_bloqueada_hasta']
    if hasta is not None and instante < hasta:
        return bloqueo(hasta, instante)
    error, credencial, pedido = None, None, None
    try:
        credencial = buscar_credencial(conn, comercio, datos)
        if credencial is None:
            raise ErrorAPI(404, 'CREDENCIAL_NO_ENCONTRADA', 'Credencial inválida.')
        if credencial['comercio_id'] != comercio:
            raise ErrorAPI(403, 'PEDIDO_DE_OTRO_COMERCIO', 'Este pedido no corresponde a tu local.')
        referencia = conn.execute('SELECT vecino_id FROM salvabolsa.pedidos WHERE id=%s',
                                   (credencial['pedido_id'],)).fetchone()
        conn.execute('SELECT id FROM salvabolsa.vecinos WHERE id=%s FOR KEY SHARE NOWAIT',
                     (referencia['vecino_id'],)).fetchone()
        pedido = conn.execute('SELECT * FROM salvabolsa.pedidos WHERE id=%s FOR KEY SHARE NOWAIT',
                              (credencial['pedido_id'],)).fetchone()
        # La credencial pudo rotar antes de adquirir el bloqueo del pedido.
        credencial = conn.execute('SELECT * FROM salvabolsa.credenciales_retiro WHERE id=%s',
                                   (credencial['id'],)).fetchone()
        comprobar_estado(pedido)
        comprobar_vigencia_credencial(credencial, instante)
        comprobar_horario(pedido, instante)
    except ErrorAPI as exc:
        if exc.estado >= 500:
            raise
        error = exc
    if error:
        desde = max(instante - timedelta(minutes=5), hasta) if hasta else instante - timedelta(minutes=5)
        fallos = conn.execute("""SELECT count(*) AS cantidad FROM salvabolsa.validaciones_retiro
            WHERE comercio_id=%s AND resultado='RECHAZADA' AND creada_at>=%s AND creada_at<=%s""",
            (comercio, desde, instante)).fetchone()['cantidad'] + 1
        if fallos >= 10:
            nuevo_hasta = instante + timedelta(minutes=15)
            conn.execute('UPDATE salvabolsa.comercios SET validacion_bloqueada_hasta=%s WHERE id=%s',
                         (nuevo_hasta, comercio))
            auditoria.registrar(conn, actor_tipo='COMERCIO', accion='BLOQUEAR_VALIDACION_RETIRO',
                entidad='comercios', entidad_id=comercio,
                despues={'desbloqueoEn': nuevo_hasta.isoformat()})
            error = bloqueo(nuevo_hasta, instante)
        elif error.codigo == 'CREDENCIAL_NO_ENCONTRADA':
            error.detalles = [detalle('intentosFallidosRestantes', 'Intentos antes del bloqueo', 10 - fallos)]
    propia = credencial is not None and credencial['comercio_id'] == comercio
    validacion = conn.execute("""INSERT INTO salvabolsa.validaciones_retiro
        (comercio_id,credencial_id,pedido_id,metodo,resultado,motivo,creada_at)
        VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
        (comercio, credencial['id'] if propia else None, pedido['id'] if pedido else None,
         datos.metodo, 'RECHAZADA' if error else 'VALIDA', error.codigo if error else None, instante)).fetchone()
    auditoria.registrar(conn, actor_tipo='COMERCIO', accion='VERIFICAR_RETIRO',
        entidad='validaciones_retiro', entidad_id=validacion['id'],
        despues={'resultado': validacion['resultado'], 'motivo': error.codigo if error else None})
    if error:
        return error
    detalles = conn.execute("""SELECT d.*, r.bolsa_id, pub.nombre, pub.fin_at, cat.nombre AS categoria
        FROM salvabolsa.detalles_pedido d JOIN salvabolsa.reservas r ON r.detalle_id=d.id
        JOIN salvabolsa.publicaciones pub ON pub.id=d.publicacion_id
        JOIN salvabolsa.categorias cat ON cat.id=pub.categoria_id
        WHERE d.pedido_id=%s AND d.quitado_at IS NULL
        AND r.estado IN ('ADJUDICADA','RETIRADA','NO_RETIRADA') ORDER BY d.id""",
        (pedido['id'],)).fetchall()
    nombre = conn.execute('SELECT nombre FROM salvabolsa.usuarios WHERE id=%s',
                          (pedido['vecino_id'],)).fetchone()['nombre'].split()
    abreviado = nombre[0] + (' ' + nombre[1][0] + '.' if len(nombre) > 1 else '')
    return VerificacionRetiro(validacionId=validacion['id'], metodo=datos.metodo,
        expiraEn=instante + timedelta(seconds=120), pedido=dict(pedidoId=pedido['id'],
            numeroPedido=pedido['numero'], vecinoNombre=abreviado, total=pedido['total_clp'],
            items=[carrito.presentar_item(d, retenido=False) for d in detalles],
            ventana=carrito.presentar_ventana(pedido, detalles)))


def confirmar(conn, comercio, validacion_id, clave):
    local = conn.execute('SELECT usuario_id FROM salvabolsa.comercios WHERE id=%s', (comercio,)).fetchone()
    if local is None:
        raise ErrorAPI(404, 'RECURSO_NO_ENCONTRADO', 'No se encontró el comercio.')
    return idempotencia.ejecutar(conn, usuario_id=local['usuario_id'], operacion='confirmarEntrega',
        clave=clave, cuerpo={'validacionId': str(validacion_id)},
        accion=lambda: (200, entregar(conn, comercio, validacion_id).model_dump(mode='json')))


def entregar(conn, comercio, validacion_id):
    validacion = conn.execute('SELECT * FROM salvabolsa.validaciones_retiro WHERE id=%s',
                              (validacion_id,)).fetchone()
    if validacion is None:
        raise ErrorAPI(404, 'RECURSO_NO_ENCONTRADO', 'No se encontró la validación.')
    if validacion['comercio_id'] != comercio:
        raise ErrorAPI(403, 'RECURSO_AJENO', 'La validación pertenece a otro comercio.')
    if validacion['resultado'] == 'RECHAZADA':
        raise ErrorAPI(409, 'TRANSICION_NO_PERMITIDA', 'La validación no admite una entrega.')
    referencia = conn.execute('SELECT vecino_id FROM salvabolsa.pedidos WHERE id=%s',
                              (validacion['pedido_id'],)).fetchone()
    carrito.vecino_existente(conn, referencia['vecino_id'], bloquear=True)
    pedido = conn.execute('SELECT * FROM salvabolsa.pedidos WHERE id=%s FOR UPDATE',
                          (validacion['pedido_id'],)).fetchone()
    instante = reloj.ahora(conn)
    if instante >= validacion['creada_at'] + timedelta(seconds=120):
        raise ErrorAPI(409, 'VALIDACION_EXPIRADA', 'La verificación expiró; vuelve a escanear la credencial.')
    comprobar_estado(pedido)
    comprobar_horario(pedido, instante)
    # La emisión y la invalidación usan el mismo bloqueo del pedido.
    credencial = conn.execute("""SELECT expira_at, invalidada_at FROM salvabolsa.credenciales_retiro
        WHERE id=%s AND pedido_id=%s AND comercio_id=%s""",
        (validacion['credencial_id'], pedido['id'], comercio)).fetchone()
    comprobar_vigencia_credencial(credencial, instante)
    estados.retirar_pedido(conn, pedido, instante)
    credenciales.invalidar(conn, pedido['id'], instante, actor_tipo='COMERCIO')
    conn.execute("""UPDATE salvabolsa.validaciones_retiro SET resultado='CONFIRMADA', confirmada_at=%s
        WHERE id=%s""", (instante, validacion_id))
    estados.auditar(conn, 'validaciones_retiro', validacion_id, 'VALIDA', 'CONFIRMADA', actor_tipo='COMERCIO')
    movimientos.liquidar_retiro(conn, pedido, instante)
    notificacion = conn.execute("""INSERT INTO salvabolsa.notificaciones
        (usuario_id,pedido_id,tipo,deduplicacion,programada_at)
        VALUES (%s,%s,'RETIRO_CONFIRMADO',%s,%s) RETURNING id""",
        (pedido['vecino_id'], pedido['id'], f"retiro:{pedido['id']}", instante)).fetchone()
    auditoria.registrar(conn, actor_tipo='COMERCIO', accion='PROGRAMAR_NOTIFICACION',
        entidad='notificaciones', entidad_id=notificacion['id'], despues={'estado': 'PENDIENTE'})
    return EntregaConfirmada(pedidoId=pedido['id'], numeroPedido=pedido['numero'], estado='RETIRADA',
        retiradoEn=instante, montoLiberado=pedido['total_clp'], porcentajeLiberado=100,
        estadoFondos='DISPONIBLE', saldoDisponible=movimientos.saldo_disponible(conn, comercio),
        credencialInvalidada=True)
