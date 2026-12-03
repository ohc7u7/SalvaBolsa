from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta
from decimal import Decimal
import os
from pathlib import Path
from threading import Barrier
from unittest.mock import MagicMock
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row
from psycopg import sql
import pytest
import yaml

from app.main import app
from app.servicios import publicaciones, reloj

BASE = '/api/v1/comercios/me/publicaciones'
AHORA = datetime(2026, 12, 3, 18, tzinfo=reloj.SANTIAGO)
CID, PID, UID, PUB = (uuid4() for _ in range(4))
BORRADOR = dict(plantillaId=str(PID), cantidad=4, valorMinimoGarantizado=9500, precioRemate=2990,
                ventanaInicio='2026-12-03T19:00:00-03:00', ventanaFin='2026-12-03T20:50:00-03:00')
POLITICA = dict(id=uuid4(), descuento_min_pct=Decimal('50'), tolerancia_min=15, comision_pct=Decimal('0'))


def fila():
    return dict(id=PUB, comercio_id=CID, plantilla_id=PID, nombre='Bolsa', categoria='Panadería y pastelería',
                precio_clp=2990, valor_minimo_clp=9500, cantidad_inicial=4, creada_at=AHORA,
                inicio_at=AHORA.replace(hour=19), fin_at=AHORA.replace(hour=20, minute=50),
                cierre_at=AHORA.replace(hour=21), limite_retiro_at=AHORA.replace(hour=21),
                total=4, disponible=4, reservada=0, retirada=0, expirada=0, despublicada=0)


@pytest.fixture
def simulada(monkeypatch, firmar):
    conn = MagicMock()
    conn.__enter__.return_value = conn
    plantilla = dict(id=PID, comercio_id=CID, categoria_id=uuid4(), nombre='Bolsa',
                     categoria='Panadería y pastelería', archivada_at=None,
                     contenido_posible='Pan', alergenos='["GLUTEN"]')
    estado = dict(plantilla=plantilla, publicacion=fila(), bolsas=[{'id': uuid4()} for _ in range(3)])

    def ejecutar(query, params=None):
        q = ' '.join(query.split())
        res = MagicMock()
        if 'FROM salvabolsa.plantillas_bolsa' in q:
            res.fetchone.return_value = estado['plantilla']
        elif 'FROM salvabolsa.comercios' in q:
            res.fetchone.return_value = dict(usuario_id=UID, cierre_habitual=time(21))
        elif 'FROM salvabolsa.politicas_negocio' in q:
            res.fetchone.return_value = POLITICA
        elif 'INSERT INTO salvabolsa.publicaciones' in q:
            res.fetchone.return_value = {'id': PUB}
        elif 'FROM salvabolsa.detalles_pedido' in q:
            res.fetchall.return_value = []
        elif 'WITH filtradas' in q:
            res.fetchall.return_value = [fila() | {'total_items': 1}]
        elif q.startswith('SELECT id FROM salvabolsa.bolsas'):
            res.fetchall.return_value = estado['bolsas']
        elif 'FROM salvabolsa.publicaciones' in q:
            res.fetchone.return_value = estado['publicacion']
        return res

    conn.execute.side_effect = ejecutar
    monkeypatch.setattr(psycopg, 'connect', lambda **kwargs: conn)
    monkeypatch.setattr(reloj, 'ahora', lambda conn: AHORA)
    return TestClient(app), firmar(UID, CID), conn, estado


@pytest.mark.parametrize('precio,status', [(4800, 422), (4750, 200), (2990, 200)])
def test_descuento_y_calculos(simulada, precio, status):
    cliente, headers, _, _ = simulada
    res = cliente.post(BASE + '/previsualizacion', headers=headers, json=BORRADOR | {'precioRemate': precio})
    assert res.status_code == status
    if status == 422:
        assert res.json()['code'] == 'DESCUENTO_INSUFICIENTE'
    else:
        assert res.json()['totalPotencial'] == 4 * precio
        assert res.json()['ventana']['limiteRetiro'] == '2026-12-03T21:00:00-03:00'
        assert res.json()['comisionPorcentaje'] == 0


