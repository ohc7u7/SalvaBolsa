import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from threading import Barrier
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.controladores import finanzas as rutas_finanzas
from app.esquemas import finanzas as esquemas_finanzas
from app.integraciones import pasarela
from app.jobs import planificador
from app.main import app
from app.repositorios import retiros_fondos as repo
from app.servicios import auditoria, cuentas_abono, movimientos, reloj, retiros_fondos as servicio
from app.nucleo.errores import ErrorAPI
from test_carrito import AHORA, filas, pg
from test_contrato_rutas import CONTRATO, validar_respuesta
from test_credenciales import confirmar as crear_pedido

PATH = '/comercios/me/finanzas/retiros-fondos'
BASE = '/api/v1' + PATH
ACCESOS_RETIROS_FONDOS = {('get', PATH + '/{retiroFondosId}')}
DATOS_CUENTA = dict(titular='Comercio de prueba', rutTitular='11111111-1', banco='Banco de prueba',
                   tipoCuenta='VISTA', numeroCuenta='1234567890')
RUTAS = [('get', ''), ('post', ''), ('get', '/' + str(uuid4()))]


@pytest.fixture
def clave_cuenta(monkeypatch):
    monkeypatch.setenv('SALVABOLSA_CUENTA_ABONO_KEY', base64.urlsafe_b64encode(b'p' * 32).decode())
    monkeypatch.setenv('SALVABOLSA_CUENTA_ABONO_KID', 'ca-prueba')


def cuenta_cifrada():
    identificador = uuid4()
    return dict(id=identificador, datos_cifrados=cuentas_abono.cifrar(identificador, DATOS_CUENTA),
                clave_version=cuentas_abono.configuracion()[0], ultimos_4=DATOS_CUENTA['numeroCuenta'][-4:])


def test_cifrado_y_mascara(clave_cuenta):
    fila = cuenta_cifrada()
    assert cuentas_abono.descifrar(fila) == DATOS_CUENTA
    assert cuentas_abono.cifrar(fila['id'], DATOS_CUENTA) != fila['datos_cifrados']
    assert cuentas_abono.enmascarada(fila) == dict(titular=DATOS_CUENTA['titular'],
        banco=DATOS_CUENTA['banco'], tipoCuenta='VISTA', numeroEnmascarado='****7890')


@pytest.mark.parametrize('cambio', ['aad', 'kid', 'contenido', 'truncado'])
def test_integridad(clave_cuenta, cambio):
    fila = cuenta_cifrada()
    if cambio == 'aad':
        fila['id'] = uuid4()
    elif cambio == 'kid':
        fila['clave_version'] = 'desconocida'
    elif cambio == 'contenido':
        fila['datos_cifrados'] = fila['datos_cifrados'][:-1] + bytes([fila['datos_cifrados'][-1] ^ 1])
    else:
        fila['datos_cifrados'] = b'corto'
    with pytest.raises(ErrorAPI) as exc:
        cuentas_abono.descifrar(fila)
    assert (exc.value.estado, exc.value.codigo) == (500, 'ERROR_INTERNO')
    assert exc.value.detalles == []


@pytest.mark.parametrize('variable,valor', [
    ('SALVABOLSA_CUENTA_ABONO_KEY', None), ('SALVABOLSA_CUENTA_ABONO_KEY', 'invalida'),
    ('SALVABOLSA_CUENTA_ABONO_KEY', 'a' * 44), ('SALVABOLSA_CUENTA_ABONO_KEY', '+' * 43),
    ('SALVABOLSA_CUENTA_ABONO_KID', ''), ('SALVABOLSA_CUENTA_ABONO_KID', 'a' * 41),
    ('SALVABOLSA_CUENTA_ABONO_KID', 'niño'), ('SALVABOLSA_CUENTA_ABONO_KID', 'ca\n')])
def test_configuracion_invalida(clave_cuenta, monkeypatch, variable, valor):
    monkeypatch.delenv(variable) if valor is None else monkeypatch.setenv(variable, valor)
    with pytest.raises(ErrorAPI) as exc:
        cuentas_abono.configuracion()
    assert (exc.value.estado, exc.value.codigo) == (500, 'ERROR_INTERNO')


