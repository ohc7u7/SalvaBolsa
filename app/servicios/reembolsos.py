"""Reembolsos persistidos antes de comunicarse con la pasarela."""
from datetime import timedelta
import logging

import psycopg
from psycopg.rows import dict_row

from app.integraciones import pasarela
from . import estados, idempotencia, movimientos, reloj

logger = logging.getLogger(__name__)


def auditar(conn, tabla, identificador, anterior, nuevo):
    estados.auditar(conn, tabla, identificador, anterior, nuevo, actor_tipo='PASARELA')


def crear(conn, pago, monto, motivo, liquidacion_id=None):
    if type(monto) is not int or not 0 < monto <= pago['monto_clp']:
        raise ValueError('Monto de reembolso inválido.')
    instante = reloj.ahora(conn)
    clave = idempotencia.clave_por_hecho(f"reembolso:{pago['id']}")
    fila = conn.execute("""INSERT INTO salvabolsa.reembolsos
        (pago_id,monto_clp,motivo,liquidacion_id,idempotencia,creado_at)
        VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (pago_id) DO NOTHING RETURNING *""",
        (pago['id'], monto, motivo, liquidacion_id, clave, instante)).fetchone()
    if fila is None:
        return conn.execute('SELECT * FROM salvabolsa.reembolsos WHERE pago_id=%s',
                            (pago['id'],)).fetchone()
    auditar(conn, 'reembolsos', fila['id'], None, 'PENDIENTE')
    operacion = conn.execute("""INSERT INTO salvabolsa.operaciones_pasarela
        (tipo,reembolso_id,idempotencia,proveedor,creada_at,reintentar_hasta,proximo_intento_at)
        VALUES ('REEMBOLSO',%s,%s,%s,%s,%s,%s) RETURNING *""",
        (fila['id'], clave, pago['proveedor'], instante, instante + timedelta(hours=24), instante)).fetchone()
    auditar(conn, 'operaciones_pasarela', operacion['id'], None, 'PENDIENTE')
    return fila


def cambiar(conn, reembolso, operacion, instante, estado, estado_operacion, proximo=None):
    if reembolso['estado'] != estado:
        conn.execute("""UPDATE salvabolsa.reembolsos SET estado=%s,
            confirmado_at=CASE WHEN %s='CONFIRMADO' THEN %s ELSE confirmado_at END WHERE id=%s""",
            (estado, estado, instante, reembolso['id']))
        auditar(conn, 'reembolsos', reembolso['id'], reembolso['estado'], estado)
    conn.execute('UPDATE salvabolsa.operaciones_pasarela SET estado=%s,proximo_intento_at=%s WHERE id=%s',
        (estado_operacion, proximo, operacion['id']))
    auditar(conn, 'operaciones_pasarela', operacion['id'], operacion['estado'], estado_operacion)


def fallar(conn, reembolso, operacion, instante):
    agotado = instante >= operacion['reintentar_hasta']
    cambiar(conn, reembolso, operacion, instante,
        'FALLIDO' if agotado else 'REINTENTANDO', 'FALLIDA' if agotado else 'REINTENTANDO',
        None if agotado else min(instante + timedelta(minutes=15), operacion['reintentar_hasta']))
    return 'SIN_EFECTO' if agotado else 'REEMBOLSO_REINTENTO_PROGRAMADO'


def evento(conn, reembolso, operacion, pedido, tipo, instante):
    if reembolso['estado'] == 'CONFIRMADO':
        return 'SIN_EFECTO'
    if tipo == 'REEMBOLSO_FALLIDO':
        return fallar(conn, reembolso, operacion, instante)
    cambiar(conn, reembolso, operacion, instante, 'CONFIRMADO', 'CONFIRMADA')
    movimientos.registrar(conn, hecho=f"reembolso:{reembolso['id']}",
        comercio_id=pedido['comercio_id'], pago_id=reembolso['pago_id'],
        reembolso_id=reembolso['id'], liquidacion_id=reembolso['liquidacion_id'],
        monto=reembolso['monto_clp'], origen='EN_CUSTODIA', destino='REEMBOLSADO')
    return 'REEMBOLSO_CONFIRMADO'


def bloquear(conn, identificador):
    # Localizar sin bloqueos; todos los caminos comparten el orden del webhook.
    referencia = conn.execute("""SELECT p.vecino_id,p.id AS pedido_id,r.pago_id
        FROM salvabolsa.reembolsos r JOIN salvabolsa.pagos pa ON pa.id=r.pago_id
        JOIN salvabolsa.pedidos p ON p.id=pa.pedido_id WHERE r.id=%s""", (identificador,)).fetchone()
    conn.execute('SELECT id FROM salvabolsa.vecinos WHERE id=%s FOR UPDATE', (referencia['vecino_id'],))
    conn.execute('SELECT id FROM salvabolsa.pedidos WHERE id=%s FOR UPDATE', (referencia['pedido_id'],))
    conn.execute('SELECT id FROM salvabolsa.pagos WHERE id=%s FOR UPDATE', (referencia['pago_id'],))
    reembolso = conn.execute('SELECT * FROM salvabolsa.reembolsos WHERE id=%s FOR UPDATE',
                             (identificador,)).fetchone()
    operacion = conn.execute('SELECT * FROM salvabolsa.operaciones_pasarela WHERE reembolso_id=%s FOR UPDATE',
                             (identificador,)).fetchone()
    return reembolso, operacion