@pytest.mark.parametrize('inicio,fin,codigo', [
    ('2026-12-03T19:00:00-03:00', '2026-12-03T21:00:00-03:00', None),
    ('2026-12-03T19:00:00-03:00', '2026-12-03T21:01:00-03:00', 'VENTANA_POSTERIOR_AL_CIERRE'),
    ('2026-12-03T17:00:00-03:00', '2026-12-03T18:00:00-03:00', 'VENTANA_INVALIDA'),
    ('2026-12-03T19:00:00-03:00', '2026-12-03T19:00:00-03:00', 'VENTANA_INVALIDA'),
    ('2026-12-04T19:00:00-03:00', '2026-12-04T20:00:00-03:00', 'VENTANA_INVALIDA'),
    ('2026-12-03T23:00:00-03:00', '2026-12-04T00:01:00-03:00', 'VENTANA_INVALIDA'),
    ('2026-12-03T02:00:00Z', '2026-12-03T23:00:00Z', 'VENTANA_INVALIDA'),
    ('2026-12-03T22:00:00Z', '2026-12-04T00:00:00Z', None),
])
@pytest.mark.parametrize('publicar', [False, True])
def test_ventanas(simulada, inicio, fin, codigo, publicar):
    cliente, headers, _, _ = simulada
    cuerpo = BORRADOR | dict(ventanaInicio=inicio, ventanaFin=fin)
    if publicar:
        cuerpo['declaracionSanitaria'] = True
    res = cliente.post(BASE + ('' if publicar else '/previsualizacion'), headers=headers, json=cuerpo)
    assert res.status_code == (422 if codigo else 201 if publicar else 200)
    if codigo:
        assert res.json()['code'] == codigo


@pytest.mark.parametrize('cambio', [{'cantidad': 0}, {'cantidad': True}, {'cantidad': '4'},
    {'cantidad': 1.0}, {'precioRemate': False}, {'valorMinimoGarantizado': '9500'},
    {'ventanaInicio': '2026-12-03T19:00:00'}, {'ventanaFin': 1796328000},
    {'ventanaFin': '1796328000'}, {'extra': 1}])
@pytest.mark.parametrize('publicar', [False, True])
def test_forma_antes_de_plantilla(simulada, cambio, publicar):
    cliente, headers, conn, estado = simulada
    estado['plantilla'] = None
    cuerpo = BORRADOR | cambio | ({'declaracionSanitaria': True} if publicar else {})
    res = cliente.post(BASE + ('' if publicar else '/previsualizacion'), headers=headers, json=cuerpo)
    assert res.status_code == 400 and res.json()['code'] == 'VALIDACION_ESQUEMA'
    conn.execute.assert_not_called()


@pytest.mark.parametrize('cambio', [
    {'cantidad': 2147483648},
    {'cantidad': 1, 'valorMinimoGarantizado': 9223372036854775808},
    {'cantidad': 1, 'precioRemate': 9223372036854775808},
    {'cantidad': 4, 'precioRemate': 2305843009213693952,
     'valorMinimoGarantizado': 9223372036854775807},
])
@pytest.mark.parametrize('publicar', [False, True])
def test_topes_publicacion(simulada, monkeypatch, cambio, publicar):
    cliente, headers, _, _ = simulada
    conectar = MagicMock(side_effect=AssertionError('No debe conectarse a PostgreSQL'))
    monkeypatch.setattr(psycopg, 'connect', conectar)
    cuerpo = BORRADOR | cambio | ({'declaracionSanitaria': True} if publicar else {})
    res = cliente.post(BASE + ('' if publicar else '/previsualizacion'), headers=headers, json=cuerpo)
    assert (res.status_code, res.json()['code']) == (400, 'VALIDACION_ESQUEMA')
    conectar.assert_not_called()


