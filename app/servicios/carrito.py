from collections import defaultdict
from datetime import timedelta

from app.esquemas_carrito import Carrito
from app.esquemas.categorias import CODIGO_POR_CATEGORIA
from app.nucleo.errores import ErrorAPI
from app.servicios.compras_pagos import ESTADO_API, INSIGNIAS
from . import estados, idempotencia, reloj
from .publicaciones import politica_vigente


def error(estado, codigo, mensaje, campo, motivo, valor):
    raise ErrorAPI(estado, codigo, mensaje, [{'campo': campo, 'motivo': motivo, 'valor': str(valor)}])


def vecino_existente(conn, vecino, *, bloquear=False):
    fila = conn.execute('SELECT id FROM salvabolsa.vecinos WHERE id=%s' + (' FOR UPDATE' if bloquear else ''),
                        (vecino,)).fetchone()
    if fila is None:
        raise ErrorAPI(404, 'RECURSO_NO_ENCONTRADO', 'No se encontró el vecino.')


def pedidos_bloqueados(conn, vecino):
    return conn.execute("""SELECT * FROM salvabolsa.pedidos
        WHERE vecino_id=%s AND estado='EN_CARRITO' ORDER BY id FOR UPDATE""", (vecino,)).fetchall()


def local(fecha):
    return fecha.astimezone(reloj.SANTIAGO)


def presentar_item(detalle, *, retenido=True):
    resultado = dict(itemId=detalle['id'], bolsaId=detalle['bolsa_id'],
        publicacionId=detalle['publicacion_id'], categoria=CODIGO_POR_CATEGORIA[detalle['categoria']],
        nombre=detalle['nombre'], precioRemate=detalle['precio_clp'],
        valorMinimoGarantizado=detalle['valor_minimo_clp'], estadoBolsa='RESERVADA')
    if retenido:
        resultado['retencionExpiraEn'] = local(detalle['vence_at'])
    return resultado


def presentar_ventana(pedido, detalles):
    return dict(inicio=local(pedido['inicio_retiro_at']),
        fin=local(min(d['fin_at'] for d in detalles)),
        limiteRetiro=local(pedido['limite_retiro_at']), corteCierre=local(pedido['cierre_at']))


def obtener(conn, vecino, instante=None, politica=None):
    vecino_existente(conn, vecino)
    instante = instante or reloj.ahora(conn)
    politica = politica or politica_vigente(conn, instante)
    pedidos = conn.execute("""
        SELECT p.*, c.nombre AS nombre_comercio, c.comuna
        FROM salvabolsa.pedidos p JOIN salvabolsa.comercios c ON c.id=p.comercio_id
        JOIN salvabolsa.usuarios u ON u.id=c.usuario_id
        WHERE p.vecino_id=%s AND p.estado='EN_CARRITO' AND p.vence_retencion_at>%s
          AND u.estado<>'ELIMINADA' ORDER BY p.id
    """, (vecino, instante)).fetchall()
    detalles = defaultdict(list)
    if pedidos:
        filas = conn.execute("""
            SELECT d.*, r.bolsa_id, r.vence_at, pub.nombre, pub.fin_at, cat.nombre AS categoria
            FROM salvabolsa.detalles_pedido d JOIN salvabolsa.reservas r ON r.detalle_id=d.id
            JOIN salvabolsa.publicaciones pub ON pub.id=d.publicacion_id
            JOIN salvabolsa.categorias cat ON cat.id=pub.categoria_id
            WHERE d.pedido_id=ANY(%s) AND d.quitado_at IS NULL AND r.estado='RETENIDA'
            ORDER BY d.id
        """, ([p['id'] for p in pedidos],)).fetchall()
        for fila in filas:
            detalles[fila['pedido_id']].append(fila)
    resultado = []
    for p in pedidos:
        activos = detalles[p['id']]
        estado = ESTADO_API[p['estado']]
        resultado.append(dict(
            pedidoId=p['id'], numeroPedido=p['numero'], estado=estado, insignia=INSIGNIAS[estado],
            comercio=dict(comercioId=p['comercio_id'], nombreComercial=p['nombre_comercio'],
                          direccion=p['direccion_retiro_snapshot'],
                          comuna={'Temuco': 'TEMUCO', 'Padre Las Casas': 'PADRE_LAS_CASAS'}[p['comuna']]),
            items=[presentar_item(d) for d in activos],
            total=p['total_clp'], ventana=presentar_ventana(p, activos),
            retencionExpiraEn=local(p['vence_retencion_at']),
            credencialDisponible=False, reembolsos=[], creadoEn=local(p['creado_at']),
            actualizadoEn=local(p['actualizado_at'])))
    respuesta = dict(pedidos=resultado, bolsasRetenidas=sum(len(p['items']) for p in resultado),
                     maxBolsasRetenidas=politica['max_retenidas'], total=sum(p['total'] for p in resultado),
                     horaServidor=instante)
    if pedidos:
        respuesta['proximoVencimiento'] = local(min(p['vence_retencion_at'] for p in pedidos))
    return respuesta


