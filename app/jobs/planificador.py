"""Ejecutar con python -m app.jobs.planificador."""
import logging
import signal
import threading
import time

import psycopg
from psycopg.rows import dict_row

from app.servicios import liquidacion, reembolsos, retiros_fondos, vencimientos

logger = logging.getLogger(__name__)
INTERVALO = 10
BLOQUEO = 1396852051
TAREAS = [vencimientos.liberar_retenciones, vencimientos.expirar_bolsas,
          liquidacion.liquidar_no_retiro, reembolsos.enviar_pendientes, retiros_fondos.enviar_pendientes]


class Parada(Exception):
    pass


class BloqueoPerdido(Exception):
    pass


def ejecutar(*, detener=None, esperar=None, reloj=time.monotonic, tareas=None, conectar=None):
    detener = detener if detener is not None else threading.Event()
    esperar = esperar if esperar is not None else detener.wait
    tareas = TAREAS if tareas is None else tareas
    conectar = psycopg.connect if conectar is None else conectar
    while not detener.is_set():
        try:
            # Autocommit evita una transacción abierta; el lock es de sesión.
            with conectar(row_factory=dict_row, autocommit=True) as conn:
                activo = False

                def verificar():
                    if detener.is_set():
                        raise Parada()
                    try:
                        conn.execute('SELECT 1').fetchone()
                    except Exception:
                        raise BloqueoPerdido() from None

                while not detener.is_set():
                    inicio = reloj()
                    if not activo:
                        activo = conn.execute('SELECT pg_try_advisory_lock(%s) AS activo',
                                              (BLOQUEO,)).fetchone()['activo']
                    if activo:
                        for tarea in tareas:
                            verificar()
                            try:
                                tarea(verificar=verificar)
                            except (BloqueoPerdido, Parada):
                                raise
                            except Exception:
                                logger.error('Falló una tarea del planificador.')
                    esperar(max(0, INTERVALO - (reloj() - inicio)))
        except Parada:
            break
        except Exception:
            logger.error('Conexión del planificador interrumpida.')
            esperar(INTERVALO)
        # Cerrar la conexión libera el bloqueo, incluso ante errores o parada.


def main():
    detener = threading.Event()
    anteriores = {}
    def parar(signum, frame):
        detener.set()
    try:
        for senal in (signal.SIGINT, signal.SIGTERM):
            anteriores[senal] = signal.signal(senal, parar)
        ejecutar(detener=detener)
    finally:
        for senal, anterior in anteriores.items():
            signal.signal(senal, anterior)


if __name__ == '__main__':
    main()