@pytest.mark.parametrize('metodo,ruta,cuerpo,params', [
    ('post', f'/{PUB}/despublicar', {'cantidad': 2147483648}, None),
    ('get', '', None, {'page': 2147483648}),
])
def test_topes_despublicar_listar(simulada, monkeypatch, metodo, ruta, cuerpo, params):
    cliente, headers, _, _ = simulada
    conectar = MagicMock(side_effect=AssertionError('No debe conectarse a PostgreSQL'))
    monkeypatch.setattr(psycopg, 'connect', conectar)
    res = cliente.request(metodo, BASE + ruta, headers=headers, json=cuerpo, params=params)
    assert (res.status_code, res.json()['code']) == (400, 'VALIDACION_ESQUEMA')
    conectar.assert_not_called()


@pytest.mark.parametrize('tipo,status,codigo', [('ausente', 404, 'RECURSO_NO_ENCONTRADO'),
    ('ajena', 403, 'RECURSO_AJENO'), ('archivada', 409, 'TRANSICION_NO_PERMITIDA')])
@pytest.mark.parametrize('publicar', [False, True])
def test_plantilla_antes_de_reglas(simulada, tipo, status, codigo, publicar):
    cliente, headers, _, estado = simulada
    if tipo == 'ausente':
        estado['plantilla'] = None
    elif tipo == 'ajena':
        estado['plantilla']['comercio_id'] = uuid4()
        estado['plantilla']['archivada_at'] = AHORA
    else:
        estado['plantilla']['archivada_at'] = AHORA
    cuerpo = BORRADOR | {'precioRemate': 4800} | ({'declaracionSanitaria': False} if publicar else {})
    res = cliente.post(BASE + ('' if publicar else '/previsualizacion'), headers=headers, json=cuerpo)
    assert (res.status_code, res.json()['code']) == (status, codigo)


@pytest.mark.parametrize('valor,status', [(False, 422), (None, 400), ('true', 400), (1, 400)])
def test_declaracion(simulada, valor, status):
    cliente, headers, _, _ = simulada
    res = cliente.post(BASE, headers=headers, json=BORRADOR | {'declaracionSanitaria': valor})
    assert res.status_code == status
    if status == 422:
        assert res.json()['code'] == 'DECLARACION_SANITARIA_REQUERIDA'
    assert cliente.post(BASE, headers=headers, json=BORRADOR).status_code == 400


RUTAS = [('post', '/previsualizacion', BORRADOR), ('post', '', BORRADOR | {'declaracionSanitaria': True}),
         ('get', '', None), ('get', '/' + str(PUB), None), ('post', '/' + str(PUB) + '/despublicar', {'cantidad': 4})]


@pytest.mark.parametrize('metodo,ruta,cuerpo', RUTAS)
def test_autorizacion(simulada, firmar, metodo, ruta, cuerpo):
    cliente, _, conn, _ = simulada
    for headers, status in [({}, 401), (firmar(uuid4(), rol='VECINO'), 403)]:
        res = cliente.request(metodo, BASE + ruta, headers=headers, json=cuerpo)
        assert res.status_code == status
    conn.execute.assert_not_called()


@pytest.mark.parametrize('ruta', ['', '/despublicar'])
@pytest.mark.parametrize('ajena', [False, True])
def test_detalle_despublicar_propiedad(simulada, ruta, ajena):
    cliente, headers, _, estado = simulada
    estado['publicacion'] = fila() | {'comercio_id': uuid4()} if ajena else None
    res = cliente.request('post' if ruta else 'get', BASE + '/' + str(PUB) + ruta, headers=headers,
                          json={'cantidad': 4} if ruta else None)
    assert res.status_code == (403 if ajena else 404)
    assert res.json()['code'] == ('RECURSO_AJENO' if ajena else 'RECURSO_NO_ENCONTRADO')


