from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import psycopg
import pytest
import yaml
from fastapi.testclient import TestClient

from app.esquemas.retiro import (EntregaConfirmada, PedidoVerificado, ValidacionPorCodigo,
                                ValidacionPorQR, VerificacionRetiro)
from app.main import app
from app.servicios import auditoria, credenciales, idempotencia, movimientos, reloj, retiros
from app.nucleo.errores import ErrorAPI
from test_carrito import AHORA, filas, pg
from test_credenciales import claves, confirmar as preparar_pedido, leer

BASE = '/api/v1/comercios/me/validaciones-retiro'


def ruta(vid):
    return f'{BASE}/{vid}/confirmar'


def test_contrato():
    contrato = yaml.safe_load(Path('docs/openapi.yaml').read_text(encoding='utf-8'))
    for modelo in (ValidacionPorQR, ValidacionPorCodigo, VerificacionRetiro, EntregaConfirmada):
        assert set(modelo.model_fields) == set(contrato['components']['schemas'][modelo.__name__]['properties'])
    assert set(PedidoVerificado.model_fields) == set(contrato['components']['schemas']['VerificacionRetiro']['properties']['pedido']['properties'])
    for path in (BASE, ruta('{validacionId}')):
        assert app.openapi()['paths'][path]['post']['operationId'] == contrato['paths'][path[7:]]['post']['operationId']


@pytest.fixture
def simulado(monkeypatch, claves, firmar):
    cid, pid, uid, vid = uuid4(), uuid4(), uuid4(), uuid4()
    pedido = dict(id=pid, vecino_id=uid, comercio_id=cid, estado='CONFIRMADO', numero='P-20261203-0001',
        total_clp=2990, actualizado_at=AHORA, inicio_retiro_at=AHORA.replace(hour=19),
        limite_retiro_at=AHORA.replace(hour=20, minute=30), cierre_at=AHORA.replace(hour=21))
    credencial = dict(id=uuid4(), pedido_id=pid, comercio_id=cid, jti=uuid4(), clave_version=claves[2],
        emitida_at=AHORA, expira_at=AHORA+timedelta(hours=3), invalidada_at=None)
    validacion = dict(id=vid, comercio_id=cid, pedido_id=pid, credencial_id=credencial['id'],
                      resultado='VALIDA', creada_at=AHORA.replace(hour=19))
    local = dict(usuario_id=uuid4(), validacion_bloqueada_hasta=None)
    item = dict(id=uuid4(), bolsa_id=uuid4(), publicacion_id=uuid4(), nombre='Bolsa', categoria='Abarrotes',
        precio_clp=2990, valor_minimo_clp=9000, fin_at=AHORA.replace(hour=20, minute=15))
    estado = dict(fallos=0, credencial=credencial, validacion=validacion, ahora=AHORA.replace(hour=19), guardadas=[])
    conn = MagicMock()
    conn.__enter__.return_value = conn
    def ejecutar(query, params=None):
        q = ' '.join(query.split())
        result = MagicMock()
        if 'FROM salvabolsa.comercios' in q:
            result.fetchone.return_value = local
        elif 'FROM salvabolsa.credenciales_retiro' in q:
            result.fetchone.return_value = estado['credencial']
        elif 'count(*)' in q:
            result.fetchone.return_value = {'cantidad': estado['fallos']}
        elif q.startswith('INSERT INTO salvabolsa.validaciones_retiro'):
            estado['guardadas'].append(params)
            result.fetchone.return_value = dict(id=vid, resultado=params[4])
        elif 'FROM salvabolsa.validaciones_retiro' in q:
            result.fetchone.return_value = estado['validacion']
        elif 'FROM salvabolsa.pedidos' in q:
            result.fetchone.return_value = pedido
        elif 'FROM salvabolsa.vecinos' in q:
            result.fetchone.return_value = {'id': uid}
        elif 'FROM salvabolsa.usuarios' in q:
            result.fetchone.return_value = {'nombre': 'Camila Rojas'}
        elif 'FROM salvabolsa.detalles_pedido' in q:
            result.fetchall.return_value = [item]
        elif q.startswith('INSERT INTO salvabolsa.notificaciones'):
            result.fetchone.return_value = {'id': uuid4()}
        return result
    conn.execute.side_effect = ejecutar
    monkeypatch.setattr(psycopg, 'connect', lambda **kw: conn)
    monkeypatch.setattr(reloj, 'ahora', lambda c: estado['ahora'])
    return dict(conn=conn, estado=estado, pedido=pedido, local=local, cid=cid, vid=vid,
        headers=firmar(local['usuario_id'], cid), cliente=TestClient(app))


