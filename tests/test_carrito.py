import os
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import psycopg
import pytest
import yaml
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.rows import dict_row

from app.main import app
from app.esquemas_carrito import AgregarItemCarritoRequest, Carrito, Pedido
from app.servicios import carrito, estados, reloj
from app.nucleo.errores import ErrorAPI

BASE = '/api/v1/vecinos/me/carrito'
AHORA = datetime(2026, 12, 3, 18, tzinfo=reloj.SANTIAGO)
RUTAS = [('get', '', None), ('delete', '', None),
         ('post', '/items', {'publicacionId': str(uuid4())}), ('delete', '/items/' + str(uuid4()), None)]


@pytest.fixture
def cliente(monkeypatch):
    conectar = MagicMock(side_effect=AssertionError('No debe conectarse a PostgreSQL'))
    monkeypatch.setattr(psycopg, 'connect', conectar)
    return TestClient(app)


@pytest.mark.parametrize('metodo,ruta,cuerpo', RUTAS)
def test_autorizacion(cliente, firmar, metodo, ruta, cuerpo):
    for headers, status in [({}, 401), (firmar(uuid4(), uuid4()), 403)]:
        res = cliente.request(metodo, BASE + ruta, headers=headers, json=cuerpo)
        assert res.status_code == status


@pytest.mark.parametrize('cambio', [{'cantidad': 0}, {'cantidad': 4}, {'cantidad': '1'},
    {'cantidad': True}, {'cantidad': 1.0}, {'extra': 1}, {'publicacionId': 'mal'}])
def test_esquema(cliente, firmar, cambio):
    res = cliente.post(BASE + '/items', json={'publicacionId': str(uuid4())} | cambio,
                       headers=firmar(uuid4(), rol='VECINO') | {'X-Idempotency-Key': str(uuid4())})
    assert res.status_code == 400 and res.json()['code'] == 'VALIDACION_ESQUEMA'


def test_clave_y_uuid(cliente, firmar):
    headers = firmar(uuid4(), rol='VECINO')
    assert cliente.post(BASE + '/items', headers=headers, json={'publicacionId': str(uuid4())}).status_code == 400
    assert cliente.delete(BASE + '/items/mal', headers=headers).status_code == 400
    assert AgregarItemCarritoRequest(publicacionId=uuid4()).cantidad == 1


def test_contrato():
    contrato = yaml.safe_load(Path('docs/openapi.yaml').read_text(encoding='utf-8'))
    for modelo in (Carrito, Pedido):
        assert set(modelo.model_fields) == set(contrato['components']['schemas'][modelo.__name__]['properties'])
    for ruta in ('', '/items', '/items/{itemId}'):
        for metodo, operacion in contrato['paths']['/vecinos/me/carrito' + ruta].items():
            if metodo != 'parameters':
                assert app.openapi()['paths'][BASE + ruta][metodo]['operationId'] == operacion['operationId']