def test_kid_predeterminado(clave_cuenta, monkeypatch):
    monkeypatch.delenv('SALVABOLSA_CUENTA_ABONO_KID')
    assert cuentas_abono.configuracion()[0] == 'ca-1'


def test_contrato_y_planificador():
    for nombre in ('SolicitudRetiroFondosRequest', 'RetiroFondos', 'CuentaAbonoEnmascarada',
                   'IntentoTransferencia', 'PaginaRetirosFondos', 'PageMeta'):
        modelo = getattr(esquemas_finanzas, nombre)
        esperado = CONTRATO['components']['schemas'][nombre]
        assert set(modelo.model_fields) == set(esperado['properties'])
        assert {k for k, v in modelo.model_fields.items() if v.is_required()} == set(esperado['required'])
    assert servicio.enviar_pendientes in planificador.TAREAS
    for metodo, sufijo in [('get', ''), ('post', ''), ('get', '/{retiroFondosId}')]:
        real = app.openapi()['paths'][BASE + sufijo][metodo]
        assert set(real['responses']) == set(CONTRATO['paths'][PATH + sufijo][metodo]['responses'])


def test_simulador(monkeypatch):
    monkeypatch.setenv('SALVABOLSA_PASARELA', 'simulador')
    argumentos = dict(transferencia_id=uuid4(), idempotencia=uuid4(), monto=5000, cuenta=DATOS_CUENTA)
    referencia = pasarela.transferir(**argumentos)
    assert referencia == pasarela.transferir(**argumentos)
    assert referencia != pasarela.transferir(**(argumentos | dict(idempotencia=uuid4())))
    monkeypatch.delenv('SALVABOLSA_PASARELA')
    with pytest.raises(pasarela.ErrorPasarela):
        pasarela.transferir(**argumentos)


@pytest.mark.parametrize('metodo,ruta', RUTAS)
def test_401_403(monkeypatch, firmar, metodo, ruta):
    conectar = MagicMock(side_effect=AssertionError('No debe conectar'))
    monkeypatch.setattr(psycopg, 'connect', conectar)
    for headers, status in [({}, 401), (firmar(uuid4(), rol='VECINO'), 403)]:
        res = TestClient(app).request(metodo, BASE + ruta, headers=headers, json={'confirmado': True})
        assert res.status_code == status
        validar_respuesta(res, metodo, PATH + ('/{retiroFondosId}' if ruta else ''))
    conectar.assert_not_called()


@pytest.mark.parametrize('metodo,ruta,cuerpo,clave', [
    ('post', '', {}, str(uuid4())), ('post', '', {'confirmado': 'true'}, str(uuid4())),
    ('post', '', {'confirmado': 1}, str(uuid4())), ('post', '', {'confirmado': True, 'monto': 5000}, str(uuid4())),
    ('post', '', {'confirmado': True}, None), ('post', '', {'confirmado': True}, 'invalida'),
    ('get', '/invalido', None, None), ('get', '?page=-1', None, None),
    ('get', '?size=0', None, None), ('get', '?size=101', None, None), ('get', '?page=x', None, None)])
def test_400(monkeypatch, firmar, metodo, ruta, cuerpo, clave):
    conectar = MagicMock(side_effect=AssertionError('No debe conectar'))
    monkeypatch.setattr(psycopg, 'connect', conectar)
    headers = firmar(uuid4(), uuid4())
    if clave is not None:
        headers['X-Idempotency-Key'] = clave
    res = TestClient(app).request(metodo, BASE + ruta, headers=headers, json=cuerpo)
    assert res.status_code == 400 and res.json()['code'] == 'VALIDACION_ESQUEMA'
    conectar.assert_not_called()


@pytest.mark.parametrize('metodo,ruta', RUTAS)
def test_404_comercio(monkeypatch, firmar, metodo, ruta):
    conn = MagicMock()
    conn.__enter__.return_value = conn
    conn.execute.return_value.fetchone.return_value = None
    monkeypatch.setattr(psycopg, 'connect', lambda **kw: conn)
    res = TestClient(app).request(metodo, BASE + ruta, json={'confirmado': True},
        headers=firmar(uuid4(), uuid4()) | {'X-Idempotency-Key': str(uuid4())})
    assert res.status_code == 404