def verificar(s, metodo='QR'):
    cred = s['estado']['credencial']
    cuerpo = dict(metodo=metodo)
    cuerpo.update(qrToken=credenciales.firmar_qr(cred)) if metodo == 'QR' else cuerpo.update(codigoRespaldo='000007')
    return s['cliente'].post(BASE, headers=s['headers'], json=cuerpo)


@pytest.mark.parametrize('confirmacion', [False, True])
def test_autorizacion_y_forma(monkeypatch, firmar, confirmacion):
    conectar = MagicMock(side_effect=AssertionError('No debe conectar'))
    monkeypatch.setattr(psycopg, 'connect', conectar)
    cliente = TestClient(app)
    path = ruta(uuid4()) if confirmacion else BASE
    cuerpo = {} if confirmacion else dict(metodo='CODIGO_RESPALDO', codigoRespaldo='000007')
    assert cliente.post(path, json=cuerpo).status_code == 401
    assert cliente.post(path, json=cuerpo, headers=firmar(uuid4(), rol='VECINO')).status_code == 403
    headers = firmar(uuid4(), uuid4())
    if confirmacion:
        assert cliente.post(path, headers=headers).status_code == 400
        assert cliente.post(ruta('mal'), headers=headers | {'X-Idempotency-Key': str(uuid4())}).status_code == 400
        assert cliente.post(path, headers=headers | {'X-Idempotency-Key': 'mal'}).status_code == 400
    else:
        for dato in ({}, {'metodo': 'OTRO'}, {'metodo': 'QR', 'qrToken': 3},
                     {'metodo': 'CODIGO_RESPALDO', 'codigoRespaldo': '123'},
                     {'metodo': 'CODIGO_RESPALDO', 'codigoRespaldo': 123456},
                     {'metodo': 'QR', 'qrToken': 'secreto', 'extra': 'secreto'}):
            res = cliente.post(path, headers=headers, json=dato)
            assert res.status_code == 400 and 'secreto' not in res.text
    conectar.assert_not_called()


@pytest.mark.parametrize('metodo', ['QR', 'CODIGO_RESPALDO'])
def test_verificar_feliz(simulado, metodo):
    res = verificar(simulado, metodo)
    assert res.status_code == 200
    cuerpo = res.json()
    assert set(cuerpo) == set(VerificacionRetiro.model_fields)
    assert cuerpo['pedido']['vecinoNombre'] == 'Camila R.'
    assert cuerpo['pedido']['total'] == 2990
    assert cuerpo['pedido']['items'][0]['estadoBolsa'] == 'RESERVADA'
    assert cuerpo['metodo'] == metodo
    assert cuerpo['expiraEn'] == (simulado['estado']['ahora']+timedelta(seconds=120)).isoformat()
    assert simulado['estado']['guardadas'][0][4:6] == ('VALIDA', None)


@pytest.mark.parametrize('hora,minuto,segundo,micro,esperado', [
    (18,59,59,999999,422), (19,0,0,0,200), (20,30,0,0,200),
    (20,30,0,999000,200), (20,30,1,0,409)])
@pytest.mark.parametrize('confirmacion', [False, True])
def test_horario_ambas_rutas(simulado, monkeypatch, hora, minuto, segundo, micro, esperado, confirmacion):
    s = simulado
    s['estado']['ahora'] = AHORA.replace(hour=hora, minute=minuto, second=segundo, microsecond=micro)
    s['estado']['validacion']['creada_at'] = s['estado']['ahora'] - timedelta(seconds=1)
    if confirmacion:
        preparar_entrega_simulada(monkeypatch)
        res = s['cliente'].post(ruta(s['vid']), headers=s['headers'] | {'X-Idempotency-Key': str(uuid4())})
    else:
        res = verificar(s)
    assert res.status_code == esperado