def test_respuestas_y_operation_ids(simulada):
    cliente, headers, _, _ = simulada
    contrato = yaml.safe_load(Path('docs/openapi.yaml').read_text(encoding='utf-8'))
    for metodo, ruta, cuerpo in RUTAS:
        res = cliente.request(metodo, BASE + ruta, headers=headers, json=cuerpo)
        assert res.status_code == (201 if metodo == 'post' and not ruta else 200), res.text
        path = (BASE + ruta).replace(str(PUB), '{publicacionId}')
        operacion = contrato['paths'][path.removeprefix('/api/v1')][metodo]
        assert app.openapi()['paths'][path][metodo]['operationId'] == operacion['operationId']
        esquema = operacion['responses'][str(res.status_code)]['content']['application/json']['schema']['$ref'].split('/')[-1]
        assert set(res.json()) == set(contrato['components']['schemas'][esquema]['properties'])
        if esquema == 'PublicacionComercio':
            assert res.json()['totalPotencial'] == 11960


@pytest.mark.parametrize('params', [{'page': -1}, {'page': '1.0'}, {'size': 0}, {'size': 101},
                                    {'size': 'true'}, {'fecha': 'ayer'}, {'extra': 'x'}])
def test_query_invalida(simulada, params):
    cliente, headers, conn, _ = simulada
    assert cliente.get(BASE, params=params, headers=headers).status_code == 400
    conn.execute.assert_not_called()


@pytest.mark.parametrize('sufijo,metodo', [('/invalido', 'get'), ('/invalido/despublicar', 'post')])
def test_uuid_invalido(simulada, sufijo, metodo):
    cliente, headers, conn, _ = simulada
    res = cliente.request(metodo, BASE + sufijo, headers=headers, json={'cantidad': 1} if metodo == 'post' else None)
    assert res.status_code == 400
    conn.execute.assert_not_called()


def test_listado_consultas_acotadas(simulada):
    cliente, headers, conn, _ = simulada
    res = cliente.get(BASE, headers=headers, params={'page': 2, 'size': 3, 'fecha': '2026-12-02'})
    assert res.status_code == 200
    assert conn.execute.call_count == 2
    assert conn.execute.call_args_list[0].args[1] == (CID, datetime(2026, 12, 2).date(), 3, 6)


def test_politica_decimal_y_tolerancia(simulada, monkeypatch):
    cliente, headers, _, _ = simulada
    monkeypatch.setitem(POLITICA, 'descuento_min_pct', Decimal('50.01'))
    monkeypatch.setitem(POLITICA, 'tolerancia_min', 5)
    monkeypatch.setitem(POLITICA, 'comision_pct', Decimal('7'))
    assert cliente.post(BASE + '/previsualizacion', headers=headers, json=BORRADOR | {'precioRemate': 4750}).status_code == 422
    res = cliente.post(BASE + '/previsualizacion', headers=headers, json=BORRADOR)
    assert res.status_code == 200
    assert res.json()['ventana']['limiteRetiro'] == '2026-12-03T20:55:00-03:00'
    assert res.json()['comisionPorcentaje'] == 7


@pytest.mark.parametrize('cantidad', [0, True, '3'])
def test_despublicar_forma(simulada, cantidad):
    cliente, headers, conn, _ = simulada
    assert cliente.post(f'{BASE}/{PUB}/despublicar', headers=headers, json={'cantidad': cantidad}).status_code == 400
    conn.execute.assert_not_called()


def test_despublicar_cero_y_limite(simulada):
    cliente, headers, _, estado = simulada
    ruta = f'{BASE}/{PUB}/despublicar'
    assert cliente.post(ruta, headers=headers, json={'cantidad': 4}).json()['cantidadDespublicada'] == 3
    estado['bolsas'] = []
    res = cliente.post(ruta, headers=headers, json={'cantidad': 4})
    assert res.status_code == 409
    assert res.json()['details'] == [{'campo': 'cantidad', 'motivo': '0 bolsas en estado DISPONIBLE', 'valor': '4'}]


@pytest.mark.parametrize('despublicar', [False, True])
def test_fallo_auditoria_sale_con_error(simulada, monkeypatch, despublicar):
    cliente, headers, conn, _ = simulada
    monkeypatch.setattr(publicaciones.auditoria, 'registrar', MagicMock(side_effect=RuntimeError('fallo')))
    with pytest.raises(RuntimeError):
        cliente.post(BASE + (f'/{PUB}/despublicar' if despublicar else ''), headers=headers,
                     json={'cantidad': 4} if despublicar else BORRADOR | {'declaracionSanitaria': True})
    assert conn.__exit__.call_args.args[0] is RuntimeError