def test_envio_sin_conexion_abierta(monkeypatch, clave_cuenta):
    abiertas = []
    conn = MagicMock()
    fila = dict(id=uuid4(), comercio_id=uuid4(), cuenta_abono_id=uuid4(), idempotencia=uuid4(),
                monto_clp=5000, estado='EN_TRANSFERENCIA')
    op = dict(id=uuid4(), estado='PENDIENTE', proximo_intento_at=AHORA, reintentar_hasta=AHORA+timedelta(days=1))
    intento = uuid4()
    @contextmanager
    def conectar(**kw):
        abiertas.append(conn)
        try:
            yield conn
        finally:
            abiertas.pop()
    monkeypatch.setattr(psycopg, 'connect', conectar)
    monkeypatch.setattr(servicio, 'bloquear', lambda c, i: (fila, op))
    monkeypatch.setattr(reloj, 'ahora', lambda c: AHORA)
    monkeypatch.setattr(repo, 'cuenta', lambda c, i: cuenta_cifrada())
    monkeypatch.setattr(repo, 'intentos', lambda c, i: [dict(id=intento, resultado='ACEPTADA')])
    monkeypatch.setattr(repo, 'eventos', lambda c, i: 0)
    monkeypatch.setattr(repo, 'reservar_intento', lambda *a: intento)
    def transferir(**kw):
        assert not abiertas
        assert kw['cuenta'] == DATOS_CUENTA
        return 'tr_prueba'
    monkeypatch.setattr(pasarela, 'transferir', transferir)
    assert servicio.enviar_uno(fila['id'])
    assert not abiertas


def test_lectura_sin_base(monkeypatch, firmar, clave_cuenta):
    cid, rid = uuid4(), uuid4()
    cuenta = cuenta_cifrada()
    fila = dict(id=rid, cuenta_abono_id=cuenta['id'], monto_clp=5000, estado='EN_TRANSFERENCIA',
                solicitada_at=AHORA, confirmada_at=None)
    conn = MagicMock()
    conn.__enter__.return_value = conn
    monkeypatch.setattr(psycopg, 'connect', lambda **kw: conn)
    monkeypatch.setattr(repo, 'comercio', lambda *a, **kw: {'id': cid})
    monkeypatch.setattr(repo, 'obtener', lambda *a, **kw: fila)
    monkeypatch.setattr(repo, 'listar', lambda *a: ([fila], 1))
    monkeypatch.setattr(repo, 'operacion', lambda *a: {'id': uuid4(), 'referencia_externa': None})
    monkeypatch.setattr(repo, 'cuenta', lambda *a: cuenta)
    monkeypatch.setattr(repo, 'intentos', lambda *a: [])
    headers = firmar(uuid4(), cid)
    cliente = TestClient(app)
    detalle = cliente.get(BASE + '/' + str(rid), headers=headers)
    lista = cliente.get(BASE, headers=headers)
    assert detalle.status_code == lista.status_code == 200
    validar_respuesta(detalle, 'get', PATH + '/{retiroFondosId}')
    validar_respuesta(lista, 'get', PATH)
    assert lista.json()['items'] == [detalle.json()]


@pytest.mark.parametrize('confirmar', [True, False])
def test_resolucion_sin_base(monkeypatch, confirmar):
    conn = MagicMock()
    fila = dict(id=uuid4(), comercio_id=uuid4(), monto_clp=5433, estado='EN_TRANSFERENCIA')
    op = dict(id=uuid4(), estado='ENVIADA')
    monkeypatch.setattr(servicio, 'bloquear', lambda *a: (fila, op))
    registrar = MagicMock()
    monkeypatch.setattr(movimientos, 'registrar', registrar)
    resolver = servicio.confirmar_transferencia if confirmar else servicio.revertir_transferencia
    assert resolver(conn, fila, AHORA)
    assert registrar.call_args.kwargs['destino'] == ('TRANSFERIDO' if confirmar else 'DISPONIBLE')
    assert registrar.call_args.kwargs['monto'] == 5433
    fila['estado'] = 'TRANSFERIDO' if confirmar else 'FALLIDO_REVERTIDO'
    assert not resolver(conn, fila, AHORA)
    assert registrar.call_count == 1