def test_get_sin_escrituras_consultas_agrupadas(monkeypatch, firmar):
    vecino, comercio, pid = uuid4(), uuid4(), uuid4()
    conn = MagicMock()
    conn.__enter__.return_value = conn
    consultas = []
    pedido = dict(id=pid, numero='P-20261203-0001', estado='EN_CARRITO', comercio_id=comercio,
        nombre_comercio='Local', comuna='Temuco', direccion_retiro_snapshot='Dirección', total_clp=2000,
        inicio_retiro_at=AHORA, limite_retiro_at=AHORA+timedelta(hours=1), cierre_at=AHORA+timedelta(hours=2),
        vence_retencion_at=AHORA+timedelta(minutes=10), creado_at=AHORA, actualizado_at=AHORA)
    def ejecutar(query, params=None):
        q = ' '.join(query.split())
        consultas.append(q)
        r = MagicMock()
        if 'FROM salvabolsa.vecinos' in q:
            r.fetchone.return_value = {'id': vecino}
        elif 'FROM salvabolsa.politicas_negocio' in q:
            r.fetchone.return_value = {'max_retenidas': 3, 'comision_pct': 0}
        elif 'FROM salvabolsa.pedidos p' in q:
            r.fetchall.return_value = [pedido]
        elif 'FROM salvabolsa.detalles_pedido' in q:
            r.fetchall.return_value = [dict(id=uuid4(), pedido_id=pid, bolsa_id=uuid4(), publicacion_id=uuid4(),
                nombre='Bolsa', categoria='Panadería y pastelería', precio_clp=1000, valor_minimo_clp=3000,
                vence_at=pedido['vence_retencion_at'], fin_at=AHORA+timedelta(minutes=n)) for n in (20, 30)]
        return r
    conn.execute.side_effect = ejecutar
    monkeypatch.setattr(psycopg, 'connect', lambda **kw: conn)
    monkeypatch.setattr(reloj, 'ahora', lambda c: AHORA)
    res = TestClient(app).get(BASE, headers=firmar(vecino, rol='VECINO'))
    assert res.status_code == 200
    cuerpo = res.json()
    assert cuerpo['bolsasRetenidas'] == 2 and cuerpo['total'] == 2000
    assert cuerpo['pedidos'][0]['ventana']['fin'] == (AHORA+timedelta(minutes=20)).isoformat()
    assert cuerpo['pedidos'][0]['estado'] == 'RESERVADA'
    assert len(consultas) == 4 and all(q.startswith('SELECT') and 'FOR UPDATE' not in q for q in consultas)


@pytest.mark.parametrize('metodo,ruta,cuerpo', RUTAS)
def test_vecino_inexistente(monkeypatch, firmar, metodo, ruta, cuerpo):
    conn = MagicMock()
    conn.__enter__.return_value = conn
    conn.execute.return_value.fetchone.return_value = None
    monkeypatch.setattr(psycopg, 'connect', lambda **kw: conn)
    res = TestClient(app).request(metodo, BASE + ruta, json=cuerpo,
        headers=firmar(uuid4(), rol='VECINO') | {'X-Idempotency-Key': str(uuid4())})
    assert res.status_code == 404


def test_liberar_exige_en_carrito():
    conn = MagicMock()
    with pytest.raises(ErrorAPI) as exc:
        estados.liberar_pedido(conn, {'estado': 'CONFIRMADO'}, AHORA, False)
    assert exc.value.codigo == 'TRANSICION_NO_PERMITIDA'
    conn.execute.assert_not_called()


