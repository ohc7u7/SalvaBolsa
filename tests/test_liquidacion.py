from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import psycopg
import pytest
import yaml
from fastapi.testclient import TestClient

from app.controladores import internas as rutas_internas
from app.integraciones import pasarela
from app.jobs import planificador
from app.main import app
from app.servicios import auditoria, liquidacion, movimientos, reembolsos, reloj
from app.nucleo.errores import ErrorAPI
from test_carrito import AHORA, filas, pg
from test_credenciales import claves, confirmar
from test_retiros import entrega

RUTA = '/api/v1/internal/procesos/cierre/liquidar-no-retiro'
HEADERS = {'X-Scheduler-Key': 'servicio-prueba'}


@pytest.mark.parametrize('total,pct,esperado', [
    (2990,30,(2093,897)), (1995,30,(1396,599)), (1,30,(1,0)),
    (2990,0,(2990,0)), (2990,100,(0,2990)), (1995,33,(1337,658)),
    (2990,Decimal('33.33'),(1993,997)), (1,50,(0,1))])
def test_reparto(total, pct, esperado):
    assert liquidacion.repartir(total, pct) == esperado


@pytest.mark.parametrize('pct', [0,30,33,100,Decimal('33.33')])
def test_conservacion_1_a_2000(pct):
    for total in range(1,2001):
        comercio, vecino = liquidacion.repartir(total,pct)
        assert type(comercio) is int and type(vecino) is int
        assert comercio >= 0 and vecino >= 0 and comercio + vecino == total


@pytest.mark.parametrize('total,pct', [(True,30),(1.0,30),(0,30),(1,30.0),
    (1,-1),(1,101),(1,Decimal('NaN'))])
def test_dinero_invalido(total,pct):
    with pytest.raises(ValueError):
        liquidacion.repartir(total,pct)


@pytest.fixture
def cliente(monkeypatch):
    monkeypatch.setenv('SALVABOLSA_SCHEDULER_KEY', HEADERS['X-Scheduler-Key'])
    monkeypatch.setattr(psycopg,'connect',MagicMock(side_effect=AssertionError('No conectar')))
    return TestClient(app)


def test_autenticacion(cliente, firmar):
    # schedulerKey no tiene roles: las sesiones de ambos roles carecen de esta credencial.
    for headers in ({}, {'X-Scheduler-Key':'incorrecta'}, firmar(uuid4(),rol='VECINO'),
                    firmar(uuid4(),uuid4()), list(HEADERS.items())*2):
        res = cliente.post(RUTA,headers=headers)
        assert res.status_code == 401 and res.json()['code'] == 'NO_AUTENTICADO'
    psycopg.connect.assert_not_called()


@pytest.mark.parametrize('cuerpo', [{'comercioId':'mal'}, {'comercioId':None}, [], 42])
def test_esquema(cliente,cuerpo):
    assert cliente.post(RUTA,headers=HEADERS,json=cuerpo).status_code == 400
    psycopg.connect.assert_not_called()


def test_ruta_contrato(cliente,monkeypatch):
    assert liquidacion.liquidar_no_retiro in planificador.TAREAS
    assert reembolsos.enviar_pendientes in planificador.TAREAS
    resultado = dict(ejecutadoEn=AHORA,comerciosProcesados=0,liquidaciones=[],totalCompensado=0,totalReembolsado=0)
    servicio = MagicMock(return_value=resultado)
    monkeypatch.setattr(liquidacion,'liquidar_no_retiro',servicio)
    for cuerpo in (None,{}, {'comercioId':str(uuid4())}):
        res = cliente.post(RUTA,headers=HEADERS,json=cuerpo)
        assert res.status_code == 200 and res.json() == resultado | {'ejecutadoEn':AHORA.isoformat()}
        servicio.assert_called_with(UUID(cuerpo['comercioId']) if cuerpo else None)
    contrato = yaml.safe_load(Path('docs/openapi.yaml').read_text(encoding='utf-8'))
    for nombre in ('CierreNoRetiroRequest','LiquidacionNoRetiro','ResultadoCierreNoRetiro'):
        assert set(getattr(rutas_internas,nombre).model_fields) == set(contrato['components']['schemas'][nombre]['properties'])
    ruta = app.openapi()['paths'][RUTA]['post']
    assert ruta['operationId'] == 'ejecutarCierreNoRetiro'
    assert ruta['security'] == [{'schedulerKey':[]}]