@pytest.fixture
def fondos(pg, clave_cuenta, monkeypatch, firmar):
    local = pg['nuevo_comercio']()
    pid = crear_pedido(pg, local=local)
    cid = local[0]
    cuenta = cuenta_cifrada()
    with pg['conectar']() as conn:
        uid = conn.execute('SELECT usuario_id FROM salvabolsa.comercios WHERE id=%s', (cid,)).fetchone()['usuario_id']
        conn.execute('''INSERT INTO salvabolsa.cuentas_abono
            (id,comercio_id,datos_cifrados,clave_version,ultimos_4) VALUES (%s,%s,%s,%s,%s)''',
            (cuenta['id'], cid, cuenta['datos_cifrados'], cuenta['clave_version'], cuenta['ultimos_4']))
        pago = conn.execute('''INSERT INTO salvabolsa.pagos
            (pedido_id,proveedor,idempotencia,monto_clp,estado,aplicado,vence_at,aprobado_at)
            VALUES (%s,'SIMULADOR',%s,5433,'APROBADO',true,%s,%s) RETURNING id''',
            (pid, uuid4(), AHORA+timedelta(minutes=10), AHORA)).fetchone()['id']
        movimientos.registrar(conn, hecho=f'fondos-prueba:{pid}', comercio_id=cid, pago_id=pago,
                              monto=5433, origen='EXTERNO', destino='DISPONIBLE')
    tiempo = [AHORA]
    monkeypatch.setattr(reloj, 'ahora', lambda c: tiempo[0])
    monkeypatch.setenv('SALVABOLSA_PASARELA', 'simulador')
    # Las pruebas controlan explícitamente el envío posterior al commit.
    monkeypatch.setattr(rutas_finanzas, 'enviar', lambda identificador: None)
    return dict(pg=pg, cid=cid, uid=uid, cuenta=cuenta, pago=pago, tiempo=tiempo, headers=firmar(uid, cid))


def solicitar(e, clave=None, cuerpo=None):
    return e['pg']['cliente'].post(BASE, json={'confirmado': True} if cuerpo is None else cuerpo,
        headers=e['headers'] | {'X-Idempotency-Key': str(clave or uuid4())})


def saldo(e):
    with e['pg']['conectar']() as conn:
        return movimientos.saldo_disponible(conn, e['cid'])


def transferencia(e):
    return filas(e['pg'], 'SELECT * FROM salvabolsa.transferencias')[0]


def test_pg_exito_y_consulta(fondos):
    e = fondos
    res = solicitar(e)
    assert res.status_code == 201, res.text
    validar_respuesta(res, 'post', PATH)
    dato = res.json()
    assert dato['monto'] == 5433 and dato['estado'] == 'EN_TRANSFERENCIA'
    assert dato['cuentaDestino']['numeroEnmascarado'] == '****7890'
    assert DATOS_CUENTA['numeroCuenta'] not in res.text and DATOS_CUENTA['rutTitular'] not in res.text
    assert saldo(e) == 0
    detalle = e['pg']['cliente'].get(BASE + '/' + dato['retiroFondosId'], headers=e['headers'])
    assert detalle.status_code == 200 and detalle.json() == dato
    validar_respuesta(detalle, 'get', PATH + '/{retiroFondosId}')
    op, = filas(e['pg'], 'SELECT * FROM salvabolsa.operaciones_pasarela')
    assert (op['tipo'], op['estado']) == ('TRANSFERENCIA', 'PENDIENTE')
    assert op['reintentar_hasta'] - op['creada_at'] == timedelta(hours=24)
    for tabla in ('transferencias', 'operaciones_pasarela', 'movimientos_financieros'):
        assert filas(e['pg'], 'SELECT id FROM salvabolsa.auditoria WHERE entidad=%s', (tabla,))