def preparar_entrega_simulada(monkeypatch):
    monkeypatch.setattr(idempotencia, 'ejecutar', lambda conn, **kw: idempotencia.Respuesta(*kw['accion'](), False))
    monkeypatch.setattr(retiros.estados, 'retirar_pedido', lambda *args: None)
    monkeypatch.setattr(credenciales, 'invalidar', lambda *args, **kw: None)
    monkeypatch.setattr(movimientos, 'liquidar_retiro', lambda *args: None)
    monkeypatch.setattr(movimientos, 'saldo_disponible', lambda *args: 8423)


@pytest.mark.parametrize('segundos,esperado', [(119,200),(120,409)])
def test_vigencia_y_saldo(simulado, monkeypatch, segundos, esperado):
    preparar_entrega_simulada(monkeypatch)
    s = simulado
    s['estado']['ahora'] += timedelta(seconds=segundos)
    res = s['cliente'].post(ruta(s['vid']), headers=s['headers'] | {'X-Idempotency-Key': str(uuid4())})
    assert res.status_code == esperado
    if esperado == 200:
        assert set(res.json()) == set(EntregaConfirmada.model_fields)
        assert res.json()['saldoDisponible'] == 8423
        assert res.json()['montoLiberado'] == 2990
    else:
        assert res.json()['code'] == 'VALIDACION_EXPIRADA'


@pytest.mark.parametrize('confirmacion', [False, True])
@pytest.mark.parametrize('estado', ['RETIRADO','NO_RETIRADO','EN_CARRITO','ANULADO','CANCELADO_REEMBOLSO'])
def test_estados(simulado, monkeypatch, estado, confirmacion):
    s = simulado
    s['pedido']['estado'] = estado
    s['estado']['credencial']['invalidada_at'] = AHORA
    if confirmacion:
        preparar_entrega_simulada(monkeypatch)
        res = s['cliente'].post(ruta(s['vid']), headers=s['headers'] | {'X-Idempotency-Key': str(uuid4())})
    else:
        res = verificar(s)
        assert s['estado']['guardadas'][0][4] == 'RECHAZADA'
        assert s['conn'].__exit__.call_args.args == (None, None, None)
    assert res.status_code == 409
    assert res.json()['code'] == ('PEDIDO_YA_RETIRADO' if estado == 'RETIRADO' else 'TRANSICION_NO_PERMITIDA')
    if estado == 'RETIRADO':
        assert res.json()['details'][0]['valor'] == AHORA.isoformat()


@pytest.mark.parametrize('caso,codigo,status', [
    ('alterado','CREDENCIAL_NO_ENCONTRADA',404), ('inexistente','CREDENCIAL_NO_ENCONTRADA',404),
    ('otro','PEDIDO_DE_OTRO_COMERCIO',403), ('vencido','CREDENCIAL_VENCIDA',409),
    ('rotado','CREDENCIAL_VENCIDA',409)])
def test_rechazos_guardados_y_privados(simulado, caso, codigo, status):
    s = simulado
    if caso == 'otro':
        s['estado']['credencial']['comercio_id'] = uuid4()
        s['estado']['credencial']['expira_at'] = AHORA + timedelta(seconds=1)
    elif caso == 'vencido':
        s['estado']['credencial']['expira_at'] = AHORA + timedelta(seconds=1)
    elif caso == 'rotado':
        s['estado']['credencial']['invalidada_at'] = AHORA
    if caso in ('alterado','inexistente'):
        s['estado']['credencial'] = None
        res = s['cliente'].post(BASE, headers=s['headers'], json=dict(metodo='QR', qrToken='alterado')) if caso == 'alterado' else verificar(s, 'CODIGO_RESPALDO')
    else:
        res = verificar(s)
    assert (res.status_code, res.json()['code']) == (status,codigo)
    assert s['estado']['guardadas'][0][4:6] == ('RECHAZADA',codigo)
    assert s['conn'].__exit__.call_args.args == (None,None,None)
    if caso == 'otro':
        assert res.json()['details'] == []
        assert s['estado']['guardadas'][0][1:3] == (None,None)
        assert str(s['pedido']['id']) not in res.text


