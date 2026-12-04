"""Eventos firmados e idempotentes; el commit incluye todos sus efectos."""
import hashlib
import hmac
import os
import re
from collections import Counter, defaultdict
from datetime import datetime
from typing import Literal
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, AwareDatetime, StrictInt, ValidationError, Field, field_validator

from app.integraciones import pasarela
from app.nucleo.errores import ErrorAPI
from app.servicios.compras_pagos import ESTADO_API
from . import credenciales, estados, movimientos, reembolsos, reloj


LOCK_TIMEOUT = '5s'


class WebhookEventoPago(BaseModel):
    model_config = ConfigDict(extra='ignore', strict=True)
    eventId: str = Field(max_length=150)
    tipo: Literal['PAGO_APROBADO', 'PAGO_RECHAZADO', 'SESION_VENCIDA',
                  'REEMBOLSO_COMPLETADO', 'REEMBOLSO_FALLIDO']
    ocurridoEn: AwareDatetime
    sesionPagoId: str = Field(max_length=150)
    numeroPedido: str
    monto: StrictInt = Field(ge=0)
    moneda: str
    transaccionId: str | None = Field(default=None, max_length=150)
    reembolsoId: str | None = Field(default=None, max_length=150)
    motivoRechazo: str | None = None

    @field_validator('eventId', 'tipo', 'sesionPagoId', 'numeroPedido', 'moneda',
                     'transaccionId', 'reembolsoId', 'motivoRechazo')
    @classmethod
    def texto_sin_nulo(cls, valor):
        if valor is not None and '\x00' in valor:
            raise ValueError('Texto no válido.')
        return valor


class WebhookAck(BaseModel):
    eventId: str
    resultado: Literal['PROCESADO', 'DUPLICADO_IGNORADO']
    efecto: Literal['PEDIDO_CONFIRMADO', 'PAGO_TARDIO_CONSOLIDADO',
        'PAGO_TARDIO_REEMBOLSO_TOTAL', 'PAGO_RECHAZADO_REINTENTO_PERMITIDO',
        'SESION_VENCIDA_REGISTRADA', 'REEMBOLSO_CONFIRMADO',
        'REEMBOLSO_REINTENTO_PROGRAMADO', 'SIN_EFECTO']
    pedidoId: UUID | None = None
    estadoPedido: Literal['RESERVADA', 'CONFIRMADA', 'RETIRADA', 'EXPIRADA_NO_SHOW',
                          'ANULADA', 'CANCELADA_REEMBOLSADA'] | None = None
    procesadoEn: AwareDatetime


def verificar_firma(cuerpo, firma):
    secreto = os.getenv('SALVABOLSA_PASARELA_SECRETO')
    if not secreto:
        raise ErrorAPI(500, 'ERROR_INTERNO', 'No se pudo completar la solicitud.')
    valido = False
    if firma:
        partes = firma.split(',')
        campos = [p.strip().split('=', 1) for p in partes]
        if (len(campos) == 2 and all(len(p) == 2 for p in campos)
                and {p[0] for p in campos} == {'t', 'v1'}):
            datos = dict(campos)
            t, digest = datos['t'], datos['v1']
            if re.fullmatch(r'[0-9]{1,12}', t) and re.fullmatch(r'[0-9a-fA-F]{64}', digest):
                esperado = hmac.new(secreto.encode(), t.encode('ascii') + b'.' + cuerpo,
                                    hashlib.sha256).hexdigest()
                valido = (hmac.compare_digest(esperado, digest.lower()) and
                          abs(datetime.now(reloj.SANTIAGO).timestamp() - int(t)) <= 300)
    if not valido:
        raise ErrorAPI(401, 'FIRMA_INVALIDA', 'Firma del evento inválida.')


def leer(cuerpo):
    try:
        datos = WebhookEventoPago.model_validate_json(cuerpo)
        if datos.tipo.startswith('REEMBOLSO_') and not datos.reembolsoId:
            raise ValueError()
        return datos
    except (ValidationError, ValueError):
        raise ErrorAPI(400, 'VALIDACION_ESQUEMA', 'Forma del evento inválida.') from None


def auditar(conn, tabla, identificador, anterior, nuevo):
    estados.auditar(conn, tabla, identificador, anterior, nuevo, actor_tipo='PASARELA')


def desconocido():
    return ErrorAPI(404, 'RECURSO_NO_ENCONTRADO', 'Sesión, pedido o reembolso desconocido.')