@pytest.fixture
def pg(monkeypatch, firmar):
    if os.getenv('SALVA_TEST_POSTGRES') != '1':
        pytest.skip('Requiere SALVA_TEST_POSTGRES=1 y PostgreSQL desechable')
    esquema = 't10_' + uuid4().hex
    conectar_real = psycopg.connect
    class CursorPrueba(psycopg.Cursor):
        def execute(self, query, params=None, **kwargs):
            if isinstance(query, str):
                query = query.replace('salvabolsa.', esquema + '.')
            return super().execute(query, params, **kwargs)
    def conectar(**kwargs):
        return conectar_real(**(dict(row_factory=dict_row, cursor_factory=CursorPrueba,
            options='-c statement_timeout=20000 -c lock_timeout=15000') | kwargs))
    try:
        with conectar_real(autocommit=True) as conn:
            for archivo in ('db/SalvaBolsa_PostgreSQL.sql', 'migrations/001_fechas_plantillas.sql',
                            'migrations/002_idempotencia.sql', 'migrations/003_numero_pedido.sql'):
                conn.execute(Path(archivo).read_text(encoding='utf-8-sig').replace('salvabolsa', esquema))
        def nuevo_vecino():
            with conectar() as conn:
                uid = conn.execute("""INSERT INTO salvabolsa.usuarios(email,nombre,telefono,password_hash,rol,estado)
                    VALUES (%s,'Vecino','+56912345678','prueba','VECINO','ACTIVA') RETURNING id""",
                    (f'{uuid4()}@example.invalid',)).fetchone()['id']
                conn.execute("""INSERT INTO salvabolsa.vecinos(id,comuna,recordatorio_id)
                    SELECT %s,'Temuco',id FROM salvabolsa.opciones_recordatorio WHERE minutos=30""", (uid,))
            return uid
        def nuevo_comercio():
            with conectar() as conn:
                uid = conn.execute("""INSERT INTO salvabolsa.usuarios(email,nombre,telefono,password_hash,rol,estado)
                    VALUES (%s,'Comerciante','+56912345678','prueba','COMERCIO','ACTIVA') RETURNING id""",
                    (f'{uuid4()}@example.invalid',)).fetchone()['id']
                cid = conn.execute("""INSERT INTO salvabolsa.comercios
                    (usuario_id,rut,credencial_comercial,nombre,direccion,comuna,telefono,latitud,longitud,
                     cierre_habitual,retiro_inicio_habitual,retiro_fin_habitual)
                    VALUES (%s,%s,'prueba','Local','Prueba','Temuco','+56912345678',-38.7359,-72.5904,
                            '23:00','18:00','22:00') RETURNING id""", (uid, uuid4().hex[:12])).fetchone()['id']
                plantilla = conn.execute("""INSERT INTO salvabolsa.plantillas_bolsa
                    (comercio_id,categoria_id,nombre,contenido_posible,alergenos,valor_referencia_clp)
                    SELECT %s,id,'Bolsa','Pan','["GLUTEN"]',9500 FROM salvabolsa.categorias
                    WHERE nombre='Panadería y pastelería' RETURNING id""", (cid,)).fetchone()['id']
            return cid, plantilla
        comercio, plantilla = nuevo_comercio()
        def publicar(cantidad=5, inicio=AHORA, fin=AHORA+timedelta(hours=1),
                     limite=AHORA+timedelta(hours=1, minutes=15), local=None):
            cid, pid = local or (comercio, plantilla)
            with conectar() as conn:
                pub = conn.execute("""INSERT INTO salvabolsa.publicaciones
                    (comercio_id,plantilla_id,categoria_id,politica_id,nombre,contenido_posible,alergenos,
                     precio_clp,valor_minimo_clp,cantidad_inicial,fecha_local,inicio_at,fin_at,cierre_at,
                     limite_retiro_at,declaracion_version,declaracion_aceptada_at)
                    SELECT %s,p.id,p.categoria_id,pol.id,'Bolsa','Pan','["GLUTEN"]',2990,9500,%s,%s,%s,%s,%s,%s,'1',%s
                    FROM salvabolsa.plantillas_bolsa p CROSS JOIN salvabolsa.politicas_negocio pol
                    WHERE p.id=%s ORDER BY pol.vigente_desde DESC LIMIT 1 RETURNING id""",
                    (cid,cantidad,AHORA.date(),inicio,fin,AHORA.replace(hour=23),limite,AHORA,pid)).fetchone()['id']
                conn.execute("""INSERT INTO salvabolsa.bolsas(publicacion_id)
                    SELECT %s FROM generate_series(1,%s)""", (pub,cantidad))
            return pub
        vecino = nuevo_vecino()
        headers = firmar(vecino, rol='VECINO')
        monkeypatch.setattr(psycopg, 'connect', conectar)
        monkeypatch.setattr(reloj, 'ahora', lambda c: AHORA)
        yield dict(conectar=conectar, cliente=TestClient(app), vecino=vecino, headers=headers,
                   publicar=publicar, nuevo_vecino=nuevo_vecino, nuevo_comercio=nuevo_comercio)
    finally:
        with conectar_real(autocommit=True) as conn:
            conn.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(esquema)))


def agregar(pg, pub, cantidad=1, clave=None, headers=None):
    return pg['cliente'].post(BASE + '/items', json={'publicacionId': str(pub), 'cantidad': cantidad},
        headers=(headers or pg['headers']) | {'X-Idempotency-Key': str(clave or uuid4())})