@pytest.mark.parametrize('fallos,status', [(8,404),(9,429)])
def test_noveno_decimo(simulado, fallos, status):
    s = simulado
    s['estado'].update(fallos=fallos, credencial=None)
    res = verificar(s, 'CODIGO_RESPALDO')
    assert res.status_code == status
    if status == 429:
        assert res.headers['Retry-After'] == '900'
        assert s['estado']['guardadas'][0][5] == 'VALIDACION_BLOQUEADA'
    else:
        assert res.json()['details'][0]['valor'] == '1'


def test_bloqueado_no_revisa_ni_cuenta(simulado, monkeypatch):
    s = simulado
    s['local']['validacion_bloqueada_hasta'] = s['estado']['ahora'] + timedelta(seconds=31)
    buscar = MagicMock(side_effect=AssertionError('No revisar'))
    monkeypatch.setattr(retiros, 'buscar_credencial', buscar)
    res = verificar(s)
    assert res.status_code == 429 and res.headers['Retry-After'] == '31'
    assert not s['estado']['guardadas']
    buscar.assert_not_called()


@pytest.mark.parametrize('ajeno', [False,True])
def test_confirmar_404_403(simulado, monkeypatch, ajeno):
    s = simulado
    preparar_entrega_simulada(monkeypatch)
    if ajeno:
        s['estado']['validacion']['comercio_id'] = uuid4()
    else:
        s['estado']['validacion'] = None
    res = s['cliente'].post(ruta(s['vid']), headers=s['headers'] | {'X-Idempotency-Key': str(uuid4())})
    assert res.status_code == (403 if ajeno else 404)
    assert res.json()['details'] == []


@pytest.fixture
def entrega(pg, claves, monkeypatch, firmar):
    monkeypatch.setattr(credenciales.secrets, 'randbelow', lambda n: 7)
    pid = preparar_pedido(pg)
    with pg['conectar']() as conn:
        conn.execute("""UPDATE salvabolsa.pedidos SET inicio_retiro_at=%s, limite_retiro_at=%s,
            cierre_at=%s WHERE id=%s""", (AHORA.replace(hour=19), AHORA.replace(hour=20,minute=30),
            AHORA.replace(hour=21), pid))
        conn.execute("UPDATE salvabolsa.usuarios SET nombre='Camila Rojas' WHERE id=%s", (pg['vecino'],))
        pedido = conn.execute('SELECT * FROM salvabolsa.pedidos WHERE id=%s', (pid,)).fetchone()
        pago = conn.execute("""INSERT INTO salvabolsa.pagos
            (pedido_id,proveedor,idempotencia,monto_clp,estado,aplicado,vence_at,aprobado_at)
            VALUES (%s,'PRUEBA',%s,%s,'APROBADO',true,%s,%s) RETURNING id""",
            (pid,uuid4(),pedido['total_clp'],AHORA+timedelta(minutes=10),AHORA)).fetchone()
        movimientos.registrar(conn, hecho=f'prueba:{pid}', comercio_id=pedido['comercio_id'],
            monto=pedido['total_clp'], origen='EXTERNO', destino='EN_CUSTODIA', pago_id=pago['id'])
        uid = conn.execute('SELECT usuario_id FROM salvabolsa.comercios WHERE id=%s',
                           (pedido['comercio_id'],)).fetchone()['usuario_id']
    datos = leer(pg,pid).json()
    tiempo = [AHORA.replace(hour=19)]
    monkeypatch.setattr(reloj, 'ahora', lambda c: tiempo[0])
    headers = firmar(uid,pedido['comercio_id'])
    def verificar_pg(metodo='QR', cuerpo=None, otros_headers=None):
        cuerpo = cuerpo or (dict(metodo='QR',qrToken=datos['qrToken']) if metodo=='QR'
                            else dict(metodo=metodo,codigoRespaldo=datos['codigoRespaldo']))
        return pg['cliente'].post(BASE,json=cuerpo,headers=otros_headers or headers)
    def entregar_pg(vid, clave=None, otros_headers=None):
        return pg['cliente'].post(ruta(vid),headers=(otros_headers or headers) | {'X-Idempotency-Key': str(clave or uuid4())})
    return dict(pg=pg,pid=pid,cid=pedido['comercio_id'],datos=datos,tiempo=tiempo,
                verificar=verificar_pg,confirmar=entregar_pg,headers=headers)