def recalcular(conn, pedido, instante, vecino):
    resumen = conn.execute("""
        SELECT count(*) AS cantidad, coalesce(sum(d.precio_clp),0) AS total,
               max(pub.inicio_at) AS inicio, min(pub.limite_retiro_at) AS limite,
               min(pub.cierre_at) AS cierre, min(r.vence_at) AS vence
        FROM salvabolsa.detalles_pedido d JOIN salvabolsa.publicaciones pub ON pub.id=d.publicacion_id
        JOIN salvabolsa.reservas r ON r.detalle_id=d.id AND r.estado='RETENIDA'
        WHERE d.pedido_id=%s AND d.quitado_at IS NULL
    """, (pedido['id'],)).fetchone()
    if resumen['cantidad']:
        conn.execute("""UPDATE salvabolsa.pedidos SET total_clp=%s, inicio_retiro_at=%s,
            limite_retiro_at=%s, cierre_at=%s, vence_retencion_at=%s WHERE id=%s""",
            (int(resumen['total']), resumen['inicio'], resumen['limite'], resumen['cierre'], resumen['vence'], pedido['id']))
    else:
        conn.execute('UPDATE salvabolsa.pedidos SET total_clp=0 WHERE id=%s', (pedido['id'],))
    estados.cambiar_pedido(conn, pedido, instante, 'EN_CARRITO' if resumen['cantidad'] else 'ANULADO', vecino=vecino)


def comprobar_pago_en_curso(conn, pedido, instante):
    if conn.execute("""SELECT id FROM salvabolsa.pagos WHERE pedido_id=%s
        AND estado IN ('CREADO','PENDIENTE') AND vence_at>%s LIMIT 1""",
        (pedido['id'], instante)).fetchone():
        raise ErrorAPI(409, 'TRANSICION_NO_PERMITIDA', 'El pedido tiene un pago en curso.')


