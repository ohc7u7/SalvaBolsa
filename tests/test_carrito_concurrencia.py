from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from test_carrito import BASE, agregar, filas, pg


def simultaneas(acciones):
    barrera = Barrier(len(acciones))
    def ejecutar(accion):
        barrera.wait(timeout=15)
        return accion()
    with ThreadPoolExecutor(max_workers=len(acciones)) as pool:
        futuros = [pool.submit(ejecutar, a) for a in acciones]
        return [f.result(timeout=40) for f in futuros]


def test_50_vecinos_una_bolsa(pg, firmar):
    pub = pg['publicar'](1)
    cabeceras = [firmar(pg['nuevo_vecino'](), rol='VECINO') for _ in range(50)]
    respuestas = simultaneas([lambda h=h: agregar(pg,pub,headers=h) for h in cabeceras])
    assert sum(r.status_code == 201 for r in respuestas) == 1
    fallos = [r for r in respuestas if r.status_code != 201]
    assert len(fallos) == 49
    assert all(r.status_code == 409 and r.json()['code'] == 'STOCK_AGOTADO' for r in fallos)
    assert len(filas(pg,'SELECT id FROM salvabolsa.pedidos')) == 1
    assert len(filas(pg,'SELECT id FROM salvabolsa.reservas')) == 1


def test_cuatro_hilos_mismo_vecino(pg):
    pub = pg['publicar'](4)
    respuestas = simultaneas([lambda: agregar(pg,pub) for _ in range(4)])
    assert sorted(r.status_code for r in respuestas) == [201,201,201,422]
    assert next(r for r in respuestas if r.status_code == 422).json()['code'] == 'LIMITE_RETENCIONES_ALCANZADO'
    assert len(filas(pg,"SELECT id FROM salvabolsa.reservas WHERE estado='RETENIDA'")) == 3
    assert len(filas(pg,'SELECT id FROM salvabolsa.pedidos')) == 1


def test_misma_clave_y_cuerpo_distinto(pg):
    pub, clave = pg['publicar'](), uuid4()
    respuestas = simultaneas([lambda: agregar(pg,pub,clave=clave)]*2)
    assert [r.status_code for r in respuestas] == [201,201]
    assert respuestas[0].json() == respuestas[1].json()
    assert sorted(r.headers.get('X-Idempotency-Replayed','false') for r in respuestas) == ['false','true']
    assert len(filas(pg,'SELECT id FROM salvabolsa.reservas')) == 1
    conflicto = agregar(pg,pub,2,clave)
    assert conflicto.status_code == 409 and conflicto.json()['code'] == 'IDEMPOTENCY_KEY_REUTILIZADA'
    assert conflicto.json()['details'][0]['campo'] == 'X-Idempotency-Key'


def test_agregar_y_vaciar_sin_huerfanas(pg):
    pub = pg['publicar'](3)
    assert agregar(pg,pub).status_code == 201
    respuestas = simultaneas([lambda: agregar(pg,pub),
        lambda: pg['cliente'].delete(BASE,headers=pg['headers'])])
    assert [r.status_code for r in respuestas] == [201,204]
    assert filas(pg,"""SELECT b.id FROM salvabolsa.bolsas b
        WHERE (b.estado='RESERVADA') <> EXISTS (
            SELECT 1 FROM salvabolsa.reservas r JOIN salvabolsa.detalles_pedido d ON d.id=r.detalle_id
            JOIN salvabolsa.pedidos p ON p.id=d.pedido_id
            WHERE r.bolsa_id=b.id AND r.estado='RETENIDA' AND p.estado='EN_CARRITO'
              AND d.quitado_at IS NULL)""") == []


def test_bolsas_bloqueadas_se_omiten(pg):
    pub = pg['publicar'](2)
    with pg['conectar']() as conn:
        conn.execute('SELECT id FROM salvabolsa.bolsas WHERE publicacion_id=%s ORDER BY id LIMIT 1 FOR UPDATE',(pub,)).fetchone()
        with ThreadPoolExecutor(max_workers=1) as pool:
            respuesta = pool.submit(agregar,pg,pub,2).result(timeout=5)
        assert respuesta.status_code == 409 and respuesta.json()['code'] == 'STOCK_AGOTADO'
    assert filas(pg,'SELECT estado FROM salvabolsa.bolsas') == [{'estado':'DISPONIBLE'}]*2
    assert filas(pg,'SELECT id FROM salvabolsa.pedidos') == []