@pytest.fixture
def postgres(monkeypatch, firmar):
    if os.getenv('SALVA_TEST_POSTGRES') != '1':
        pytest.skip('Requiere PostgreSQL: SALVA_TEST_POSTGRES=1')
    # Esquema exclusivo: permite commits concurrentes y conservar los triggers de inmutabilidad.
    esquema = 't9_' + uuid4().hex
    conectar_real = psycopg.connect
    class CursorPrueba(psycopg.Cursor):
        def execute(self, query, params=None, **kwargs):
            if isinstance(query, str):
                query = query.replace('salvabolsa.', esquema + '.')
            return super().execute(query, params, **kwargs)

    def conectar(**kwargs):
        return conectar_real(**(dict(row_factory=dict_row, cursor_factory=CursorPrueba,
                                    options='-c statement_timeout=10000') | kwargs))

    try:
        with conectar_real(autocommit=True) as conn:
            for archivo in ('db/SalvaBolsa_PostgreSQL.sql', 'migrations/001_fechas_plantillas.sql', 'migrations/002_idempotencia.sql'):
                conn.execute(Path(archivo).read_text(encoding='utf-8').replace('salvabolsa', esquema))
        with conectar() as conn:
            usuario = conn.execute("""INSERT INTO salvabolsa.usuarios(email,nombre,telefono,password_hash,rol,estado)
                VALUES (%s,'Comerciante','+56912345678','prueba','COMERCIO','ACTIVA') RETURNING id""",
                (f'{uuid4()}@example.invalid',)).fetchone()['id']
            comercio = conn.execute("""INSERT INTO salvabolsa.comercios
                (usuario_id,rut,credencial_comercial,nombre,direccion,comuna,telefono,latitud,longitud,
                 cierre_habitual,retiro_inicio_habitual,retiro_fin_habitual)
                VALUES (%s,%s,'prueba','Local T9','Prueba','Temuco','+56912345678',-38.7359,-72.5904,
                        '21:00','19:00','20:50') RETURNING id""", (usuario, uuid4().hex[:12])).fetchone()['id']
            plantilla = conn.execute("""INSERT INTO salvabolsa.plantillas_bolsa
                (comercio_id,categoria_id,nombre,contenido_posible,alergenos,valor_referencia_clp)
                SELECT %s,id,'Bolsa original','Pan','["GLUTEN"]',9500 FROM salvabolsa.categorias
                WHERE nombre='Panadería y pastelería' RETURNING id""", (comercio,)).fetchone()['id']
        monkeypatch.setattr(psycopg, 'connect', conectar)
        monkeypatch.setattr(reloj, 'ahora', lambda conn: AHORA)
        yield dict(conectar=conectar, cliente=TestClient(app), headers=firmar(usuario, comercio),
                   comercio=comercio, usuario=usuario, plantilla=plantilla,
                   cuerpo=BORRADOR | {'plantillaId': str(plantilla), 'declaracionSanitaria': True})
    finally:
        with conectar_real(autocommit=True) as conn:
            conn.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(esquema)))


def crear(pg, **cambios):
    res = pg['cliente'].post(BASE, headers=pg['headers'], json=pg['cuerpo'] | cambios)
    assert res.status_code == 201, res.text
    return res.json()