def comprobar_entrega(e):
    pg,pid = e['pg'],e['pid']
    assert filas(pg,'SELECT estado FROM salvabolsa.pedidos WHERE id=%s',(pid,))[0]['estado']=='RETIRADO'
    assert {f['estado'] for f in filas(pg,"""SELECT r.estado FROM salvabolsa.reservas r
        JOIN salvabolsa.detalles_pedido d ON d.id=r.detalle_id WHERE d.pedido_id=%s""",(pid,))} == {'RETIRADA'}
    assert {f['estado'] for f in filas(pg,"""SELECT b.estado FROM salvabolsa.bolsas b
        JOIN salvabolsa.reservas r ON r.bolsa_id=b.id JOIN salvabolsa.detalles_pedido d ON d.id=r.detalle_id
        WHERE d.pedido_id=%s""",(pid,))} == {'RETIRADA'}
    liquidaciones=filas(pg,'SELECT * FROM salvabolsa.liquidaciones WHERE pedido_id=%s',(pid,))
    assert len(liquidaciones)==1
    assert (liquidaciones[0]['tipo'],liquidaciones[0]['comercio_clp'],liquidaciones[0]['vecino_clp'])==('RETIRO',2990,0)
    assert len(filas(pg,"SELECT * FROM salvabolsa.movimientos_financieros WHERE destino='DISPONIBLE'"))==1
    assert len(filas(pg,"SELECT * FROM salvabolsa.notificaciones WHERE pedido_id=%s AND tipo='RETIRO_CONFIRMADO'",(pid,)))==1
    assert filas(pg,'SELECT invalidada_at FROM salvabolsa.credenciales_retiro WHERE pedido_id=%s',(pid,))[0]['invalidada_at'] is not None
    auditorias=filas(pg,'SELECT * FROM salvabolsa.auditoria')
    assert e['datos']['qrToken'] not in str(auditorias) and e['datos']['codigoRespaldo'] not in str(auditorias)
    assert {'pedidos','reservas','bolsas','credenciales_retiro','validaciones_retiro','liquidaciones','movimientos_financieros','notificaciones'} <= {a['entidad'] for a in auditorias}


@pytest.mark.parametrize('metodo',['QR','CODIGO_RESPALDO'])
def test_pg_entrega_idempotencia_y_uso_unico(entrega, metodo):
    e=entrega
    ver=e['verificar'](metodo)
    assert ver.status_code==200 and ver.json()['pedido']['vecinoNombre']=='Camila R.'
    vid=ver.json()['validacionId']
    clave=uuid4()
    primera=e['confirmar'](vid,clave)
    assert primera.status_code==200 and primera.json()['saldoDisponible']==2990
    repetida=e['confirmar'](vid,clave)
    assert repetida.json()==primera.json() and repetida.headers['X-Idempotency-Replayed']=='true'
    otra=e['confirmar'](vid)
    assert otra.status_code==409 and otra.json()['code']=='PEDIDO_YA_RETIRADO'
    usado=e['verificar'](metodo)
    assert usado.status_code==409 and usado.json()['code']=='PEDIDO_YA_RETIRADO'
    comprobar_entrega(e)


@pytest.mark.parametrize('misma_validacion',[False,True])
@pytest.mark.parametrize('misma_clave',[False,True])
def test_pg_confirmaciones_simultaneas(entrega, misma_validacion, misma_clave):
    e=entrega
    uno=e['verificar']().json()['validacionId']
    dos=uno if misma_validacion or misma_clave else e['verificar']().json()['validacionId']
    clave=uuid4()
    barrera=Barrier(2)
    def accion(par):
        barrera.wait(timeout=10)
        return e['confirmar'](*par)
    with ThreadPoolExecutor(max_workers=2) as executor:
        resultados=list(executor.map(accion,[(uno,clave),(dos,clave if misma_clave else uuid4())]))
    assert sorted(r.status_code for r in resultados)==([200,200] if misma_clave else [200,409])
    if not misma_clave:
        assert next(r for r in resultados if r.status_code==409).json()['code']=='PEDIDO_YA_RETIRADO'
    comprobar_entrega(e)


