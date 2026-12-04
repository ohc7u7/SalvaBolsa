"""Eventos de transferencias al comercio: firmados, idempotentes y con efecto en una transacción."""
import logging

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from app.esquemas.finanzas import WebhookEventoTransferencia
from app.nucleo.errores import ErrorAPI
from app.repositorios import retiros_fondos as repo
from . import estados, reloj, retiros_fondos

LOCK_TIMEOUT = '5s'
logger = logging.getLogger(__name__)


def leer(cuerpo):
    try:
        return WebhookEventoTransferencia.model_validate_json(cuerpo)
    except ValidationError:
        raise ErrorAPI(400, 'VALIDACION_ESQUEMA', 'Forma del evento inválida.') from None


def auditar(conn, tabla, identificador, anterior, nuevo):
    estados.auditar(conn, tabla, identificador, anterior, nuevo, actor_tipo='PASARELA')


def registrar_evento(conn, datos, op, instante):
    """Devuelve el id del evento, o None si la pasarela ya lo había enviado."""
    return conn.execute("""INSERT INTO salvabolsa.eventos_pasarela
        (operacion_id,proveedor,evento_externo_id,referencia_externa,tipo,
         firma_verificada,payload_minimizado,recibido_at)
        VALUES (%s,%s,%s,%s,%s,true,%s,%s)
        ON CONFLICT (proveedor,evento_externo_id) DO NOTHING RETURNING id""",
        (op['id'], op['proveedor'], datos.eventId, datos.transferenciaId, datos.tipo,
         Jsonb(dict(tipo=datos.tipo, monto=datos.monto, referencia=str(datos.referencia),
                    transferenciaId=datos.transferenciaId, motivoFallo=datos.motivoFallo)), instante)).fetchone()


def fallida(conn, fila, op, instante):
    """RF-15 A3: reintentar cada 15 min hasta 24 h; al agotar el plazo, el monto vuelve al saldo."""
    if instante < op['reintentar_hasta']:
        retiros_fondos.cambiar_operacion(conn, op, 'REINTENTANDO', retiros_fondos.proximo_intento(op, instante),
                                         actor='PASARELA')
    else:
        retiros_fondos.revertir_transferencia(conn, fila, instante)


def procesar(datos):
    with psycopg.connect(row_factory=dict_row) as conn:
        # Solo una constante interna; el timeout aborta el evento para que la pasarela lo reintente.
        conn.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
        # Mismo orden de bloqueo que el planificador: comercio, transferencia, operación.
        fila, op = retiros_fondos.bloquear(conn, datos.referencia)
        # La referencia firmada identifica el retiro; transferenciaId puede cambiar entre reintentos.
        if op is None:
            raise ErrorAPI(404, 'RECURSO_NO_ENCONTRADO', 'Transferencia desconocida.')
        if datos.monto != fila['monto_clp']:
            raise ErrorAPI(422, 'VALIDACION_ESQUEMA', 'El monto del evento no coincide con el retiro.')
        instante = reloj.ahora(conn)
        evento = registrar_evento(conn, datos, op, instante)
        if evento:
            auditar(conn, 'eventos_pasarela', evento['id'], None, 'RECIBIDO')
            if datos.tipo == 'TRANSFERENCIA_COMPLETADA' and fila['estado'] == 'EN_TRANSFERENCIA':
                repo.guardar_referencia(conn, op['id'], datos.transferenciaId)
                retiros_fondos.confirmar_transferencia(conn, fila, instante)
            elif datos.tipo == 'TRANSFERENCIA_COMPLETADA' and fila['estado'] == 'FALLIDO_REVERTIDO':
                # El monto ya volvió al saldo: requiere conciliación manual con la pasarela.
                logger.error('Transferencia completada para un retiro ya revertido: %s', fila['id'])
            elif datos.tipo == 'TRANSFERENCIA_FALLIDA' and fila['estado'] == 'EN_TRANSFERENCIA':
                fallida(conn, fila, op, instante)
            conn.execute("UPDATE salvabolsa.eventos_pasarela SET estado='PROCESADO',procesado_at=%s WHERE id=%s",
                         (instante, evento['id']))
            auditar(conn, 'eventos_pasarela', evento['id'], 'RECIBIDO', 'PROCESADO')
        return dict(eventId=datos.eventId, resultado='PROCESADO' if evento else 'DUPLICADO_IGNORADO',
                    estadoRetiro=repo.obtener(conn, fila['id'])['estado'], procesadoEn=instante.isoformat())