def bloquear(conn, datos):
    referencia = conn.execute("""SELECT pa.id,pa.pedido_id,p.vecino_id FROM salvabolsa.pagos pa
        JOIN salvabolsa.pedidos p ON p.id=pa.pedido_id
        WHERE pa.proveedor=%s AND pa.sesion_externa_id=%s""",
        (pasarela.PROVEEDOR, datos.sesionPagoId)).fetchone()
    if referencia is None:
        raise desconocido()
    conn.execute('SELECT id FROM salvabolsa.vecinos WHERE id=%s FOR UPDATE', (referencia['vecino_id'],))
    pedido = conn.execute('SELECT * FROM salvabolsa.pedidos WHERE id=%s FOR UPDATE',
                          (referencia['pedido_id'],)).fetchone()
    if pedido['numero'] != datos.numeroPedido:
        raise desconocido()
    instante = reloj.ahora(conn)
    detalles = conn.execute("""SELECT d.*,pub.fin_at FROM salvabolsa.detalles_pedido d
        JOIN salvabolsa.publicaciones pub ON pub.id=d.publicacion_id
        WHERE d.pedido_id=%s AND d.quitado_at IS NULL ORDER BY d.id""", (pedido['id'],)).fetchall()
    bolsas = []
    if datos.tipo == 'PAGO_APROBADO' and pedido['estado'] in ('EN_CARRITO', 'ANULADO'):
        # Un solo orden global, incluyendo las reservas retenidas y los reemplazos.
        retenidas = conn.execute("""SELECT r.bolsa_id,d.publicacion_id FROM salvabolsa.reservas r
            JOIN salvabolsa.detalles_pedido d ON d.id=r.detalle_id
            WHERE d.pedido_id=%s AND d.quitado_at IS NULL AND r.estado='RETENIDA'""",
            (pedido['id'],)).fetchall()
        ids = {r['bolsa_id'] for r in retenidas}
        tardio = pedido['estado'] == 'ANULADO' or instante >= pedido['vence_retencion_at']
        necesarias = Counter(d['publicacion_id'] for d in detalles if instante < d['fin_at']) if tardio else Counter()
        necesarias.subtract(r['publicacion_id'] for r in retenidas)
        publicaciones = [pub for pub, cantidad in necesarias.items() if cantidad > 0]
        candidatas = conn.execute("""SELECT * FROM salvabolsa.bolsas
            WHERE id=ANY(%s) OR (publicacion_id=ANY(%s) AND estado='DISPONIBLE')
            ORDER BY id""", (list(ids), publicaciones)).fetchall()
        # Releer cada candidata bajo lock, en orden global, hasta cubrir la demanda.
        # Las bolsas de otros pedidos no quedan bloqueadas por excedentes de stock.
        for candidata in candidatas:
            propia = candidata['id'] in ids
            if not propia and necesarias[candidata['publicacion_id']] <= 0:
                continue
            bolsa = conn.execute("""SELECT * FROM salvabolsa.bolsas WHERE id=%s
                AND (%s OR estado='DISPONIBLE') FOR UPDATE""",
                (candidata['id'], propia)).fetchone()
            if bolsa:
                bolsas.append(bolsa)
                if not propia:
                    necesarias[bolsa['publicacion_id']] -= 1
        if not ids <= {b['id'] for b in bolsas}:
            raise ErrorAPI(500, 'ERROR_INTERNO', 'No se pudo completar la solicitud.')
    pago = conn.execute('SELECT * FROM salvabolsa.pagos WHERE id=%s FOR UPDATE',
                        (referencia['id'],)).fetchone()
    if pago['sesion_externa_id'] != datos.sesionPagoId:
        raise desconocido()
    return pedido, pago, detalles, bolsas, instante


def notificar(conn, pedido, instante):
    comercio = conn.execute('SELECT usuario_id FROM salvabolsa.comercios WHERE id=%s',
                            (pedido['comercio_id'],)).fetchone()
    for usuario in (pedido['vecino_id'], comercio['usuario_id']):
        fila = conn.execute("""INSERT INTO salvabolsa.notificaciones
            (usuario_id,pedido_id,tipo,deduplicacion,programada_at)
            VALUES (%s,%s,'PEDIDO_CONFIRMADO',%s,%s)
            ON CONFLICT (deduplicacion) DO NOTHING RETURNING id""",
            (usuario, pedido['id'], f"pedido-confirmado:{pedido['id']}:{usuario}", instante)).fetchone()
        if fila:
            auditar(conn, 'notificaciones', fila['id'], None, 'PENDIENTE')