def test_pg_fallos_bloqueo_y_reinicio(entrega):
    e=entrega
    def fallar():
        return e['verificar'](cuerpo=dict(metodo='CODIGO_RESPALDO',codigoRespaldo='999999'))
    for i in range(9):
        res=fallar()
        assert res.status_code==404 and res.json()['details'][0]['valor']==str(9-i)
    assert fallar().status_code==429
    assert len(filas(e['pg'],'SELECT id FROM salvabolsa.validaciones_retiro'))==10
    assert e['verificar']().status_code==429
    assert len(filas(e['pg'],'SELECT id FROM salvabolsa.validaciones_retiro'))==10
    e['tiempo'][0]+=timedelta(minutes=15)
    assert fallar().json()['details'][0]['valor']=='9'
    assert e['verificar']().status_code==200
    assert len(filas(e['pg'],"SELECT id FROM salvabolsa.auditoria WHERE accion='BLOQUEAR_VALIDACION_RETIRO'"))==1


def test_pg_fallos_simultaneos(entrega):
    e=entrega
    for _ in range(8):
        assert e['verificar'](cuerpo=dict(metodo='QR',qrToken='alterado')).status_code==404
    barrera=Barrier(3)
    def fallar(_):
        barrera.wait(timeout=10)
        return e['verificar'](cuerpo=dict(metodo='QR',qrToken='alterado'))
    with ThreadPoolExecutor(max_workers=3) as executor:
        respuestas=list(executor.map(fallar,range(3)))
    assert sorted(r.status_code for r in respuestas)==[404,429,429]
    assert len(filas(e['pg'],'SELECT id FROM salvabolsa.validaciones_retiro'))==10


def test_pg_fallos_antiguos_y_forma_no_cuentan(entrega):
    e=entrega
    for _ in range(9):
        e['verificar'](cuerpo=dict(metodo='QR',qrToken='alterado'))
    e['tiempo'][0]+=timedelta(minutes=5,microseconds=1)
    for _ in range(10):
        assert e['verificar'](cuerpo=dict(metodo='CODIGO_RESPALDO',codigoRespaldo='123')).status_code==400
    res=e['verificar'](cuerpo=dict(metodo='QR',qrToken='alterado'))
    assert res.status_code==404 and res.json()['details'][0]['valor']=='9'
    assert len(filas(e['pg'],'SELECT id FROM salvabolsa.validaciones_retiro'))==10


@pytest.mark.parametrize('confirmacion',[False,True])
@pytest.mark.parametrize('h,m,s,us,status',[(18,59,59,999999,422),(19,0,0,0,200),
    (20,30,0,0,200),(20,30,0,999000,200),(20,30,1,0,409)])
def test_pg_limites(entrega,confirmacion,h,m,s,us,status):
    e=entrega
    instante=AHORA.replace(hour=h,minute=m,second=s,microsecond=us)
    if confirmacion:
        ver=e['verificar']()
        vid=ver.json()['validacionId']
        with e['pg']['conectar']() as conn:
            conn.execute('UPDATE salvabolsa.validaciones_retiro SET creada_at=%s WHERE id=%s',
                         (instante-timedelta(seconds=1),UUID(vid)))
    e['tiempo'][0]=instante
    res=e['confirmar'](vid) if confirmacion else e['verificar']()
    assert res.status_code==status


@pytest.mark.parametrize('segundos,status',[(119,200),(120,409)])
def test_pg_expiracion_validacion(entrega,segundos,status):
    e=entrega
    vid=e['verificar']().json()['validacionId']
    e['tiempo'][0]+=timedelta(seconds=segundos)
    res=e['confirmar'](vid)
    assert res.status_code==status
    if status==409:
        assert res.json()['code']=='VALIDACION_EXPIRADA'


@pytest.mark.parametrize('rotada',[False,True])
@pytest.mark.parametrize('metodo',['QR','CODIGO_RESPALDO'])
def test_pg_vencida_rotada(entrega,monkeypatch,rotada,metodo):
    e=entrega
    with e['pg']['conectar']() as conn:
        if rotada:
            retiros.carrito.vecino_existente(conn,e['pg']['vecino'],bloquear=True)
            pedido=conn.execute('SELECT * FROM salvabolsa.pedidos WHERE id=%s FOR UPDATE',(e['pid'],)).fetchone()
            credenciales.invalidar(conn,e['pid'],e['tiempo'][0])
            monkeypatch.setattr(credenciales.secrets,'randbelow',lambda n: 8)
            credenciales.emitir(conn,pedido,e['tiempo'][0])
        else:
            conn.execute('UPDATE salvabolsa.credenciales_retiro SET expira_at=%s WHERE pedido_id=%s',
                         (e['tiempo'][0],e['pid']))
    res=e['verificar'](metodo)
    assert res.status_code==409 and res.json()['code']=='CREDENCIAL_VENCIDA'