@pytest.mark.parametrize('monto', [4999, 5000])
def test_pg_umbral(fondos, monto):
    e = fondos
    with e['pg']['conectar']() as conn:
        movimientos.registrar(conn, hecho='ajuste-prueba', comercio_id=e['cid'], pago_id=e['pago'],
            monto=5433-monto, origen='DISPONIBLE', destino='EXTERNO')
    res = solicitar(e)
    assert res.status_code == (201 if monto == 5000 else 422)
    if monto == 4999:
        assert res.json()['code'] == 'SALDO_INSUFICIENTE'
        assert not filas(e['pg'], 'SELECT * FROM salvabolsa.transferencias')
    else:
        assert res.json()['monto'] == 5000


def test_pg_sin_cuenta_activa(fondos):
    e = fondos
    with e['pg']['conectar']() as conn:
        conn.execute('UPDATE salvabolsa.cuentas_abono SET desactivada_at=%s WHERE id=%s', (AHORA, e['cuenta']['id']))
    res = solicitar(e)
    assert res.status_code == 422 and res.json()['code'] == 'SIN_CUENTA_ABONO'
    assert saldo(e) == 5433


def test_pg_confirmacion_requerida(fondos):
    res = solicitar(fondos, cuerpo={'confirmado': False})
    assert res.status_code == 400 and res.json()['code'] == 'VALIDACION_ESQUEMA'
    assert saldo(fondos) == 5433


def test_pg_en_curso_y_replay(fondos):
    e, clave = fondos, uuid4()
    uno = solicitar(e, clave)
    assert uno.status_code == 201
    assert servicio.enviar_uno(UUID(uno.json()['retiroFondosId']))
    dos = solicitar(e, clave)
    assert dos.status_code == 201 and dos.json() == uno.json()
    assert dos.headers['X-Idempotency-Replayed'] == 'true'
    tres = solicitar(e)
    assert tres.status_code == 409 and tres.json()['code'] == 'RETIRO_FONDOS_EN_CURSO'
    conflicto = solicitar(e, clave, {'confirmado': False})
    assert conflicto.status_code == 409 and conflicto.json()['code'] == 'IDEMPOTENCY_KEY_REUTILIZADA'
    assert len(filas(e['pg'], 'SELECT * FROM salvabolsa.transferencias')) == 1


def simultaneas(*acciones):
    barrera = Barrier(len(acciones))
    def correr(accion):
        barrera.wait(timeout=10)
        return accion()
    with ThreadPoolExecutor(max_workers=len(acciones)) as pool:
        futuros = [pool.submit(correr, accion) for accion in acciones]
        return [f.result(timeout=30) for f in futuros]


@pytest.mark.parametrize('misma_clave', [False, True])
def test_pg_solicitudes_simultaneas(fondos, misma_clave):
    clave = uuid4()
    resultados = simultaneas(lambda: solicitar(fondos, clave),
                            lambda: solicitar(fondos, clave if misma_clave else uuid4()))
    assert sorted(r.status_code for r in resultados) == ([201, 201] if misma_clave else [201, 409])
    assert len(filas(fondos['pg'], 'SELECT * FROM salvabolsa.transferencias')) == 1
    assert len(filas(fondos['pg'], "SELECT * FROM salvabolsa.movimientos_financieros WHERE destino='EN_TRANSFERENCIA'")) == 1
    if misma_clave:
        assert resultados[0].json() == resultados[1].json()


def test_pg_404_ajeno_e_inexistente(fondos, firmar):
    e = fondos
    rid = solicitar(e).json()['retiroFondosId']
    cid, _ = e['pg']['nuevo_comercio']()
    uid = filas(e['pg'], 'SELECT usuario_id FROM salvabolsa.comercios WHERE id=%s', (cid,))[0]['usuario_id']
    for headers, identificador in [(firmar(uid, cid), rid), (e['headers'], str(uuid4()))]:
        res = e['pg']['cliente'].get(BASE + '/' + identificador, headers=headers)
        assert res.status_code == 404 and res.json()['code'] == 'RECURSO_NO_ENCONTRADO'