def filas(pg, consulta, parametros=None):
    with pg['conectar']() as conn:
        return conn.execute(consulta, parametros).fetchall()


def test_pg_feliz_quitar_ultimo_y_otro_numero(pg):
    pub = pg['publicar']()
    primero = agregar(pg, pub, 2)
    assert primero.status_code == 201, primero.text
    p = primero.json()['pedidos'][0]
    assert p['numeroPedido'].startswith('P-20261203-') and p['total'] == 5980
    assert p['ventana']['fin'] == (AHORA+timedelta(hours=1)).isoformat()
    assert p['retencionExpiraEn'] == (AHORA+timedelta(minutes=10)).isoformat()
    assert pg['cliente'].get(BASE, headers=pg['headers']).json() == primero.json()
    items = p['items']
    res = pg['cliente'].delete(BASE+'/items/'+items[0]['itemId'], headers=pg['headers'])
    assert res.status_code == 200 and res.json()['total'] == 2990
    assert pg['cliente'].delete(BASE+'/items/'+items[0]['itemId'], headers=pg['headers']).status_code == 409
    assert pg['cliente'].delete(BASE+'/items/'+items[1]['itemId'], headers=pg['headers']).json()['pedidos'] == []
    assert filas(pg, 'SELECT estado,total_clp FROM salvabolsa.pedidos') == [{'estado':'ANULADO','total_clp':0}]
    nuevo = agregar(pg, pub).json()['pedidos'][0]
    assert nuevo['pedidoId'] != p['pedidoId'] and nuevo['numeroPedido'] != p['numeroPedido']


def test_pg_stock_atomico_y_404(pg):
    pub = pg['publicar'](2)
    res = agregar(pg, pub, 3)
    assert res.status_code == 409 and res.json()['code'] == 'STOCK_AGOTADO'
    assert filas(pg, 'SELECT estado FROM salvabolsa.bolsas') == [{'estado':'DISPONIBLE'}]*2
    assert filas(pg, 'SELECT id FROM salvabolsa.pedidos') == []
    assert filas(pg, 'SELECT id FROM salvabolsa.reservas') == []
    assert agregar(pg, uuid4()).status_code == 404
    assert pg['cliente'].delete(BASE+'/items/'+str(uuid4()), headers=pg['headers']).status_code == 404
    filas(pg, "UPDATE salvabolsa.usuarios SET estado='ELIMINADA' WHERE rol='COMERCIO' RETURNING id")
    assert agregar(pg, pub).status_code == 404


@pytest.mark.parametrize('segundos,codigo', [(0,'VENTA_CERRADA'),(-1,None)])
def test_pg_fin_exacto(pg, monkeypatch, segundos, codigo):
    pub = pg['publicar']()
    instante = AHORA+timedelta(hours=1,seconds=segundos)
    monkeypatch.setattr(reloj,'ahora',lambda c: instante)
    res = agregar(pg,pub)
    assert res.status_code == (409 if codigo else 201)
    if codigo:
        assert res.json()['code'] == codigo


def test_pg_vence_en_limite_y_expira_al_quitar(pg, monkeypatch):
    fin, limite = AHORA+timedelta(minutes=2), AHORA+timedelta(minutes=5)
    pub = pg['publicar'](fin=fin,limite=limite)
    p = agregar(pg,pub).json()['pedidos'][0]
    assert p['retencionExpiraEn'] == limite.isoformat()
    monkeypatch.setattr(reloj,'ahora',lambda c: fin)
    assert pg['cliente'].delete(BASE+'/items/'+p['items'][0]['itemId'],headers=pg['headers']).status_code == 200
    assert filas(pg,"SELECT estado FROM salvabolsa.bolsas WHERE estado='EXPIRADA'") == [{'estado':'EXPIRADA'}]