@pytest.mark.parametrize('metodo', ['QR', 'CODIGO_RESPALDO'])
@pytest.mark.parametrize('rotada', [False, True], ids=['vence', 'rota'])
def test_pg_confirmar_requiere_credencial_vigente(entrega, monkeypatch, metodo, rotada):
    e = entrega
    pg, pid = e['pg'], e['pid']
    vence = e['tiempo'][0] + timedelta(minutes=1)
    if not rotada:
        with pg['conectar']() as conn:
            conn.execute('UPDATE salvabolsa.credenciales_retiro SET expira_at=%s WHERE pedido_id=%s',
                         (vence, pid))

    verificacion = e['verificar'](metodo)
    assert verificacion.status_code == 200
    vid = UUID(verificacion.json()['validacionId'])
    e['tiempo'][0] = vence
    if rotada:
        with pg['conectar']() as conn:
            retiros.carrito.vecino_existente(conn, pg['vecino'], bloquear=True)
            pedido = conn.execute('SELECT * FROM salvabolsa.pedidos WHERE id=%s FOR UPDATE',
                                  (pid,)).fetchone()
            credenciales.invalidar(conn, pid, vence)
            monkeypatch.setattr(credenciales.secrets, 'randbelow', lambda n: 8)
            credenciales.emitir(conn, pedido, vence)

    res = e['confirmar'](vid)
    assert res.status_code == 409
    assert res.json()['code'] == 'CREDENCIAL_VENCIDA'
    assert filas(pg, 'SELECT estado FROM salvabolsa.pedidos WHERE id=%s', (pid,))[0]['estado'] == 'CONFIRMADO'
    assert filas(pg, 'SELECT resultado FROM salvabolsa.validaciones_retiro WHERE id=%s', (vid,))[0]['resultado'] == 'VALIDA'
    assert not filas(pg, 'SELECT id FROM salvabolsa.liquidaciones WHERE pedido_id=%s', (pid,))


def test_pg_otro_comercio_y_ajeno(entrega,firmar):
    e=entrega
    cid,_=e['pg']['nuevo_comercio']()
    uid=filas(e['pg'],'SELECT usuario_id FROM salvabolsa.comercios WHERE id=%s',(cid,))[0]['usuario_id']
    headers=firmar(uid,cid)
    for metodo,status in [('QR',403),('CODIGO_RESPALDO',404)]:
        res=e['verificar'](metodo,otros_headers=headers)
        assert res.status_code==status and str(e['pid']) not in res.text and 'Camila' not in res.text
    vid=e['verificar']().json()['validacionId']
    assert e['confirmar'](vid,otros_headers=headers).json()['code']=='RECURSO_AJENO'
    assert e['confirmar'](uuid4()).status_code==404


@pytest.mark.parametrize('punto',['CREDENCIAL_INVALIDADA','LIQUIDAR_RETIRO','PROGRAMAR_NOTIFICACION'])
def test_pg_fallo_revierte_todo(entrega,monkeypatch,punto):
    e=entrega
    vid=e['verificar']().json()['validacionId']
    tablas=('pedidos','reservas','bolsas','credenciales_retiro','validaciones_retiro',
            'liquidaciones','movimientos_financieros','notificaciones','auditoria','idempotencia')
    def snapshot():
        return {t:sorted((repr(f) for f in filas(e['pg'],f'SELECT * FROM salvabolsa.{t}'))) for t in tablas}
    antes=snapshot()
    registrar=auditoria.registrar
    def fallar(*args,**kwargs):
        if kwargs['accion']==punto:
            raise RuntimeError('Fallo de prueba')
        return registrar(*args,**kwargs)
    monkeypatch.setattr(auditoria,'registrar',fallar)
    with pytest.raises(RuntimeError):
        e['confirmar'](vid)
    assert snapshot()==antes