@pytest.mark.parametrize('status,codigo', [(404,'RECURSO_NO_ENCONTRADO'),(409,'TRANSICION_NO_PERMITIDA')])
def test_errores_ruta(cliente,monkeypatch,status,codigo):
    monkeypatch.setattr(liquidacion,'liquidar_no_retiro',MagicMock(side_effect=ErrorAPI(status,codigo,'Error')))
    res = cliente.post(RUTA,headers=HEADERS)
    assert res.status_code == status and res.json()['code'] == codigo


def test_error_privado(cliente,monkeypatch):
    monkeypatch.setattr(liquidacion,'liquidar_no_retiro',MagicMock(side_effect=RuntimeError('dato privado')))
    res = cliente.post(RUTA,headers=HEADERS)
    assert res.status_code == 500 and 'dato privado' not in res.text


def test_comercio_inexistente(cliente,monkeypatch):
    conn = MagicMock()
    conn.__enter__.return_value = conn
    conn.execute.return_value.fetchone.return_value = None
    monkeypatch.setattr(psycopg,'connect',lambda **kw:conn)
    monkeypatch.setattr(reloj,'ahora',lambda c:AHORA)
    assert cliente.post(RUTA,headers=HEADERS,json={'comercioId':str(uuid4())}).status_code == 404


@pytest.mark.parametrize('pct,total', [(30,2990),(30,1),(0,2990),(100,2990),(Decimal('33.33'),2990)])
def test_liquidacion_sin_base(cliente,monkeypatch,pct,total):
    pedido = dict(id=uuid4(),vecino_id=uuid4(),comercio_id=uuid4(),politica_id=uuid4(),
        estado='CONFIRMADO',cierre_at=AHORA,numero='P-PRUEBA',total_clp=total)
    pago = dict(id=uuid4(),monto_clp=total,proveedor='PRUEBA')
    lid = uuid4()
    conn = MagicMock()
    consultas = []
    def consultar(sql,params=None):
        consultas.append((sql,params))
        cursor = MagicMock()
        if 'FROM salvabolsa.vecinos' in sql:
            cursor.fetchone.return_value = {'id':pedido['vecino_id']}
        elif 'FROM salvabolsa.pedidos' in sql:
            cursor.fetchone.return_value = pedido
        elif 'FROM salvabolsa.politicas_negocio' in sql:
            cursor.fetchone.return_value = {'reembolso_no_retiro_pct':pct}
        elif 'FROM salvabolsa.pagos' in sql:
            cursor.fetchone.return_value = pago
        elif 'INSERT INTO salvabolsa.liquidaciones' in sql:
            cursor.fetchone.return_value = {'id':lid}
        elif 'INSERT INTO salvabolsa.notificaciones' in sql:
            cursor.fetchone.return_value = {'id':uuid4()}
        return cursor
    conn.execute.side_effect = consultar
    monkeypatch.setattr(reloj,'ahora',lambda c:AHORA)
    cambiar, invalidar, compensar, crear = [MagicMock() for _ in range(4)]
    monkeypatch.setattr(liquidacion.estados,'no_retirar_pedido',cambiar)
    monkeypatch.setattr(liquidacion.credenciales,'invalidar',invalidar)
    monkeypatch.setattr(movimientos,'compensar_no_retiro',compensar)
    monkeypatch.setattr(reembolsos,'crear',crear)
    resultado = liquidacion.liquidar_pedido(conn,pedido)
    comercio, vecino = liquidacion.repartir(total,pct)
    cambiar.assert_called_once_with(conn,pedido,AHORA)
    invalidar.assert_called_once_with(conn,pedido['id'],AHORA)
    compensar.assert_called_once_with(conn,pedido,pago['id'],lid,comercio)
    if vecino:
        crear.assert_called_once_with(conn,pago,vecino,'NO_RETIRO',lid)
    else:
        crear.assert_not_called()
    assert 'vecinos' in consultas[0][0] and 'pedidos' in consultas[1][0]
    assert all('FOR UPDATE SKIP LOCKED' in q for q,_ in consultas[:2])
    insert = next(p for q,p in consultas if 'INSERT INTO salvabolsa.liquidaciones' in q)
    assert insert[2:6] == (total,comercio,vecino,pct)
    monkeypatch.setattr(liquidacion,'liquidar_no_retiro',lambda cid:dict(ejecutadoEn=AHORA,
        comerciosProcesados=1,liquidaciones=[resultado],totalCompensado=comercio,totalReembolsado=vecino))
    res = cliente.post(RUTA,headers=HEADERS)
    assert res.status_code == 200
    dato, = res.json()['liquidaciones']
    assert ('estadoReembolso' in dato) == (vecino > 0)
    assert dato['porcentajeReembolso'] == int(Decimal(pct).quantize(Decimal(1),rounding='ROUND_HALF_UP'))