def test_postgres_snapshot_descubrir_listado_y_despublicar(postgres, monkeypatch):
    pg = postgres
    primera, segunda = crear(pg), crear(pg)
    pid = primera['publicacionId']
    with pg['conectar']() as conn:
        conn.execute("UPDATE salvabolsa.plantillas_bolsa SET nombre='Editada' WHERE id=%s", (pg['plantilla'],))
        conn.execute("""UPDATE salvabolsa.bolsas SET estado='RESERVADA' WHERE id=(
            SELECT id FROM salvabolsa.bolsas WHERE publicacion_id=%s ORDER BY id LIMIT 1)""", (pid,))
    detalle = pg['cliente'].get(f'{BASE}/{pid}', headers=pg['headers']).json()
    assert detalle['plantilla']['nombre'] == 'Bolsa original'
    assert detalle['conteo']['reservada'] == 1
    cercanas = pg['cliente'].get('/api/v1/publicaciones/cercanas', params={'comuna': 'TEMUCO'}).json()
    assert {p['publicacionId'] for p in cercanas['items']} == {pid, segunda['publicacionId']}
    ids = []
    for page in range(3):
        lista = pg['cliente'].get(BASE, headers=pg['headers'], params={'fecha': '2026-12-03', 'page': page, 'size': 1}).json()
        assert lista['meta'] == dict(page=page, size=1, totalItems=2, totalPages=2)
        ids.extend(p['publicacionId'] for p in lista['items'])
    assert ids == sorted([pid, segunda['publicacionId']])
    assert pg['cliente'].get(BASE, headers=pg['headers'], params={'fecha': '2026-12-02'}).json()['items'] == []
    monkeypatch.setattr(reloj, 'ahora', lambda conn: AHORA.replace(hour=22))
    res = pg['cliente'].post(f'{BASE}/{pid}/despublicar', headers=pg['headers'], json={'cantidad': 4})
    assert res.status_code == 200 and res.json()['cantidadDespublicada'] == 3
    assert res.json()['conteo'] == dict(total=4, disponible=0, reservada=1, retirada=0, expirada=0, despublicada=3)
    assert pg['cliente'].post(f'{BASE}/{pid}/despublicar', headers=pg['headers'], json={'cantidad': 4}).status_code == 409
    with pg['conectar']() as conn:
        auditorias = conn.execute("SELECT antes,despues FROM salvabolsa.auditoria WHERE entidad='bolsas'").fetchall()
        assert len(auditorias) == 3
        assert all(a == dict(antes={'estado': 'DISPONIBLE'}, despues={'estado': 'DESPUBLICADA'}) for a in auditorias)


def simultaneas(accion):
    barrera = Barrier(2)
    def ejecutar():
        barrera.wait(timeout=5)
        return accion()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futuros = [pool.submit(ejecutar) for _ in range(2)]
        return [f.result(timeout=15) for f in futuros]


def test_postgres_idempotencia_concurrente(postgres):
    pg = postgres
    headers = pg['headers'] | {'X-Idempotency-Key': str(uuid4())}
    respuestas = simultaneas(lambda: pg['cliente'].post(BASE, headers=headers, json=pg['cuerpo']))
    assert [r.status_code for r in respuestas] == [201, 201]
    assert respuestas[0].json() == respuestas[1].json()
    assert sorted(r.headers.get('X-Idempotency-Replayed', 'false') for r in respuestas) == ['false', 'true']
    repetida = pg['cliente'].post(BASE, headers=headers, json=pg['cuerpo'])
    assert repetida.json() == respuestas[0].json() and repetida.headers['X-Idempotency-Replayed'] == 'true'
    conflicto = pg['cliente'].post(BASE, headers=headers, json=pg['cuerpo'] | {'cantidad': 5})
    assert conflicto.status_code == 409 and conflicto.json()['code'] == 'IDEMPOTENCY_KEY_REUTILIZADA'
    with pg['conectar']() as conn:
        assert conn.execute('SELECT count(*) AS n FROM salvabolsa.publicaciones').fetchone()['n'] == 1
        assert conn.execute('SELECT count(*) AS n FROM salvabolsa.bolsas').fetchone()['n'] == 4


def test_postgres_despublicaciones_concurrentes(postgres):
    pg = postgres
    pid = crear(pg)['publicacionId']
    respuestas = simultaneas(lambda: pg['cliente'].post(f'{BASE}/{pid}/despublicar', headers=pg['headers'], json={'cantidad': 3}))
    assert [r.status_code for r in respuestas] == [200, 200]
    assert sum(r.json()['cantidadDespublicada'] for r in respuestas) == 4