@pytest.mark.parametrize('confirmar', [True, False])
def test_pg_resolucion_idempotente(fondos, confirmar):
    e = fondos
    assert solicitar(e).status_code == 201
    fila = transferencia(e)
    resolver = servicio.confirmar_transferencia if confirmar else servicio.revertir_transferencia
    with e['pg']['conectar']() as conn:
        assert resolver(conn, fila, AHORA)
        assert not resolver(conn, fila, AHORA)
        opuesta = servicio.revertir_transferencia if confirmar else servicio.confirmar_transferencia
        assert not opuesta(conn, fila, AHORA)
    assert transferencia(e)['estado'] == ('TRANSFERIDO' if confirmar else 'FALLIDO_REVERTIDO')
    assert saldo(e) == (0 if confirmar else 5433)
    assert len(filas(e['pg'], "SELECT * FROM salvabolsa.movimientos_financieros WHERE origen='EN_TRANSFERENCIA'")) == 1
    aviso, = filas(e['pg'], 'SELECT * FROM salvabolsa.notificaciones WHERE transferencia_id=%s', (fila['id'],))
    assert aviso['usuario_id'] == e['uid'] and aviso['estado'] == 'PENDIENTE'
    respuesta = e['pg']['cliente'].get(BASE + '/' + str(fila['id']), headers=e['headers'])
    validar_respuesta(respuesta, 'get', PATH + '/{retiroFondosId}')
    assert ('transferidoEn' in respuesta.json()) == confirmar


def test_pg_lista_paginada(fondos):
    e = fondos
    for _ in range(3):
        res = solicitar(e)
        with e['pg']['conectar']() as conn:
            servicio.revertir_transferencia(conn, {'id': UUID(res.json()['retiroFondosId'])}, e['tiempo'][0])
        e['tiempo'][0] += timedelta(minutes=1)
    vistos = []
    for page in range(4):
        res = e['pg']['cliente'].get(BASE, params={'page': page, 'size': 1}, headers=e['headers'])
        assert res.status_code == 200
        validar_respuesta(res, 'get', PATH)
        assert res.json()['meta'] == dict(page=page, size=1, totalItems=3, totalPages=3)
        vistos.extend(item['retiroFondosId'] for item in res.json()['items'])
    assert len(set(vistos)) == 3


def test_pg_rollback_auditoria(fondos, monkeypatch):
    e = fondos
    original = auditoria.registrar
    def fallar(conn, **kw):
        if kw['entidad'] == 'operaciones_pasarela':
            raise RuntimeError('Fallo de prueba')
        return original(conn, **kw)
    monkeypatch.setattr(auditoria, 'registrar', fallar)
    with pytest.raises(RuntimeError):
        solicitar(e)
    assert saldo(e) == 5433
    assert not filas(e['pg'], 'SELECT * FROM salvabolsa.transferencias')
    assert not filas(e['pg'], 'SELECT * FROM salvabolsa.idempotencia WHERE operacion=%s', ('solicitarRetiroFondos',))


@pytest.mark.parametrize('confirmar', [True, False])
def test_pg_rollback_resolucion(fondos, monkeypatch, confirmar):
    e = fondos
    solicitar(e)
    fila = transferencia(e)
    original = auditoria.registrar
    def fallar(conn, **kw):
        if kw['entidad'] == 'notificaciones':
            raise RuntimeError('Fallo de prueba')
        return original(conn, **kw)
    monkeypatch.setattr(auditoria, 'registrar', fallar)
    with pytest.raises(RuntimeError), e['pg']['conectar']() as conn:
        (servicio.confirmar_transferencia if confirmar else servicio.revertir_transferencia)(conn, fila, AHORA)
    assert transferencia(e)['estado'] == 'EN_TRANSFERENCIA'
    assert not filas(e['pg'], "SELECT * FROM salvabolsa.movimientos_financieros WHERE origen='EN_TRANSFERENCIA'")
    assert not filas(e['pg'], 'SELECT * FROM salvabolsa.notificaciones WHERE transferencia_id=%s', (fila['id'],))