@pytest.mark.parametrize('caso',['vecino_bloqueado','pedido_bloqueado','retirado','antes'])
def test_recomprobar_bajo_bloqueo(monkeypatch,caso):
    pedido = dict(id=uuid4(),vecino_id=uuid4(),estado='CONFIRMADO',cierre_at=AHORA)
    if caso == 'retirado':
        pedido['estado'] = 'RETIRADO'
    if caso == 'antes':
        pedido['cierre_at'] += timedelta(seconds=1)
    conn = MagicMock()
    respuestas = [None if caso == 'vecino_bloqueado' else {'id':pedido['vecino_id']},
                  None if caso == 'pedido_bloqueado' else pedido]
    conn.execute.return_value.fetchone.side_effect = respuestas
    monkeypatch.setattr(reloj,'ahora',lambda c:AHORA)
    assert liquidacion.liquidar_pedido(conn,pedido) is None
    assert all(c.args[0].startswith('SELECT') for c in conn.execute.call_args_list)


@pytest.mark.parametrize('segundos',[-1,0])
def test_corte_del_pedido_prevalece(monkeypatch,segundos):
    conn = MagicMock()
    conn.execute.return_value.fetchone.side_effect = [
        {'cierre_habitual':AHORA.replace(hour=23).time()}, {'cierre':AHORA}]
    if segundos < 0:
        with pytest.raises(ErrorAPI) as exc:
            liquidacion.comprobar_cierre(conn,uuid4(),AHORA+timedelta(seconds=segundos))
        assert exc.value.estado == 409
    else:
        liquidacion.comprobar_cierre(conn,uuid4(),AHORA)


@pytest.fixture
def cerrado(entrega,monkeypatch):
    entrega['tiempo'][0] = AHORA.replace(hour=21)
    monkeypatch.setenv('SALVABOLSA_SCHEDULER_KEY',HEADERS['X-Scheduler-Key'])
    monkeypatch.setenv('SALVABOLSA_PASARELA','simulador')
    return entrega


def ejecutar(e):
    return e['pg']['cliente'].post(RUTA,headers=HEADERS,json={'comercioId':str(e['cid'])})


def test_pg_cierre_exacto_repeticion_y_auditoria(cerrado):
    e = cerrado
    e['tiempo'][0] -= timedelta(seconds=1)
    assert ejecutar(e).status_code == 409
    assert not filas(e['pg'],'SELECT * FROM salvabolsa.liquidaciones')
    e['tiempo'][0] += timedelta(seconds=1)
    res = ejecutar(e)
    assert res.status_code == 200, res.text
    datos = res.json()
    assert (datos['totalCompensado'],datos['totalReembolsado'],datos['comerciosProcesados']) == (2093,897,1)
    assert datos['liquidaciones'][0]['estadoReembolso'] == 'SOLICITADO'
    assert ejecutar(e).json()['liquidaciones'] == []
    assert filas(e['pg'],'SELECT estado FROM salvabolsa.pedidos') == [{'estado':'NO_RETIRADO'}]
    assert filas(e['pg'],'SELECT estado FROM salvabolsa.reservas') == [{'estado':'NO_RETIRADA'}]
    assert filas(e['pg'],"SELECT estado FROM salvabolsa.bolsas WHERE estado<>'DISPONIBLE'") == [{'estado':'EXPIRADA'}]
    assert filas(e['pg'],'SELECT invalidada_at FROM salvabolsa.credenciales_retiro')[0]['invalidada_at'] == e['tiempo'][0]
    audit = filas(e['pg'],'SELECT * FROM salvabolsa.auditoria')
    assert {'pedidos','reservas','bolsas','credenciales_retiro','liquidaciones','movimientos_financieros',
            'reembolsos','operaciones_pasarela','notificaciones'} <= {a['entidad'] for a in audit}
    assert e['datos']['codigoRespaldo'] not in str(audit) and e['datos']['qrToken'] not in str(audit)


