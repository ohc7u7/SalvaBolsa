"""Procesos idempotentes por estado, con transacciones cortas por unidad."""
import logging
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from . import estados, reloj

logger = logging.getLogger(__name__)
LIMITE_LOTE = 100


def liberar_retenciones(*, limite=LIMITE_LOTE, verificar=None):
    if limite < 1:
        raise ValueError('El lote debe ser positivo.')
    with psycopg.connect(row_factory=dict_row) as conn:
        instante = reloj.ahora(conn)
    resultado = dict(ejecutadoEn=instante, pedidosAnulados=[],
                     bolsasLiberadasDisponibles=0, bolsasLiberadasExpiradas=0,
                     omitidosPorPagoConfirmado=0)
    ultimo = UUID(int=0)
    while True:
        if verificar:
            verificar()
        with psycopg.connect(row_factory=dict_row) as conn:
            candidatos = conn.execute("""SELECT id, vecino_id FROM salvabolsa.pedidos
                WHERE estado='EN_CARRITO' AND vence_retencion_at<=%s AND id>%s
                ORDER BY id LIMIT %s""", (instante, ultimo, limite)).fetchall()
        if not candidatos:
            return resultado
        for candidato in candidatos:
            ultimo = candidato['id']
            if verificar:
                verificar()
            try:
                conteos = None
                omitido = False
                with psycopg.connect(row_factory=dict_row) as conn:
                    vecino = conn.execute("""SELECT id FROM salvabolsa.vecinos
                        WHERE id=%s FOR UPDATE SKIP LOCKED""",
                        (candidato['vecino_id'],)).fetchone()
                    if vecino is None:
                        continue
                    pedido = conn.execute("""SELECT * FROM salvabolsa.pedidos
                        WHERE id=%s FOR UPDATE SKIP LOCKED""", (ultimo,)).fetchone()
                    if pedido is None:
                        continue
                    pagado = conn.execute("""SELECT id FROM salvabolsa.pagos
                        WHERE pedido_id=%s AND estado='APROBADO' LIMIT 1""",
                        (ultimo,)).fetchone()
                    if pagado or pedido['estado'] == 'CONFIRMADO':
                        omitido = True
                    elif pedido['estado'] == 'EN_CARRITO':
                        ahora = reloj.ahora(conn)
                        if pedido['vence_retencion_at'] <= ahora:
                            conteos = estados.liberar_pedido(conn, pedido, ahora, vencido=True)
                # Contar solamente después del commit.
                if omitido:
                    resultado['omitidosPorPagoConfirmado'] += 1
                if conteos:
                    resultado['pedidosAnulados'].append(ultimo)
                    resultado['bolsasLiberadasDisponibles'] += conteos['disponibles']
                    resultado['bolsasLiberadasExpiradas'] += conteos['expiradas']
            except Exception:
                logger.error('%s', ultimo)


def expirar_bolsas(*, limite=LIMITE_LOTE, verificar=None):
    if limite < 1:
        raise ValueError('El lote debe ser positivo.')
    with psycopg.connect(row_factory=dict_row) as conn:
        instante = reloj.ahora(conn)
    publicaciones = set()
    cantidad = 0
    while True:
        if verificar:
            verificar()
        with psycopg.connect(row_factory=dict_row) as conn:
            bolsas = conn.execute("""SELECT b.id, b.publicacion_id FROM salvabolsa.bolsas b
                JOIN salvabolsa.publicaciones p ON p.id=b.publicacion_id
                WHERE b.estado='DISPONIBLE' AND p.fin_at<=%s
                ORDER BY b.id LIMIT %s FOR UPDATE OF b SKIP LOCKED""",
                (instante, limite)).fetchall()
            for bolsa in bolsas:
                conn.execute("UPDATE salvabolsa.bolsas SET estado='EXPIRADA' WHERE id=%s",
                             (bolsa['id'],))
                estados.auditar(conn, 'bolsas', bolsa['id'], 'DISPONIBLE', 'EXPIRADA')
        cantidad += len(bolsas)
        publicaciones.update(b['publicacion_id'] for b in bolsas)
        if not bolsas:
            return dict(ejecutadoEn=instante, publicacionesProcesadas=len(publicaciones),
                        bolsasExpiradas=cantidad)