def test_pg_comercios_y_suma(pg):
    a, b = pg['publicar'](), pg['publicar']()
    p = agregar(pg,a).json()['pedidos'][0]
    res = agregar(pg,b).json()
    assert len(res['pedidos']) == 1 and res['pedidos'][0]['pedidoId'] == p['pedidoId'] and res['total'] == 5980
    c = pg['publicar'](local=pg['nuevo_comercio']())
    res = agregar(pg,c).json()
    assert len(res['pedidos']) == 2 and res['total'] == 8970
    assert agregar(pg,a).json()['code'] == 'LIMITE_RETENCIONES_ALCANZADO'


@pytest.mark.parametrize('cruce', [True,False])
def test_pg_ventanas_y_recalculo(pg, cruce):
    a = pg['publicar'](fin=AHORA+timedelta(minutes=20),limite=AHORA+timedelta(minutes=30))
    b = pg['publicar'](inicio=AHORA+timedelta(minutes=25 if cruce else 30))
    primero = agregar(pg,a).json()
    res = agregar(pg,b)
    assert res.status_code == (201 if cruce else 422)
    if not cruce:
        assert res.json()['code'] == 'VENTANA_INVALIDA'
        assert pg['cliente'].get(BASE,headers=pg['headers']).json() == primero
        assert filas(pg,'SELECT estado FROM salvabolsa.bolsas WHERE publicacion_id=%s',(b,)) == [{'estado':'DISPONIBLE'}]*5
    else:
        ventana = res.json()['pedidos'][0]['ventana']
        assert ventana['inicio'] == (AHORA+timedelta(minutes=25)).isoformat()
        assert ventana['limiteRetiro'] == (AHORA+timedelta(minutes=30)).isoformat()
        item = primero['pedidos'][0]['items'][0]['itemId']
        res = pg['cliente'].delete(BASE+'/items/'+item,headers=pg['headers']).json()
        assert res['pedidos'][0]['ventana']['limiteRetiro'] == (AHORA+timedelta(minutes=75)).isoformat()


def test_pg_ajeno_vencido_y_liberacion(pg, firmar, monkeypatch):
    pub = pg['publicar']()
    p = agregar(pg,pub).json()['pedidos'][0]
    item = p['items'][0]['itemId']
    otro = firmar(pg['nuevo_vecino'](),rol='VECINO')
    assert pg['cliente'].delete(BASE+'/items/'+item,headers=otro).status_code == 403
    monkeypatch.setattr(reloj,'ahora',lambda c: AHORA+timedelta(minutes=10))
    assert pg['cliente'].get(BASE,headers=pg['headers']).json()['pedidos'] == []
    assert pg['cliente'].delete(BASE+'/items/'+item,headers=pg['headers']).status_code == 409
    assert agregar(pg,pub).status_code == 201
    assert filas(pg,'SELECT estado FROM salvabolsa.pedidos WHERE id=%s',(p['pedidoId'],)) == [{'estado':'ANULADO'}]
    assert filas(pg,'SELECT estado,cerrada_at FROM salvabolsa.reservas WHERE detalle_id=%s',(item,))[0]['estado'] == 'VENCIDA'
    assert filas(pg,'SELECT quitado_at FROM salvabolsa.detalles_pedido WHERE id=%s',(item,)) == [{'quitado_at':None}]
    assert filas(pg,"SELECT actor_tipo FROM salvabolsa.auditoria WHERE entidad='pedidos' AND despues->>'estado'='ANULADO'") == [{'actor_tipo':'SISTEMA'}]