@pytest.mark.parametrize('pct,total', [(0,2990),(100,2990),(33,1995),(Decimal('33.33'),2990),(Decimal('33.50'),2990),(30,1)])
def test_pg_politica_del_pedido(cerrado,pct,total):
    e = cerrado
    with e['pg']['conectar']() as conn:
        pol = conn.execute("""INSERT INTO salvabolsa.politicas_negocio
            (vigente_desde,reembolso_no_retiro_pct,regla_credencial_comercial)
            VALUES (%s,%s,'prueba') RETURNING id""",(AHORA+timedelta(days=1),pct)).fetchone()['id']
        conn.execute('UPDATE salvabolsa.pedidos SET politica_id=%s,total_clp=%s WHERE id=%s',(pol,total,e['pid']))
        conn.execute('UPDATE salvabolsa.pagos SET monto_clp=%s WHERE pedido_id=%s',(total,e['pid']))
    res = ejecutar(e)
    assert res.status_code == 200, res.text
    dato, = res.json()['liquidaciones']
    comercio, vecino = liquidacion.repartir(total,pct)
    assert (dato['compensacionComercio'],dato['reembolsoVecino']) == (comercio,vecino)
    assert dato['porcentajeReembolso'] == int(Decimal(pct).quantize(Decimal(1),rounding='ROUND_HALF_UP'))
    assert dato['porcentajeComercio'] + dato['porcentajeReembolso'] == 100
    assert ('estadoReembolso' in dato) == (vecino > 0)
    assert len(filas(e['pg'],'SELECT * FROM salvabolsa.reembolsos')) == int(vecino > 0)
    assert len(filas(e['pg'],"SELECT * FROM salvabolsa.movimientos_financieros WHERE destino='DISPONIBLE'")) == int(comercio > 0)
    assert filas(e['pg'],'SELECT reembolso_pct FROM salvabolsa.liquidaciones')[0]['reembolso_pct'] == Decimal(pct)


def simultaneas(*acciones):
    barrera = Barrier(len(acciones))
    def correr(accion):
        barrera.wait(timeout=10)
        return accion()
    with ThreadPoolExecutor(max_workers=len(acciones)) as pool:
        futuros = [pool.submit(correr,a) for a in acciones]
        return [f.result(timeout=30) for f in futuros]


def test_pg_dos_cierres(cerrado):
    resultados = simultaneas(liquidacion.liquidar_no_retiro,liquidacion.liquidar_no_retiro)
    assert sum(len(r['liquidaciones']) for r in resultados) == 1
    assert len(filas(cerrado['pg'],'SELECT * FROM salvabolsa.liquidaciones')) == 1


@pytest.mark.parametrize('repeticion',range(20))
def test_pg_entrega_contra_cierre(entrega,repeticion):
    e = entrega
    # El límite inclusivo de entrega coincide con el corte para ejercitar ambos contendientes.
    with e['pg']['conectar']() as conn:
        conn.execute('UPDATE salvabolsa.pedidos SET cierre_at=limite_retiro_at WHERE id=%s',(e['pid'],))
    e['tiempo'][0] = AHORA.replace(hour=20,minute=30)
    vid = e['verificar']().json()['validacionId']
    cierre, retiro = simultaneas(liquidacion.liquidar_no_retiro,lambda:e['confirmar'](vid))
    assert len(cierre['liquidaciones']) + int(retiro.status_code == 200) == 1
    assert retiro.status_code in (200,409)
    pedido, = filas(e['pg'],'SELECT estado FROM salvabolsa.pedidos')
    liq, = filas(e['pg'],'SELECT * FROM salvabolsa.liquidaciones')
    assert (pedido['estado'],liq['tipo']) in [('RETIRADO','RETIRO'),('NO_RETIRADO','NO_RETIRO')]