def test_pg_reintentos_y_agotamiento(fondos, monkeypatch):
    e = fondos
    solicitar(e)
    llamada = MagicMock(side_effect=pasarela.ErrorPasarela('No divulgar datos privados'))
    monkeypatch.setattr(pasarela, 'transferir', llamada)
    for intento in range(96):
        assert servicio.enviar_pendientes() == 1
        assert servicio.enviar_pendientes() == 0
        e['tiempo'][0] += timedelta(minutes=15)
    assert servicio.enviar_pendientes() == 0
    assert llamada.call_count == 96
    assert all(c == llamada.call_args_list[0] for c in llamada.call_args_list)
    assert transferencia(e)['estado'] == 'FALLIDO_REVERTIDO' and saldo(e) == 5433
    assert len(filas(e['pg'], 'SELECT * FROM salvabolsa.intentos_pasarela')) == 96
    assert all(f['error'] is None for f in filas(e['pg'], 'SELECT * FROM salvabolsa.intentos_pasarela'))


def test_pg_envio_y_confirmacion(fondos, monkeypatch):
    e = fondos
    solicitar(e)
    llamada = MagicMock(side_effect=[None, 'tr_prueba'])
    monkeypatch.setattr(pasarela, 'transferir', llamada)
    assert servicio.enviar_pendientes() == 1
    e['tiempo'][0] += timedelta(minutes=15)
    assert servicio.enviar_pendientes() == 1
    rid = transferencia(e)['id']
    res = e['pg']['cliente'].get(BASE + '/' + str(rid), headers=e['headers'])
    assert res.json()['transferenciaId'] == 'tr_prueba'
    assert [i['resultado'] for i in res.json()['intentos']] == ['SIN_RESPUESTA', 'ACEPTADA']
    validar_respuesta(res, 'get', PATH + '/{retiroFondosId}')
    with e['pg']['conectar']() as conn:
        servicio.confirmar_transferencia(conn, {'id': rid}, e['tiempo'][0])
    e['tiempo'][0] += timedelta(minutes=15)
    assert servicio.enviar_pendientes() == 0
    assert llamada.call_args_list[0] == llamada.call_args_list[1]


def test_pg_dos_trabajadores(fondos, monkeypatch):
    solicitar(fondos)
    llamada = MagicMock(return_value='tr_prueba')
    monkeypatch.setattr(pasarela, 'transferir', llamada)
    assert sum(simultaneas(servicio.enviar_pendientes, servicio.enviar_pendientes)) == 1
    assert llamada.call_count == 1


def test_pg_caida_y_respuesta_tardia(fondos, monkeypatch):
    e = fondos
    solicitar(e)
    rid = transferencia(e)['id']
    _, _, intento, eventos = servicio.preparar(rid)
    assert servicio.preparar(rid) is None
    e['tiempo'][0] += timedelta(minutes=15)
    assert servicio.enviar_uno(rid)
    servicio.finalizar(rid, intento, 'tr_vieja', eventos)
    op, = filas(e['pg'], 'SELECT * FROM salvabolsa.operaciones_pasarela')
    assert op['referencia_externa'] != 'tr_vieja'
    intentos = filas(e['pg'], 'SELECT * FROM salvabolsa.intentos_pasarela ORDER BY numero')
    assert [i['resultado'] for i in intentos] == ['SIN_RESPUESTA', 'ACEPTADA']


def test_pg_webhook_durante_envio(fondos, monkeypatch):
    e = fondos
    solicitar(e)
    def confirmar(**kw):
        with e['pg']['conectar']() as conn:
            servicio.confirmar_transferencia(conn, {'id': kw['transferencia_id']}, e['tiempo'][0])
        return 'tr_prueba'
    monkeypatch.setattr(pasarela, 'transferir', confirmar)
    assert servicio.enviar_pendientes() == 1
    assert transferencia(e)['estado'] == 'TRANSFERIDO'
    assert filas(e['pg'], 'SELECT estado FROM salvabolsa.operaciones_pasarela') == [{'estado': 'CONFIRMADA'}]