@pytest.mark.parametrize('cierre_primero',[False,True])
def test_pg_arbitraje_con_cierre_por_bloqueo(entrega,cierre_primero):
    """Simula la transición del cierre bajo el mismo protocolo vecino/pedido."""
    e=entrega
    vid=e['verificar']().json()['validacionId']
    adquirido,competidor=Event(),Event()
    def cierre(primero):
        with e['pg']['conectar']() as conn:
            if not primero:
                assert adquirido.wait(10)
                competidor.set()
            retiros.carrito.vecino_existente(conn,e['pg']['vecino'],bloquear=True)
            pedido=conn.execute('SELECT * FROM salvabolsa.pedidos WHERE id=%s FOR UPDATE',(e['pid'],)).fetchone()
            if primero:
                adquirido.set()
                assert competidor.wait(10)
            if pedido['estado']=='CONFIRMADO':
                retiros.estados.cambiar_pedido(conn,pedido,e['tiempo'][0],'NO_RETIRADO')
                return 'NO_RETIRADO'
            return pedido['estado']
    def entrega_bloqueada(primero):
        # Ejecuta el mismo servicio, manteniendo el bloqueo mientras llega el cierre.
        with e['pg']['conectar']() as conn:
            if primero:
                retiros.carrito.vecino_existente(conn,e['pg']['vecino'],bloquear=True)
                adquirido.set()
                assert competidor.wait(10)
            else:
                assert adquirido.wait(10)
                competidor.set()
            return retiros.confirmar(conn,e['cid'],UUID(vid),uuid4())
    with ThreadPoolExecutor(max_workers=2) as executor:
        futuro_cierre=executor.submit(cierre,cierre_primero)
        futuro_entrega=executor.submit(entrega_bloqueada,not cierre_primero)
        if cierre_primero:
            assert futuro_cierre.result(timeout=20)=='NO_RETIRADO'
            with pytest.raises(ErrorAPI) as exc:
                futuro_entrega.result(timeout=20)
            assert exc.value.codigo=='TRANSICION_NO_PERMITIDA'
            assert filas(e['pg'],'SELECT id FROM salvabolsa.liquidaciones')==[]
        else:
            assert futuro_entrega.result(timeout=20).estado==200
            assert futuro_cierre.result(timeout=20)=='RETIRADO'
            comprobar_entrega(e)


def test_reintento_no_duplica_intento(simulado,monkeypatch):
    s=simulado
    ejecutar=s['conn'].execute.side_effect
    conflictos=[True]
    def ocupado(query,params=None):
        if 'FOR KEY SHARE NOWAIT' in query and conflictos:
            conflictos.pop()
            raise psycopg.errors.LockNotAvailable('Recurso ocupado')
        return ejecutar(query,params)
    s['conn'].execute.side_effect=ocupado
    monkeypatch.setattr(retiros,'sleep',lambda segundos: None)
    assert verificar(s).status_code==200
    assert len(s['estado']['guardadas'])==1
    assert s['conn'].transaction.call_count==2
    salidas=s['conn'].transaction.return_value.__exit__.call_args_list
    assert salidas[0].args[0] is psycopg.errors.LockNotAvailable
    assert salidas[1].args==(None,None,None)


def test_pg_verificacion_con_entrega_sin_bloqueo_cruzado(entrega,monkeypatch):
    e=entrega
    vid=e['verificar']().json()['validacionId']
    ocupado=Event()
    dormir=retiros.sleep
    def reintentar(segundos):
        ocupado.set()
        dormir(segundos)
    monkeypatch.setattr(retiros,'sleep',reintentar)
    with ThreadPoolExecutor(max_workers=1) as executor:
        with e['pg']['conectar']() as conn:
            retiros.carrito.vecino_existente(conn,e['pg']['vecino'],bloquear=True)
            futuro=executor.submit(e['verificar'])
            assert ocupado.wait(10)
            assert retiros.confirmar(conn,e['cid'],UUID(vid),uuid4()).estado==200
        res=futuro.result(timeout=20)
    assert res.status_code==409 and res.json()['code']=='PEDIDO_YA_RETIRADO'
    comprobar_entrega(e)