def tomar_todas(conn, pedido, detalles, bolsas, instante):
    disponibles = defaultdict(list)
    for bolsa in bolsas:
        # Volver a leer después de liberar una retención vencida.
        actual = conn.execute('SELECT * FROM salvabolsa.bolsas WHERE id=%s', (bolsa['id'],)).fetchone()
        if actual['estado'] == 'DISPONIBLE':
            disponibles[actual['publicacion_id']].append(actual)
    seleccion = []
    for detalle in detalles:
        candidatas = disponibles[detalle['publicacion_id']]
        if instante >= detalle['fin_at'] or not candidatas:
            return False
        seleccion.append((detalle, candidatas.pop(0)))
    if not seleccion:
        return False
    for detalle, bolsa in seleccion:
        reserva = conn.execute("""INSERT INTO salvabolsa.reservas
            (detalle_id,bolsa_id,estado,retenida_at,vence_at)
            VALUES (%s,%s,'ADJUDICADA',%s,%s) RETURNING id""",
            (detalle['id'], bolsa['id'], instante, pedido['limite_retiro_at'])).fetchone()
        auditar(conn, 'reservas', reserva['id'], None, 'ADJUDICADA')
        conn.execute("UPDATE salvabolsa.bolsas SET estado='RESERVADA' WHERE id=%s", (bolsa['id'],))
        auditar(conn, 'bolsas', bolsa['id'], 'DISPONIBLE', 'RESERVADA')
    return True


def aprobar(conn, datos, pedido, pago, detalles, bolsas, instante):
    if pago['estado'] == 'APROBADO':
        return 'SIN_EFECTO'
    otro = conn.execute('SELECT id FROM salvabolsa.pagos WHERE pedido_id=%s AND aplicado AND id<>%s',
                        (pedido['id'], pago['id'])).fetchone()
    efecto = 'SIN_EFECTO'
    motivo = 'COBRO_DUPLICADO' if otro else None
    if not otro:
        if pedido['estado'] == 'EN_CARRITO' and instante >= pedido['vence_retencion_at']:
            estados.liberar_pedido(conn, pedido, instante, vencido=True, actor_tipo='PASARELA')
            pedido['estado'] = 'ANULADO'
        if pedido['estado'] == 'EN_CARRITO':
            reservas = conn.execute("""SELECT r.* FROM salvabolsa.reservas r
                JOIN salvabolsa.detalles_pedido d ON d.id=r.detalle_id
                WHERE d.pedido_id=%s AND d.quitado_at IS NULL AND r.estado='RETENIDA'""",
                (pedido['id'],)).fetchall()
            if not detalles or len(reservas) != len(detalles):
                raise ErrorAPI(500, 'ERROR_INTERNO', 'No se pudo completar la solicitud.')
            for reserva in reservas:
                conn.execute("UPDATE salvabolsa.reservas SET estado='ADJUDICADA' WHERE id=%s", (reserva['id'],))
                auditar(conn, 'reservas', reserva['id'], 'RETENIDA', 'ADJUDICADA')
            efecto = 'PEDIDO_CONFIRMADO'
        elif pedido['estado'] == 'ANULADO':
            consolidado = (instante < pedido['limite_retiro_at'] and
                          tomar_todas(conn, pedido, detalles, bolsas, instante))
            efecto = 'PAGO_TARDIO_CONSOLIDADO' if consolidado else 'PAGO_TARDIO_REEMBOLSO_TOTAL'
            if not consolidado:
                motivo = 'PAGO_TARDIO'
        else:
            raise ErrorAPI(500, 'ERROR_INTERNO', 'No se pudo completar la solicitud.')
    conn.execute("""UPDATE salvabolsa.pagos SET estado='APROBADO',aplicado=%s,
        aprobado_at=%s,transaccion_externa_id=%s WHERE id=%s""",
        (not bool(otro), instante, datos.transaccionId, pago['id']))
    auditar(conn, 'pagos', pago['id'], pago['estado'], 'APROBADO')
    movimientos.registrar(conn, hecho=f"pago:{pago['id']}", comercio_id=pedido['comercio_id'],
        pago_id=pago['id'], monto=pago['monto_clp'], origen='EXTERNO', destino='EN_CUSTODIA')
    if not otro:
        nuevo = 'CANCELADO_REEMBOLSO' if motivo else 'CONFIRMADO'
        estados.cambiar_pedido(conn, pedido, instante, nuevo, actor_tipo='PASARELA')
        pedido['estado'] = nuevo
    if motivo:
        reembolsos.crear(conn, pago, pago['monto_clp'], motivo)
        if motivo == 'PAGO_TARDIO':
            fila = conn.execute("""INSERT INTO salvabolsa.notificaciones
                (usuario_id,pedido_id,tipo,deduplicacion,programada_at)
                VALUES (%s,%s,'PAGO_TARDIO_REEMBOLSO_TOTAL',%s,%s)
                ON CONFLICT (deduplicacion) DO NOTHING RETURNING id""",
                (pedido['vecino_id'], pedido['id'], f"pago-tardio:{pago['id']}", instante)).fetchone()
            if fila:
                auditar(conn, 'notificaciones', fila['id'], None, 'PENDIENTE')
    else:
        credenciales.emitir(conn, pedido, instante, actor_tipo='PASARELA')
        notificar(conn, pedido, instante)
    return efecto