def agregar(conn, vecino, datos, clave):
    vecino_existente(conn, vecino, bloquear=True)

    def accion():
        publicacion = conn.execute("""
            SELECT pub.*, c.direccion FROM salvabolsa.publicaciones pub
            JOIN salvabolsa.comercios c ON c.id=pub.comercio_id
            JOIN salvabolsa.usuarios u ON u.id=c.usuario_id
            WHERE pub.id=%s AND u.estado<>'ELIMINADA'
        """, (datos.publicacionId,)).fetchone()
        if publicacion is None:
            raise ErrorAPI(404, 'RECURSO_NO_ENCONTRADO', 'No se encontró la publicación.')
        pedidos = pedidos_bloqueados(conn, vecino)
        estados.bloquear_bolsas(conn, pedidos)
        instante = reloj.ahora(conn)
        vencidos = [p for p in pedidos if p['vence_retencion_at'] <= instante]
        for pedido in vencidos:
            estados.liberar_pedido(conn, pedido, instante, True)
        activos = [p for p in pedidos if p['vence_retencion_at'] > instante]
        for pedido in activos:
            if pedido['comercio_id'] == publicacion['comercio_id']:
                comprobar_pago_en_curso(conn, pedido, instante)
        if instante >= publicacion['fin_at']:
            error(409, 'VENTA_CERRADA', 'La venta de esta publicación ya cerró', 'ventana.fin',
                  'Hora del servidor posterior al fin de la ventana', local(publicacion['fin_at']).isoformat())
        politica = politica_vigente(conn, instante)
        retenidas = conn.execute("""
            SELECT count(*) AS cantidad FROM salvabolsa.reservas r
            JOIN salvabolsa.detalles_pedido d ON d.id=r.detalle_id
            JOIN salvabolsa.pedidos p ON p.id=d.pedido_id
            WHERE p.vecino_id=%s AND r.estado='RETENIDA' AND r.vence_at>%s AND d.quitado_at IS NULL
        """, (vecino, instante)).fetchone()['cantidad']
        maximo = politica['max_retenidas']
        if retenidas + datos.cantidad > maximo:
            error(422, 'LIMITE_RETENCIONES_ALCANZADO',
                  f'Ya tienes {maximo} bolsas retenidas; paga o libera una para continuar',
                  'cantidad', f'Retenidas {retenidas} de {maximo}', datos.cantidad)
        bolsas = conn.execute("""SELECT id FROM salvabolsa.bolsas
            WHERE publicacion_id=%s AND estado='DISPONIBLE' ORDER BY id LIMIT %s
            FOR UPDATE SKIP LOCKED""", (datos.publicacionId, datos.cantidad)).fetchall()
        if len(bolsas) != datos.cantidad:
            error(409, 'STOCK_AGOTADO', 'Esta bolsa ya no está disponible', 'publicacionId',
                  f'{len(bolsas)} bolsas DISPONIBLE', datos.publicacionId)
        pedido = next((p for p in activos if p['comercio_id'] == publicacion['comercio_id']), None)
        inicio = max(publicacion['inicio_at'], pedido['inicio_retiro_at']) if pedido else publicacion['inicio_at']
        limite = min(publicacion['limite_retiro_at'], pedido['limite_retiro_at']) if pedido else publicacion['limite_retiro_at']
        if inicio >= limite:
            error(422, 'VENTANA_INVALIDA', 'Las bolsas no tienen una ventana de retiro común.',
                  'ventana.inicio', 'El inicio debe ser anterior al límite de retiro', local(inicio).isoformat())
        vence = min(instante + timedelta(minutes=politica['retencion_min']), publicacion['limite_retiro_at'])
        if pedido is None:
            secuencia = conn.execute("SELECT nextval('salvabolsa.pedidos_numero_seq') AS numero").fetchone()['numero']
            numero = f'P-{instante:%Y%m%d}-{secuencia:04d}'
            pedido = conn.execute("""INSERT INTO salvabolsa.pedidos
                (numero,vecino_id,comercio_id,politica_id,total_clp,creado_at,actualizado_at,
                 vence_retencion_at,inicio_retiro_at,limite_retiro_at,cierre_at,direccion_retiro_snapshot)
                VALUES (%s,%s,%s,%s,0,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                (numero, vecino, publicacion['comercio_id'], politica['id'], instante, instante, vence,
                 inicio, limite, publicacion['cierre_at'], publicacion['direccion'])).fetchone()
            estados.auditar(conn, 'pedidos', pedido['id'], None, 'EN_CARRITO', vecino)
        for bolsa in bolsas:
            detalle = conn.execute("""INSERT INTO salvabolsa.detalles_pedido
                (pedido_id,publicacion_id,precio_clp,valor_minimo_clp,agregado_at)
                VALUES (%s,%s,%s,%s,%s) RETURNING id""", (pedido['id'], datos.publicacionId,
                publicacion['precio_clp'], publicacion['valor_minimo_clp'], instante)).fetchone()['id']
            reserva = conn.execute("""INSERT INTO salvabolsa.reservas
                (detalle_id,bolsa_id,retenida_at,vence_at) VALUES (%s,%s,%s,%s) RETURNING id""",
                (detalle, bolsa['id'], instante, vence)).fetchone()['id']
            estados.auditar(conn, 'reservas', reserva, None, 'RETENIDA', vecino)
            conn.execute("UPDATE salvabolsa.bolsas SET estado='RESERVADA' WHERE id=%s", (bolsa['id'],))
            estados.auditar(conn, 'bolsas', bolsa['id'], 'DISPONIBLE', 'RESERVADA', vecino)
        recalcular(conn, pedido, instante, vecino)
        respuesta = Carrito.model_validate(obtener(conn, vecino, instante, politica))
        return 201, respuesta.model_dump(mode='json', exclude_none=True)

    try:
        return idempotencia.ejecutar(conn, usuario_id=vecino, operacion='agregarAlCarrito', clave=clave,
                                    cuerpo=datos.model_dump(mode='json'), accion=accion)
    except ErrorAPI as exc:
        if exc.codigo == 'IDEMPOTENCY_KEY_REUTILIZADA':
            error(409, exc.codigo, 'La clave de idempotencia ya se usó con una solicitud distinta',
                  'X-Idempotency-Key', 'Cuerpo distinto al original', clave)
        raise


def quitar(conn, vecino, item_id):
    vecino_existente(conn, vecino, bloquear=True)
    referencia = conn.execute("""SELECT d.pedido_id, p.vecino_id FROM salvabolsa.detalles_pedido d
        JOIN salvabolsa.pedidos p ON p.id=d.pedido_id WHERE d.id=%s""", (item_id,)).fetchone()
    if referencia is None:
        raise ErrorAPI(404, 'RECURSO_NO_ENCONTRADO', 'No se encontró el item.')
    if referencia['vecino_id'] != vecino:
        raise ErrorAPI(403, 'RECURSO_AJENO', 'El item pertenece a otro vecino.')
    pedido = conn.execute('SELECT * FROM salvabolsa.pedidos WHERE id=%s FOR UPDATE',
                          (referencia['pedido_id'],)).fetchone()
    detalle = conn.execute("""SELECT d.*, r.id AS reserva_id, r.estado AS reserva_estado,
        b.id AS bolsa_id, b.estado AS bolsa_estado, pub.fin_at
        FROM salvabolsa.detalles_pedido d JOIN salvabolsa.reservas r ON r.detalle_id=d.id
        JOIN salvabolsa.bolsas b ON b.id=r.bolsa_id
        JOIN salvabolsa.publicaciones pub ON pub.id=d.publicacion_id
        WHERE d.id=%s ORDER BY r.retenida_at DESC, r.id LIMIT 1""", (item_id,)).fetchone()
    conn.execute('SELECT id FROM salvabolsa.bolsas WHERE id=%s FOR UPDATE', (detalle['bolsa_id'],)).fetchone()
    instante = reloj.ahora(conn)
    if (pedido['estado'] != 'EN_CARRITO' or pedido['vence_retencion_at'] <= instante
            or detalle['quitado_at'] is not None or detalle['reserva_estado'] != 'RETENIDA'):
        error(409, 'TRANSICION_NO_PERMITIDA', 'El item ya no puede quitarse del carrito.',
              'itemId', 'Item quitado, pedido vencido o fuera del carrito', item_id)
    estados.comprobar_sin_pago(conn, pedido)
    comprobar_pago_en_curso(conn, pedido, instante)
    conn.execute('UPDATE salvabolsa.detalles_pedido SET quitado_at=%s WHERE id=%s', (instante, item_id))
    estados.liberar_detalle(conn, detalle, instante, vecino=vecino)
    recalcular(conn, pedido, instante, vecino)
    return obtener(conn, vecino, instante)


def vaciar(conn, vecino):
    vecino_existente(conn, vecino, bloquear=True)
    pedidos = pedidos_bloqueados(conn, vecino)
    estados.bloquear_bolsas(conn, pedidos)
    instante = reloj.ahora(conn)
    for pedido in pedidos:
        estados.liberar_pedido(conn, pedido, instante, False)