def segundo_pedido(e):
    tiempo = e['tiempo'][0]
    e['tiempo'][0] = AHORA
    pid = confirmar(e['pg'],local=e['pg']['nuevo_comercio']())
    with e['pg']['conectar']() as conn:
        conn.execute('UPDATE salvabolsa.pedidos SET cierre_at=%s WHERE id=%s',(tiempo,pid))
        p = conn.execute('SELECT * FROM salvabolsa.pedidos WHERE id=%s',(pid,)).fetchone()
        pago = conn.execute("""INSERT INTO salvabolsa.pagos
            (pedido_id,proveedor,idempotencia,monto_clp,estado,aplicado,vence_at,aprobado_at)
            VALUES (%s,'PRUEBA',%s,2990,'APROBADO',true,%s,%s) RETURNING id""",
            (pid,uuid4(),AHORA+timedelta(minutes=10),AHORA)).fetchone()['id']
        movimientos.registrar(conn,hecho=f'prueba:{pid}',comercio_id=p['comercio_id'],pago_id=pago,
            monto=2990,origen='EXTERNO',destino='EN_CUSTODIA')
    e['tiempo'][0] = tiempo
    return pid


def test_pg_varios_comercios(cerrado):
    segundo_pedido(cerrado)
    res = liquidacion.liquidar_no_retiro(limite=1)
    assert (res['comerciosProcesados'],res['totalCompensado'],res['totalReembolsado']) == (2,4186,1794)


def test_pg_fallo_aislado_y_rollback(cerrado,monkeypatch):
    e = cerrado
    segundo_pedido(e)
    registrar = auditoria.registrar
    def fallar(conn,**kw):
        if kw['accion'] == 'LIQUIDAR_NO_RETIRO':
            liq = conn.execute('SELECT pedido_id FROM salvabolsa.liquidaciones WHERE id=%s',(kw['entidad_id'],)).fetchone()
            if liq['pedido_id'] == e['pid']:
                raise RuntimeError('dato privado')
        return registrar(conn,**kw)
    monkeypatch.setattr(auditoria,'registrar',fallar)
    res = liquidacion.liquidar_no_retiro(limite=1)
    assert len(res['liquidaciones']) == 1
    assert filas(e['pg'],'SELECT estado FROM salvabolsa.pedidos WHERE id=%s',(e['pid'],)) == [{'estado':'CONFIRMADO'}]
    assert filas(e['pg'],'SELECT invalidada_at FROM salvabolsa.credenciales_retiro')[0]['invalidada_at'] is None
    assert not filas(e['pg'],'SELECT * FROM salvabolsa.liquidaciones WHERE pedido_id=%s',(e['pid'],))
    monkeypatch.setattr(auditoria,'registrar',registrar)
    assert len(liquidacion.liquidar_no_retiro()['liquidaciones']) == 1


def completar(e):
    with e['pg']['conectar']() as conn:
        r, op = reembolsos.bloquear(conn,conn.execute('SELECT id FROM salvabolsa.reembolsos').fetchone()['id'])
        pedido = conn.execute('SELECT * FROM salvabolsa.pedidos WHERE id=%s',(e['pid'],)).fetchone()
        assert reembolsos.evento(conn,r,op,pedido,'REEMBOLSO_COMPLETADO',e['tiempo'][0]) == 'REEMBOLSO_CONFIRMADO'
    saldo, = filas(e['pg'],"""SELECT sum(CASE WHEN destino='EN_CUSTODIA' THEN monto_clp ELSE 0 END
        - CASE WHEN origen='EN_CUSTODIA' THEN monto_clp ELSE 0 END) AS saldo
        FROM salvabolsa.movimientos_financieros""")
    assert saldo['saldo'] == 0
    assert filas(e['pg'],'SELECT estado FROM salvabolsa.pedidos') == [{'estado':'NO_RETIRADO'}]