def test_pg_vaciar_conserva_detalles_y_confirmados(pg):
    pub = pg['publicar']()
    confirmado = agregar(pg,pub).json()['pedidos'][0]
    filas(pg,"UPDATE salvabolsa.pedidos SET estado='CONFIRMADO' WHERE id=%s RETURNING id",(confirmado['pedidoId'],))
    filas(pg,"UPDATE salvabolsa.reservas SET estado='ADJUDICADA' RETURNING id")
    agregar(pg,pub)
    assert pg['cliente'].delete(BASE,headers=pg['headers']).status_code == 204
    assert pg['cliente'].delete(BASE,headers=pg['headers']).status_code == 204
    assert {p['estado'] for p in filas(pg,'SELECT estado FROM salvabolsa.pedidos')} == {'CONFIRMADO','ANULADO'}
    assert filas(pg,'SELECT quitado_at FROM salvabolsa.detalles_pedido') == [{'quitado_at':None}]*2


@pytest.mark.parametrize('operacion', ['agregar','quitar','vaciar'])
def test_pg_fallo_auditoria_revierte(pg, monkeypatch, operacion):
    pub = pg['publicar']()
    if operacion != 'agregar':
        item = agregar(pg,pub).json()['pedidos'][0]['items'][0]['itemId']
    antes = {t:filas(pg,f'SELECT * FROM salvabolsa.{t} ORDER BY id') for t in ('pedidos','reservas','bolsas','detalles_pedido','auditoria')}
    monkeypatch.setattr(estados.auditoria,'registrar',MagicMock(side_effect=RuntimeError('fallo de auditoría')))
    with pytest.raises(RuntimeError):
        if operacion == 'agregar':
            agregar(pg,pub)
        else:
            pg['cliente'].delete(BASE+('/items/'+item if operacion == 'quitar' else ''),headers=pg['headers'])
    assert {t:filas(pg,f'SELECT * FROM salvabolsa.{t} ORDER BY id') for t in antes} == antes


def test_pg_cercanas_disminuye(pg):
    pub = pg['publicar'](3)
    def disponible():
        res = pg['cliente'].get('/api/v1/publicaciones/cercanas',params={'comuna':'TEMUCO'})
        assert res.status_code == 200, res.text
        return next(p for p in res.json()['items'] if p['publicacionId'] == str(pub))
    antes = disponible()
    assert agregar(pg,pub).status_code == 201
    despues = disponible()
    assert despues['bolsasDisponibles'] == antes['bolsasDisponibles']-1


def test_pg_vaciar_pago_aprobado_revierte_todos(pg):
    a = pg['publicar']()
    b = pg['publicar'](local=pg['nuevo_comercio']())
    agregar(pg,a)
    p = agregar(pg,b).json()['pedidos'][0]
    with pg['conectar']() as conn:
        conn.execute("""INSERT INTO salvabolsa.pagos
            (pedido_id,proveedor,idempotencia,monto_clp,estado,vence_at,aprobado_at)
            VALUES (%s,'prueba',%s,2990,'APROBADO',%s,%s)""", (p['pedidoId'],uuid4(),AHORA+timedelta(minutes=10),AHORA))
    res = pg['cliente'].delete(BASE,headers=pg['headers'])
    assert res.status_code == 409 and res.json()['code'] == 'TRANSICION_NO_PERMITIDA'
    assert res.json()['message'] == 'El pedido ya fue pagado y no puede cancelarse'
    assert filas(pg,'SELECT estado FROM salvabolsa.pedidos') == [{'estado':'EN_CARRITO'}]*2
    assert filas(pg,'SELECT estado FROM salvabolsa.reservas') == [{'estado':'RETENIDA'}]*2


def test_pg_liberar_conteos_y_vaciar_tras_fin(pg):
    fin = AHORA+timedelta(minutes=1)
    pub = pg['publicar'](2,fin=fin,limite=AHORA+timedelta(minutes=5))
    p = agregar(pg,pub,2).json()['pedidos'][0]
    with pg['conectar']() as conn:
        carrito.vecino_existente(conn,pg['vecino'],bloquear=True)
        pedido = carrito.pedidos_bloqueados(conn,pg['vecino'])[0]
        conteos = estados.liberar_pedido(conn,pedido,fin,False)
        assert conteos == dict(pedidos=1,reservas=2,disponibles=0,expiradas=2)
    assert filas(pg,'SELECT quitado_at FROM salvabolsa.detalles_pedido') == [{'quitado_at':None}]*2
    assert filas(pg,'SELECT estado FROM salvabolsa.bolsas') == [{'estado':'EXPIRADA'}]*2
    assert filas(pg,'SELECT estado FROM salvabolsa.pedidos WHERE id=%s',(p['pedidoId'],)) == [{'estado':'ANULADO'}]