def preparar(identificador):
    with psycopg.connect(row_factory=dict_row) as conn:
        reembolso, operacion = bloquear(conn, identificador)
        instante = reloj.ahora(conn)
        if (operacion['estado'] not in ('PENDIENTE', 'REINTENTANDO', 'ENVIADA')
                or operacion['proximo_intento_at'] is None
                or operacion['proximo_intento_at'] > instante):
            return None
        if instante >= operacion['reintentar_hasta']:
            fallar(conn, reembolso, operacion, instante)
            return None
        # Arrendamiento recuperable si el proceso cae durante la llamada externa.
        conn.execute('UPDATE salvabolsa.operaciones_pasarela SET proximo_intento_at=%s WHERE id=%s',
                     (min(instante + timedelta(minutes=15), operacion['reintentar_hasta']), operacion['id']))
        intento = conn.execute("""INSERT INTO salvabolsa.intentos_pasarela(operacion_id,numero,iniciado_at)
            SELECT %s,coalesce(max(numero),0)+1,%s FROM salvabolsa.intentos_pasarela
            WHERE operacion_id=%s RETURNING id""", (operacion['id'], instante, operacion['id'])).fetchone()['id']
        auditar(conn, 'intentos_pasarela', intento, None, 'EN_CURSO')
        eventos = conn.execute('SELECT count(*) AS n FROM salvabolsa.eventos_pasarela WHERE operacion_id=%s',
                               (operacion['id'],)).fetchone()['n']
        return reembolso, intento, eventos


def finalizar(identificador, intento, referencia, eventos_previos):
    with psycopg.connect(row_factory=dict_row) as conn:
        reembolso, operacion = bloquear(conn, identificador)
        instante = reloj.ahora(conn)
        resultado = 'ACEPTADA' if referencia else 'SIN_RESPUESTA'
        conn.execute('UPDATE salvabolsa.intentos_pasarela SET resultado=%s,terminado_at=%s WHERE id=%s',
                     (resultado, instante, intento))
        auditar(conn, 'intentos_pasarela', intento, 'EN_CURSO', resultado)
        if referencia:
            conn.execute('UPDATE salvabolsa.operaciones_pasarela SET referencia_externa=%s WHERE id=%s',
                         (referencia, operacion['id']))
        if reembolso['estado'] == 'CONFIRMADO':
            return
        # Un evento o un intento posterior prevalece sobre esta respuesta tardía.
        ultimo = conn.execute("""SELECT id FROM salvabolsa.intentos_pasarela
            WHERE operacion_id=%s ORDER BY numero DESC LIMIT 1""", (operacion['id'],)).fetchone()
        eventos = conn.execute('SELECT count(*) AS n FROM salvabolsa.eventos_pasarela WHERE operacion_id=%s',
                               (operacion['id'],)).fetchone()['n']
        if ultimo['id'] != intento or eventos != eventos_previos or operacion['estado'] == 'FALLIDA':
            return
        if referencia:
            cambiar(conn, reembolso, operacion, instante, 'ENVIADO', 'ENVIADA',
                    min(instante + timedelta(minutes=15), operacion['reintentar_hasta']))
        else:
            fallar(conn, reembolso, operacion, instante)


def enviar_uno(identificador):
    # Lock de sesión: protege incluso una llamada externa que excede el arrendamiento.
    # No mantiene una transacción ni locks de filas durante la comunicación.
    # Al morir el proceso se libera; preparar conserva el plazo y la clave externa.
    with psycopg.connect(row_factory=dict_row, autocommit=True) as guardia:
        adquirido = guardia.execute("""SELECT pg_try_advisory_lock(
            hashtextextended(%s, 0)) AS adquirido""", (f'envio-reembolso:{identificador}',)).fetchone()['adquirido']
        if not adquirido:
            return False
        preparado = preparar(identificador)
        if preparado is None:
            return False
        reembolso, intento, eventos = preparado
        referencia = None
        try:
            referencia = pasarela.reembolsar(pago_id=reembolso['pago_id'],
                idempotencia=reembolso['idempotencia'], monto=reembolso['monto_clp'])
        except pasarela.ErrorPasarela:
            pass
        finalizar(reembolso['id'], intento, referencia, eventos)
        return True


def enviar_pendientes(limite=100, *, verificar=None):
    if type(limite) is not int or limite < 1:
        raise ValueError('Límite inválido.')
    with psycopg.connect(row_factory=dict_row) as conn:
        candidatos = conn.execute("""SELECT reembolso_id FROM salvabolsa.operaciones_pasarela
            WHERE tipo='REEMBOLSO' AND estado IN ('PENDIENTE','REINTENTANDO','ENVIADA')
            AND proximo_intento_at<=%s ORDER BY proximo_intento_at,id LIMIT %s""",
            (reloj.ahora(conn), limite)).fetchall()
    enviados = 0
    for fila in candidatos:
        if verificar:
            verificar()
        try:
            enviados += int(enviar_uno(fila['reembolso_id']))
        except Exception:
            logger.error('No se pudo procesar un reembolso.')
    return enviados