def test_postgres_omite_bolsas_bloqueadas(postgres):
    pg = postgres
    pid = crear(pg)['publicacionId']
    with pg['conectar']() as bloqueador:
        bloqueadas = bloqueador.execute('SELECT id FROM salvabolsa.bolsas WHERE publicacion_id=%s ORDER BY id LIMIT 2 FOR UPDATE', (pid,)).fetchall()
        with ThreadPoolExecutor(max_workers=1) as pool:
            futuro = pool.submit(pg['cliente'].post, f'{BASE}/{pid}/despublicar', headers=pg['headers'], json={'cantidad': 4})
            res = futuro.result(timeout=3)
        assert res.status_code == 200 and res.json()['cantidadDespublicada'] == 2
        filas = bloqueador.execute('SELECT estado FROM salvabolsa.bolsas WHERE id=ANY(%s)', ([b['id'] for b in bloqueadas],)).fetchall()
        assert all(b['estado'] == 'DISPONIBLE' for b in filas)


@pytest.mark.parametrize('despublicar', [False, True])
def test_postgres_auditoria_revierte_todo(postgres, monkeypatch, despublicar):
    pg = postgres
    pid = crear(pg)['publicacionId'] if despublicar else None
    monkeypatch.setattr(publicaciones.auditoria, 'registrar', MagicMock(side_effect=RuntimeError('fallo')))
    with pytest.raises(RuntimeError):
        pg['cliente'].post(BASE + (f'/{pid}/despublicar' if despublicar else ''), headers=pg['headers'],
                           json={'cantidad': 4} if despublicar else pg['cuerpo'])
    with pg['conectar']() as conn:
        assert conn.execute('SELECT count(*) AS n FROM salvabolsa.publicaciones').fetchone()['n'] == (1 if despublicar else 0)
        assert conn.execute("SELECT count(*) AS n FROM salvabolsa.bolsas WHERE estado='DISPONIBLE'").fetchone()['n'] == (4 if despublicar else 0)
        assert conn.execute('SELECT count(*) AS n FROM salvabolsa.auditoria').fetchone()['n'] == (1 if despublicar else 0)


def test_postgres_politica_vigente(postgres):
    pg = postgres
    with pg['conectar']() as conn:
        vigente = conn.execute("""INSERT INTO salvabolsa.politicas_negocio
            (vigente_desde,descuento_min_pct,tolerancia_min,comision_pct,regla_credencial_comercial)
            VALUES (%s,60,5,7,'prueba') RETURNING id""", (AHORA,)).fetchone()['id']
        conn.execute("""INSERT INTO salvabolsa.politicas_negocio
            (vigente_desde,descuento_min_pct,tolerancia_min,comision_pct,regla_credencial_comercial)
            VALUES (%s,90,0,9,'prueba')""", (AHORA + timedelta(seconds=1),))
    assert pg['cliente'].post(BASE, headers=pg['headers'], json=pg['cuerpo'] | {'precioRemate': 4750}).status_code == 422
    borrador = {k: v for k, v in pg['cuerpo'].items() if k != 'declaracionSanitaria'}
    previa = pg['cliente'].post(BASE + '/previsualizacion', headers=pg['headers'], json=borrador).json()
    assert previa['comisionPorcentaje'] == 7
    assert previa['ventana']['limiteRetiro'] == '2026-12-03T20:55:00-03:00'
    pid = crear(pg)['publicacionId']
    with pg['conectar']() as conn:
        fila_bd = conn.execute('SELECT politica_id,declaracion_version,fecha_local FROM salvabolsa.publicaciones WHERE id=%s', (pid,)).fetchone()
        assert fila_bd == dict(politica_id=vigente, declaracion_version='1.0', fecha_local=AHORA.date())


