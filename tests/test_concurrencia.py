"""RNF-20: carga acotada y carreras entre pagos y vencimientos."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import os
from pathlib import Path
import subprocess
import sys
from threading import Barrier
from time import monotonic
from uuid import uuid4

import pytest

from app.servicios import reloj
from test_carrito import AHORA, agregar, filas, pg
from test_credenciales import claves
from test_eventos_pago import CUERPO, SECRETO, enviar
from test_flujo_completo import SCHEDULER, comprobar_dinero
from test_pagos import pagar


@pytest.mark.parametrize('intentos,limite_segundos', [(1000, 115)], ids=['RNF20-1000-max120s'])
def test_mil_intentos(request, intentos, limite_segundos):
    if os.getenv('SALVA_TEST_POSTGRES') != '1':
        pytest.skip('Requiere SALVA_TEST_POSTGRES=1 y PostgreSQL desechable')
    if os.getenv('SALVA_T18_CARGA_HIJO') != '1':
        # Un proceso supervisor impone un límite real también en Windows, sin
        # pytest-timeout ni hilos bloqueados que retengan el proceso de pytest.
        entorno = os.environ | {'SALVA_T18_CARGA_HIJO': '1'}
        try:
            resultado = subprocess.run([sys.executable, '-m', 'pytest',
                str(Path(__file__).resolve()), '-k', 'test_mil_intentos', '-q',
                '-p', 'no:cacheprovider', '--tb=short'], env=entorno,
                capture_output=True, text=True, timeout=limite_segundos)
        except subprocess.TimeoutExpired:
            pytest.fail('RNF-20 excedió 115 segundos; proceso terminado. Revisar la base desechable.')
        assert resultado.returncode == 0, resultado.stdout + resultado.stderr
        return
    datos = request.getfixturevalue('pg')
    firmar = request.getfixturevalue('firmar')
    publicacion = datos['publicar'](2)
    # Dos bolsas evitan que un vecino alcance el máximo de tres retenciones:
    # todos los perdedores deben obtener STOCK_AGOTADO, no el límite personal.
    headers = [firmar(datos['nuevo_vecino'](), rol='VECINO') for _ in range(20)]
    inicio = monotonic()
    with ThreadPoolExecutor(max_workers=20) as pool:
        respuestas = list(pool.map(lambda i: agregar(datos, publicacion, headers=headers[i % 20]), range(intentos)))
    assert monotonic() - inicio < limite_segundos
    assert len(respuestas) == intentos
    assert sum(r.status_code == 201 for r in respuestas) == 2
    assert all(r.status_code == 201 or (r.status_code == 409 and r.json()['code'] == 'STOCK_AGOTADO')
               for r in respuestas)
    reservas = filas(datos, "SELECT bolsa_id,detalle_id,estado FROM salvabolsa.reservas")
    assert len(reservas) == len({r['bolsa_id'] for r in reservas}) == len({r['detalle_id'] for r in reservas}) == 2
    assert {r['estado'] for r in reservas} == {'RETENIDA'}
    assert filas(datos, "SELECT count(*) AS n FROM salvabolsa.bolsas WHERE estado='RESERVADA'")[0]['n'] == 2
    assert not filas(datos, """SELECT p.vecino_id FROM salvabolsa.reservas r
        JOIN salvabolsa.detalles_pedido d ON d.id=r.detalle_id JOIN salvabolsa.pedidos p ON p.id=d.pedido_id
        WHERE r.estado='RETENIDA' GROUP BY p.vecino_id HAVING count(*) > 3""")


@pytest.mark.parametrize('segundos', [599, 600, 7200])
def test_pagos_aprobaciones_y_vencimientos(pg, claves, monkeypatch, segundos):
    monkeypatch.setenv('SALVABOLSA_SCHEDULER_KEY', SCHEDULER)
    monkeypatch.setenv('SALVABOLSA_PASARELA_SECRETO', SECRETO)
    monkeypatch.setenv('SALVABOLSA_PASARELA', 'simulador')
    # Cada pedido del vecino debe corresponder a su propia publicación y pago.
    preparados = []
    for _ in range(3):
        local = pg['nuevo_comercio']()
        publicacion = pg['publicar'](1, local=local)
        res = agregar(pg, publicacion)
        assert res.status_code == 201
        pedido = next(p for p in res.json()['pedidos']
                      if any(i['publicacionId'] == str(publicacion) for i in p['items']))
        sesion = pagar(pg, pedido['pedidoId'])
        assert sesion.status_code == 201
        evento = CUERPO | dict(eventId=str(uuid4()), sesionPagoId=sesion.json()['sesionPagoId'],
                              numeroPedido=pedido['numeroPedido'], monto=sesion.json()['monto'],
                              transaccionId=str(uuid4()))
        preparados.append((pedido, evento, publicacion))
    assert len({p['pedidoId'] for p, _, _ in preparados}) == 3
    assert len({e['sesionPagoId'] for _, e, _ in preparados}) == 3
    assert len({e['eventId'] for _, e, _ in preparados}) == 3
    monkeypatch.setattr(reloj, 'ahora', lambda conn: AHORA + timedelta(seconds=segundos))
    barrera = Barrier(9)

    def ejecutar(accion):
        barrera.wait(timeout=10)
        return accion()

    acciones = []
    for pedido, evento, _ in preparados:
        acciones.extend([
            lambda p=pedido: pagar(pg, p['pedidoId']),
            lambda e=evento: enviar(pg['cliente'], e),
            lambda: pg['cliente'].post('/api/v1/internal/procesos/retenciones/liberar',
                                      headers={'X-Scheduler-Key': SCHEDULER}),
        ])
    with ThreadPoolExecutor(max_workers=9) as pool:
        futuros = [pool.submit(ejecutar, accion) for accion in acciones]
        respuestas = [f.result(timeout=45) for f in futuros]
    for i in range(0, len(respuestas), 3):
        assert respuestas[i].status_code in ({201, 409} if segundos == 599 else {409})
        assert respuestas[i + 1].status_code == respuestas[i + 2].status_code == 200
    comprobar_dinero(pg)
    for pedido, _, _ in preparados:
        estados = filas(pg, '''SELECT p.estado AS pedido,r.estado AS reserva,b.estado AS bolsa
            FROM salvabolsa.pedidos p JOIN salvabolsa.detalles_pedido d ON d.pedido_id=p.id
            JOIN salvabolsa.reservas r ON r.detalle_id=d.id JOIN salvabolsa.bolsas b ON b.id=r.bolsa_id
            WHERE p.id=%s''', (pedido['pedidoId'],))
        assert estados
        if segundos < 7200:
            assert {r['pedido'] for r in estados} == {'CONFIRMADO'}
            assert {r['bolsa'] for r in estados} == {'RESERVADA'}
            assert sum(r['reserva'] == 'ADJUDICADA' for r in estados) == 1
            assert {r['reserva'] for r in estados} <= {'VENCIDA', 'ADJUDICADA'}
        else:
            assert [(r['pedido'], r['reserva'], r['bolsa']) for r in estados] == [
                ('CANCELADO_REEMBOLSO', 'VENCIDA', 'EXPIRADA')]
    assert len(filas(pg, 'SELECT id FROM salvabolsa.reembolsos')) == (3 if segundos == 7200 else 0)