def procesar(datos):
    with psycopg.connect(row_factory=dict_row) as conn:
        # Solo una constante interna; el timeout aborta el evento para su reintento.
        conn.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
        pedido, pago, detalles, bolsas, instante = bloquear(conn, datos)
        reembolso = None
        if datos.tipo.startswith('REEMBOLSO_'):
            operacion = conn.execute("""SELECT o.* FROM salvabolsa.operaciones_pasarela o
                JOIN salvabolsa.reembolsos r ON r.id=o.reembolso_id
                WHERE o.proveedor=%s AND o.referencia_externa=%s AND r.pago_id=%s""",
                (pago['proveedor'], datos.reembolsoId, pago['id'])).fetchone()
            if operacion is None:
                raise desconocido()
            reembolso = conn.execute('SELECT * FROM salvabolsa.reembolsos WHERE id=%s FOR UPDATE',
                                      (operacion['reembolso_id'],)).fetchone()
            operacion = conn.execute('SELECT * FROM salvabolsa.operaciones_pasarela WHERE id=%s FOR UPDATE',
                                     (operacion['id'],)).fetchone()
        else:
            operacion = conn.execute('SELECT * FROM salvabolsa.operaciones_pasarela WHERE pago_id=%s FOR UPDATE',
                                     (pago['id'],)).fetchone()
        esperado = (reembolso or pago)['monto_clp']
        if datos.monto != esperado or datos.moneda != 'CLP':
            raise ErrorAPI(422, 'VALIDACION_ESQUEMA', 'Monto o moneda del evento no coinciden.')
        evento = conn.execute("""INSERT INTO salvabolsa.eventos_pasarela
            (operacion_id,proveedor,evento_externo_id,referencia_externa,tipo,
             firma_verificada,payload_minimizado,recibido_at)
            VALUES (%s,%s,%s,%s,%s,true,%s,%s)
            ON CONFLICT (proveedor,evento_externo_id) DO NOTHING RETURNING id""",
            (operacion['id'] if operacion else None, pago['proveedor'], datos.eventId,
             datos.reembolsoId if reembolso else datos.sesionPagoId, datos.tipo,
             Jsonb(dict(tipo=datos.tipo, monto=datos.monto, sesionPagoId=datos.sesionPagoId,
                        numeroPedido=datos.numeroPedido)), instante)).fetchone()
        efecto = 'SIN_EFECTO'
        if evento:
            auditar(conn, 'eventos_pasarela', evento['id'], None, 'RECIBIDO')
            if reembolso:
                efecto = reembolsos.evento(conn, reembolso, operacion, pedido, datos.tipo, instante)
            elif datos.tipo == 'PAGO_APROBADO':
                efecto = aprobar(conn, datos, pedido, pago, detalles, bolsas, instante)
                if operacion and operacion['estado'] != 'CONFIRMADA':
                    conn.execute("UPDATE salvabolsa.operaciones_pasarela SET estado='CONFIRMADA' WHERE id=%s",
                                 (operacion['id'],))
                    auditar(conn, 'operaciones_pasarela', operacion['id'], operacion['estado'], 'CONFIRMADA')
            elif pago['estado'] != 'APROBADO':
                nuevo = None
                if datos.tipo == 'PAGO_RECHAZADO':
                    nuevo = 'RECHAZADO'
                    if pedido['estado'] == 'EN_CARRITO' and instante < pedido['vence_retencion_at']:
                        efecto = 'PAGO_RECHAZADO_REINTENTO_PERMITIDO'
                elif pago['estado'] in ('CREADO', 'PENDIENTE'):
                    nuevo, efecto = 'VENCIDO', 'SESION_VENCIDA_REGISTRADA'
                if nuevo and nuevo != pago['estado']:
                    conn.execute('UPDATE salvabolsa.pagos SET estado=%s WHERE id=%s', (nuevo, pago['id']))
                    auditar(conn, 'pagos', pago['id'], pago['estado'], nuevo)
            conn.execute("UPDATE salvabolsa.eventos_pasarela SET estado='PROCESADO',procesado_at=%s WHERE id=%s",
                         (instante, evento['id']))
            auditar(conn, 'eventos_pasarela', evento['id'], 'RECIBIDO', 'PROCESADO')
        return dict(eventId=datos.eventId, resultado='PROCESADO' if evento else 'DUPLICADO_IGNORADO',
                    efecto=efecto, pedidoId=str(pedido['id']), estadoPedido=ESTADO_API[pedido['estado']],
                    procesadoEn=instante.isoformat())