@pytest.mark.parametrize('respuesta', [None,'rechazo'])
def test_pg_reintento_y_exito_segundo(cerrado,monkeypatch,respuesta):
    e = cerrado
    liquidacion.liquidar_no_retiro()
    llamada = MagicMock(side_effect=[pasarela.ErrorPasarela('dato privado') if respuesta else None,'referencia'])
    monkeypatch.setattr(pasarela,'reembolsar',llamada)
    assert reembolsos.enviar_pendientes() == 1
    assert filas(e['pg'],'SELECT estado FROM salvabolsa.reembolsos') == [{'estado':'REINTENTANDO'}]
    e['tiempo'][0] += timedelta(minutes=15,seconds=-1)
    assert reembolsos.enviar_pendientes() == 0
    e['tiempo'][0] += timedelta(seconds=1)
    assert reembolsos.enviar_pendientes() == 1
    assert llamada.call_args_list[0] == llamada.call_args_list[1]
    completar(e)


def test_pg_agotado_24_horas(cerrado,monkeypatch):
    e = cerrado
    liquidacion.liquidar_no_retiro()
    llamada = MagicMock(return_value=None)
    monkeypatch.setattr(pasarela,'reembolsar',llamada)
    assert reembolsos.enviar_pendientes() == 1
    e['tiempo'][0] += timedelta(hours=24)
    assert reembolsos.enviar_pendientes() == 0 and llamada.call_count == 1
    assert filas(e['pg'],'SELECT estado FROM salvabolsa.reembolsos') == [{'estado':'FALLIDO'}]
    assert filas(e['pg'],'SELECT estado FROM salvabolsa.pedidos') == [{'estado':'NO_RETIRADO'}]
    assert filas(e['pg'],"SELECT * FROM salvabolsa.auditoria WHERE entidad='reembolsos' AND despues->>'estado'='FALLIDO'")


def test_pg_envio_dos_trabajadores(cerrado,monkeypatch):
    liquidacion.liquidar_no_retiro()
    llamada = MagicMock(return_value='referencia')
    monkeypatch.setattr(pasarela,'reembolsar',llamada)
    assert sum(simultaneas(reembolsos.enviar_pendientes,reembolsos.enviar_pendientes)) == 1
    assert llamada.call_count == 1


def test_pg_envio_lento_no_duplica(cerrado,monkeypatch):
    e = cerrado
    liquidacion.liquidar_no_retiro()
    iniciado, terminar = Event(), Event()
    def lento(**kw):
        iniciado.set()
        assert terminar.wait(10)
        return 'referencia'
    llamada = MagicMock(side_effect=lento)
    monkeypatch.setattr(pasarela,'reembolsar',llamada)
    with ThreadPoolExecutor(max_workers=1) as pool:
        futuro = pool.submit(reembolsos.enviar_pendientes)
        try:
            assert iniciado.wait(10)
            e['tiempo'][0] += timedelta(minutes=16)
            assert reembolsos.enviar_pendientes() == 0
        finally:
            terminar.set()
        assert futuro.result(timeout=15) == 1
    assert llamada.call_count == 1


def test_pg_muerte_tras_envio(cerrado,monkeypatch):
    e = cerrado
    liquidacion.liquidar_no_retiro()
    llamada = MagicMock(wraps=pasarela.reembolsar)
    monkeypatch.setattr(pasarela,'reembolsar',llamada)
    class ProcesoMuerto(BaseException):
        pass
    with monkeypatch.context() as m:
        m.setattr(reembolsos,'finalizar',MagicMock(side_effect=ProcesoMuerto()))
        with pytest.raises(ProcesoMuerto):
            reembolsos.enviar_pendientes()
    assert reembolsos.enviar_pendientes() == 0
    e['tiempo'][0] += timedelta(minutes=15)
    assert reembolsos.enviar_pendientes() == 1
    assert llamada.call_args_list[0] == llamada.call_args_list[1]
    completar(e)