def test_postgres_pedidos_confirmados_y_aislamiento(postgres, firmar):
    pg = postgres
    pid = crear(pg)['publicacionId']
    with pg['conectar']() as conn:
        otro_usuario = conn.execute("""INSERT INTO salvabolsa.usuarios(email,nombre,telefono,password_hash,rol,estado)
            VALUES (%s,'Otro','+56912345678','prueba','COMERCIO','ACTIVA') RETURNING id""",
            (f'{uuid4()}@example.invalid',)).fetchone()['id']
        otro_comercio = conn.execute("""INSERT INTO salvabolsa.comercios
            (usuario_id,rut,credencial_comercial,nombre,direccion,comuna,telefono,latitud,longitud,
             cierre_habitual,retiro_inicio_habitual,retiro_fin_habitual)
            VALUES (%s,%s,'prueba','Otro','Prueba','Temuco','+56912345678',-38.7359,-72.5904,
                    '21:00','19:00','20:50') RETURNING id""", (otro_usuario, uuid4().hex[:12])).fetchone()['id']
        otra_plantilla = conn.execute("""INSERT INTO salvabolsa.plantillas_bolsa
            (comercio_id,categoria_id,nombre,contenido_posible,alergenos,valor_referencia_clp)
            SELECT %s,categoria_id,'Otra','Pan',alergenos,9500 FROM salvabolsa.plantillas_bolsa WHERE id=%s
            RETURNING id""", (otro_comercio, pg['plantilla'])).fetchone()['id']
        vecino = conn.execute("""INSERT INTO salvabolsa.usuarios(email,nombre,telefono,password_hash,rol,estado)
            VALUES (%s,'Camila Rojas Soto','+56912345678','prueba','VECINO','ACTIVA') RETURNING id""",
            (f'{uuid4()}@example.invalid',)).fetchone()['id']
        conn.execute("""INSERT INTO salvabolsa.vecinos(id,comuna,recordatorio_id)
            SELECT %s,'Temuco',id FROM salvabolsa.opciones_recordatorio WHERE minutos=30""", (vecino,))
        confirmados = []
        for estado in ('CONFIRMADO', 'EN_CARRITO', 'RETIRADO'):
            pedido = conn.execute("""INSERT INTO salvabolsa.pedidos
                (numero,vecino_id,comercio_id,politica_id,estado,total_clp,vence_retencion_at,
                 inicio_retiro_at,limite_retiro_at,cierre_at,direccion_retiro_snapshot)
                SELECT %s,%s,comercio_id,politica_id,%s,2990,%s,inicio_at,limite_retiro_at,cierre_at,'Prueba'
                FROM salvabolsa.publicaciones WHERE id=%s RETURNING id""",
                (str(uuid4())[:30], vecino, estado, AHORA + timedelta(minutes=10), pid)).fetchone()['id']
            conn.execute("""INSERT INTO salvabolsa.detalles_pedido(pedido_id,publicacion_id,precio_clp,valor_minimo_clp)
                VALUES (%s,%s,2990,9500)""", (pedido, pid))
            if estado == 'CONFIRMADO':
                confirmados.append(str(pedido))
    otros_headers = firmar(otro_usuario, otro_comercio)
    otra = pg['cliente'].post(BASE, headers=otros_headers, json=pg['cuerpo'] | {'plantillaId': str(otra_plantilla)})
    assert otra.status_code == 201
    propia = pg['cliente'].get(BASE, headers=pg['headers']).json()
    assert [p['publicacionId'] for p in propia['items']] == [pid]
    pedidos = propia['items'][0]['pedidosConfirmados']
    assert [p['pedidoId'] for p in pedidos] == confirmados
    assert pedidos[0]['vecinoNombre'] == 'Camila R.'
    assert pedidos[0]['estado'] == 'CONFIRMADA'
    assert pedidos[0]['cantidadBolsas'] == 1 and pedidos[0]['total'] == 2990
    assert set(pedidos[0]) == {'pedidoId', 'numeroPedido', 'vecinoNombre', 'cantidadBolsas', 'total', 'estado', 'ventana'}
    for metodo, sufijo in [('get', ''), ('post', '/despublicar')]:
        res = pg['cliente'].request(metodo, f'{BASE}/{pid}{sufijo}', headers=otros_headers,
                                   json={'cantidad': 1} if sufijo else None)
        assert res.status_code == 403 and res.json()['code'] == 'RECURSO_AJENO'