def test_pg_politica_y_numero_secuencia(pg):
    pub = pg['publicar']()
    with pg['conectar']() as conn:
        conn.execute("""INSERT INTO salvabolsa.politicas_negocio
            (vigente_desde,retencion_min,max_retenidas,regla_credencial_comercial)
            VALUES (%s,4,2,'prueba')""",(AHORA,))
        conn.execute("SELECT setval('salvabolsa.pedidos_numero_seq',10000,false)")
    res = agregar(pg,pub,2).json()
    assert res['maxBolsasRetenidas'] == 2
    assert res['pedidos'][0]['numeroPedido'] == 'P-20261203-10000'
    assert res['proximoVencimiento'] == (AHORA+timedelta(minutes=4)).isoformat()
    assert agregar(pg,pub).status_code == 422


@pytest.mark.parametrize('estado', ['CREADO', 'PENDIENTE'])
def test_pg_pago_en_curso_impide_editar_permite_vaciar(pg, estado):
    pub = pg['publicar']()
    p = agregar(pg, pub).json()['pedidos'][0]
    with pg['conectar']() as conn:
        conn.execute("""INSERT INTO salvabolsa.pagos
            (pedido_id,proveedor,idempotencia,monto_clp,estado,vence_at)
            VALUES (%s,'SIMULADOR',%s,%s,%s,%s)""",
            (p['pedidoId'], uuid4(), p['total'], estado, AHORA + timedelta(minutes=10)))
    antes = {t: filas(pg, f'SELECT * FROM salvabolsa.{t} ORDER BY id')
             for t in ('pedidos', 'detalles_pedido', 'reservas', 'bolsas', 'auditoria')}
    respuestas = [agregar(pg, pub), pg['cliente'].delete(BASE + '/items/' + p['items'][0]['itemId'],
                                                       headers=pg['headers'])]
    for res in respuestas:
        assert res.status_code == 409 and res.json()['code'] == 'TRANSICION_NO_PERMITIDA'
    assert {t: filas(pg, f'SELECT * FROM salvabolsa.{t} ORDER BY id') for t in antes} == antes
    assert pg['cliente'].delete(BASE, headers=pg['headers']).status_code == 204
    assert filas(pg, 'SELECT estado FROM salvabolsa.pedidos') == [{'estado': 'ANULADO'}]
    assert filas(pg, 'SELECT estado FROM salvabolsa.pagos') == [{'estado': estado}]
    assert filas(pg, 'SELECT estado FROM salvabolsa.reservas') == [{'estado': 'LIBERADA'}]


@pytest.mark.parametrize('estado,vigente', [('CREADO', False), ('PENDIENTE', False),
                                         ('RECHAZADO', True), ('VENCIDO', True)])
def test_pg_pago_sin_curso_permite_editar(pg, estado, vigente):
    pub = pg['publicar']()
    p = agregar(pg, pub).json()['pedidos'][0]
    with pg['conectar']() as conn:
        conn.execute("""INSERT INTO salvabolsa.pagos
            (pedido_id,proveedor,idempotencia,monto_clp,estado,vence_at)
            VALUES (%s,'SIMULADOR',%s,%s,%s,%s)""",
            (p['pedidoId'], uuid4(), p['total'], estado, AHORA + timedelta(minutes=10 if vigente else 0)))
    assert agregar(pg, pub).status_code == 201
    assert pg['cliente'].delete(BASE + '/items/' + p['items'][0]['itemId'], headers=pg['headers']).status_code == 200
