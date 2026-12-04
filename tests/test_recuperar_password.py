from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from hashlib import sha256
import os
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

from fastapi import BackgroundTasks
from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row
import pytest

from app.esquemas.auth import EmailRequest
from app.integraciones import correo
from app.main import app
from app.controladores.auth import solicitar_recuperacion_password, reenviar_verificacion_email
from app.servicios import auditoria, correo_cuenta, reloj, sesiones
from app.servicios.claves import hash_clave, verificar_clave


BASE = '/api/v1/auth/'
TOKEN = 'rst_' + 'x' * 43
VIEJA = 'Anterior2026'
NUEVA = 'Renovada2026'


def post(ruta, datos, **kwargs):
    return TestClient(app).post(BASE + ruta, json=datos, **kwargs)


def restablecer(token=TOKEN, password=NUEVA, **kwargs):
    return post('password/restablecer', {'token': token, 'nuevaPassword': password}, **kwargs)


def recuperar(email):
    return post('password/recuperacion', {'email': email})


@pytest.fixture
def simulada(monkeypatch):
    conn = MagicMock()
    conn.__enter__.return_value = conn
    conn.__exit__.return_value = False
    monkeypatch.setattr(psycopg, 'connect', lambda **kwargs: conn)
    instante = datetime.now(reloj.SANTIAGO)
    monkeypatch.setattr(reloj, 'ahora', lambda conn: instante)
    usuario = {'id': uuid4(), 'email': 'cuenta@example.com', 'rol': 'VECINO', 'estado': 'ACTIVA'}
    return conn, instante, usuario


def preparar(simulada, **cambios):
    conn, instante, usuario = simulada
    fila = {'proposito': 'RESTABLECER_PASSWORD', 'consumido_at': None,
            'expira_at': instante + timedelta(seconds=1)} | cambios
    conn.execute.return_value.fetchone.side_effect = [
        {'usuario_id': usuario['id'], 'proposito': fila['proposito']}, usuario, fila]
    return conn


@pytest.mark.parametrize('estado', [None, 'PENDIENTE', 'ELIMINADA', 'ACTIVA', 'BLOQUEADA'])
@pytest.mark.parametrize('rol', ['VECINO', 'COMERCIO'])
def test_recuperacion_identica_y_envio_tras_commit(simulada, monkeypatch, estado, rol):
    conn, instante, usuario = simulada
    usuario.update(estado=estado, rol=rol)
    conn.execute.return_value.fetchone.return_value = usuario if estado else None
    def enviar(destino, asunto, texto):
        conn.__exit__.assert_called_once_with(None, None, None)
        assert destino == usuario['email']
    envio = MagicMock(side_effect=enviar)
    monkeypatch.setattr(correo, 'enviar', envio)
    res = recuperar(usuario['email'].upper())
    assert res.status_code == 202
    assert res.json() == {'mensaje': correo_cuenta.MENSAJE_REENVIO}
    elegible = estado in {'ACTIVA', 'BLOQUEADA'}
    assert envio.call_count == int(elegible)
    inserts = [c for c in conn.execute.call_args_list if 'INSERT INTO salvabolsa.tokens_cuenta' in c.args[0]]
    assert len(inserts) == int(elegible)
    if elegible:
        params = inserts[0].args[1]
        assert params[1] == 'RESTABLECER_PASSWORD'
        assert params[5] - params[4] == timedelta(minutes=30)


@pytest.mark.parametrize('ruta,servicio', [
    (solicitar_recuperacion_password, 'recuperar_password'),
    (reenviar_verificacion_email, 'reenviar'),
])
def test_trabajo_de_correo_diferido(monkeypatch, ruta, servicio):
    tarea = MagicMock()
    monkeypatch.setattr(correo_cuenta, servicio, tarea)
    background = BackgroundTasks()
    respuesta = ruta(EmailRequest(email='cuenta@example.com'), background)
    assert respuesta == {'mensaje': correo_cuenta.MENSAJE_REENVIO}
    tarea.assert_not_called()
    assert len(background.tasks) == 1 and background.tasks[0].func is tarea


@pytest.mark.parametrize('rol', ['VECINO', 'COMERCIO'])
@pytest.mark.parametrize('estado', ['ACTIVA', 'BLOQUEADA'])
def test_restablecer_transaccion_y_bloqueos(simulada, caplog, rol, estado):
    conn, instante, usuario = simulada
    usuario.update(rol=rol, estado=estado)
    preparar(simulada)
    res = restablecer()
    assert res.status_code == 204 and res.content == b''
    llamadas = conn.execute.call_args_list
    bloqueos = [c.args[0] for c in llamadas if 'FOR UPDATE' in c.args[0]]
    assert 'usuarios' in bloqueos[0] and 'tokens_cuenta' in bloqueos[1]
    cambio = next(c for c in llamadas if 'UPDATE salvabolsa.usuarios' in c.args[0])
    assert verificar_clave(NUEVA, cambio.args[1][0])
    assert "estado='ACTIVA', fallos_login=0, bloqueado_hasta=NULL" in cambio.args[0]
    assert any('UPDATE salvabolsa.sesiones' in c.args[0] for c in llamadas)
    audit = next(c.args[1] for c in llamadas if 'INSERT INTO salvabolsa.auditoria' in c.args[0])
    assert audit[:2] == (rol, 'PASSWORD_RESTABLECIDA') and audit[5:7] == (None, None)
    conn.__exit__.assert_called_once_with(None, None, None)
    for secreto in (TOKEN, NUEVA):
        assert secreto not in str(llamadas) + caplog.text + res.text


@pytest.mark.parametrize('caso,status,codigo', [
    ('desconocido', 404, 'RECURSO_NO_ENCONTRADO'),
    ('otro', 404, 'RECURSO_NO_ENCONTRADO'),
    ('usado', 409, 'ENLACE_YA_USADO'),
    ('vencido', 422, 'ENLACE_EXPIRADO'),
    ('PENDIENTE', 404, 'RECURSO_NO_ENCONTRADO'),
    ('ELIMINADA', 404, 'RECURSO_NO_ENCONTRADO'),
])
def test_enlaces_rechazados(simulada, caso, status, codigo, caplog):
    conn, instante, usuario = simulada
    preparar(simulada, consumido_at=instante if caso == 'usado' else None,
             expira_at=instante if caso == 'vencido' else instante + timedelta(seconds=1),
             proposito='VERIFICAR_EMAIL' if caso == 'otro' else 'RESTABLECER_PASSWORD')
    if caso == 'desconocido':
        conn.execute.return_value.fetchone.side_effect = [None]
    if caso in {'PENDIENTE', 'ELIMINADA'}:
        usuario['estado'] = caso
    res = restablecer()
    assert (res.status_code, res.json()['code']) == (status, codigo)
    assert TOKEN not in res.text + caplog.text
    assert not any(c.args[0].lstrip().startswith('UPDATE') for c in conn.execute.call_args_list)


@pytest.mark.parametrize('password', ['', 'Ab12345', 'A1' * 37, 'abcdefgh', '12345678'])
def test_clave_debil_antes_de_buscar_token(monkeypatch, password):
    conectar = MagicMock(side_effect=AssertionError('No debe conectar'))
    monkeypatch.setattr(psycopg, 'connect', conectar)
    res = restablecer(password=password)
    assert (res.status_code, res.json()['code']) == (422, 'PASSWORD_NO_CUMPLE')
    assert res.json()['details'][0]['valor'] == '********'
    conectar.assert_not_called()


RUTAS = [('password/recuperacion', {'email': 'cuenta@example.com'}),
         ('password/restablecer', {'token': TOKEN, 'nuevaPassword': NUEVA})]


@pytest.mark.parametrize('ruta,datos', RUTAS)
@pytest.mark.parametrize('header', ['Basic secreto', 'Bearer falso', 'Bearer', ''])
def test_autorizacion_invalida_401(monkeypatch, firmar_sesion_real, ruta, datos, header):
    monkeypatch.setattr(psycopg, 'connect', MagicMock(side_effect=AssertionError('No conectar')))
    assert post(ruta, datos, headers={'Authorization': header}).status_code == 401


@pytest.mark.parametrize('ruta,datos', RUTAS)
@pytest.mark.parametrize('rol', ['VECINO', 'COMERCIANTE'])
def test_autorizacion_valida_no_estorba(monkeypatch, firmar, ruta, datos, rol):
    monkeypatch.setattr(correo_cuenta, 'recuperar_password', MagicMock())
    monkeypatch.setattr(correo_cuenta, 'restablecer_password', MagicMock())
    headers = firmar(uuid4(), cid=uuid4() if rol == 'COMERCIANTE' else None, rol=rol)
    assert post(ruta, datos, headers=headers).status_code == (202 if ruta.endswith('recuperacion') else 204)


@pytest.mark.parametrize('ruta,datos', [
    ('password/recuperacion', {}), ('password/recuperacion', {'email': 'malo'}),
    ('password/restablecer', {}), ('password/restablecer', {'token': 'corto', 'nuevaPassword': NUEVA}),
    ('password/restablecer', {'token': TOKEN, 'nuevaPassword': 123}),
])
def test_esquema_400(monkeypatch, ruta, datos):
    monkeypatch.setattr(psycopg, 'connect', MagicMock(side_effect=AssertionError('No conectar')))
    res = post(ruta, datos)
    assert res.status_code == 400
    assert TOKEN not in res.text and NUEVA not in res.text


def test_auditoria_fallida_aborta(simulada, monkeypatch):
    conn = preparar(simulada)
    monkeypatch.setattr(auditoria, 'registrar', MagicMock(side_effect=RuntimeError('Fallo de escritura')))
    with pytest.raises(RuntimeError):
        restablecer()
    assert conn.__exit__.call_args.args[0] is RuntimeError


@pytest.mark.parametrize('ruta', ['password/recuperacion', 'verificacion-email/reenviar'])
def test_smtp_fallido_no_expone_secretos(simulada, monkeypatch, caplog, ruta):
    conn, _, usuario = simulada
    usuario['estado'] = 'ACTIVA' if ruta.startswith('password') else 'PENDIENTE'
    conn.execute.return_value.fetchone.return_value = usuario
    def falla(destino, asunto, texto):
        raise RuntimeError(texto + NUEVA)
    monkeypatch.setattr(correo, 'enviar', falla)
    res = post(ruta, {'email': usuario['email']})
    assert res.status_code == 202
    assert 'No se pudo enviar' in caplog.text
    assert NUEVA not in caplog.text and '?token=' not in caplog.text
    conn.__exit__.assert_called_once_with(None, None, None)


@pytest.fixture
def cuentas(monkeypatch, firmar_sesion_real):
    if os.getenv('SALVA_TEST_POSTGRES') != '1':
        pytest.skip('Requiere PostgreSQL: SALVA_TEST_POSTGRES=1')
    conectar = psycopg.connect
    esquema = 't8_' + uuid4().hex
    sql = (Path(__file__).parents[1] / 'db/SalvaBolsa_PostgreSQL.sql').read_text(encoding='utf-8')
    with conectar() as conn:
        conn.execute(sql.replace('salvabolsa', esquema))

    class Conexion:
        def __init__(self, **kwargs):
            self.conn = conectar(**kwargs)

        def execute(self, sql, params=None):
            return self.conn.execute(sql.replace('salvabolsa.', esquema + '.'), params)

        def __getattr__(self, nombre):
            return getattr(self.conn, nombre)

        def __enter__(self):
            self.conn.__enter__()
            return self

        def __exit__(self, *args):
            return self.conn.__exit__(*args)

    monkeypatch.setattr(psycopg, 'connect', Conexion)
    enviados = []
    def enviar(destino, asunto, texto):
        token = parse_qs(urlparse(texto.splitlines()[-1]).query)['token'][0]
        with psycopg.connect(row_factory=dict_row) as conn:
            assert conn.execute('SELECT id FROM salvabolsa.tokens_cuenta WHERE token_hash=%s',
                                (sha256(token.encode()).digest(),)).fetchone()
        enviados.append(token)
    monkeypatch.setattr(correo, 'enviar', enviar)
    filas = []
    try:
        with psycopg.connect(row_factory=dict_row) as conn:
            for rol in ('VECINO', 'COMERCIO'):
                uid = uuid4()
                email = f'{uid}@example.com'
                conn.execute('''INSERT INTO salvabolsa.usuarios
                    (id,email,nombre,telefono,password_hash,rol,estado,fallos_login)
                    VALUES (%s,%s,'Prueba','+56912345678',%s,%s,'ACTIVA',3)''',
                             (uid, email, hash_clave(VIEJA), rol))
                if rol == 'COMERCIO':
                    conn.execute('''INSERT INTO salvabolsa.comercios
                        (usuario_id,rut,credencial_comercial,nombre,direccion,comuna,telefono,
                         latitud,longitud,cierre_habitual,retiro_inicio_habitual,retiro_fin_habitual)
                        VALUES (%s,%s,'prueba','Prueba','Centro','Temuco','+56912345678',
                                -38,-72,'20:00','16:00','19:00')''', (uid, uuid4().hex[:12]))
                filas.append({'id': uid, 'email': email})
        yield filas, enviados
    finally:
        from psycopg import sql as composicion
        with conectar() as conn:
            conn.execute(composicion.SQL('DROP SCHEMA {} CASCADE').format(composicion.Identifier(esquema)))


def login(cuenta, password=VIEJA):
    return post('login', {'email': cuenta['email'], 'password': password})


def emitir(cuentas, indice=0):
    filas, enviados = cuentas
    assert recuperar(filas[indice]['email']).status_code == 202
    return enviados[-1]


def leer(cuenta):
    with psycopg.connect(row_factory=dict_row) as conn:
        return conn.execute('SELECT * FROM salvabolsa.usuarios WHERE id=%s', (cuenta['id'],)).fetchone()


def sesion_revocada(tokens):
    assert post('refresh', {'refreshToken': tokens['refreshToken']}).status_code == 401
    assert post('password/recuperacion', {'email': 'nadie@example.com'},
                headers={'Authorization': 'Bearer ' + tokens['accessToken']}).status_code == 401


@pytest.mark.parametrize('indice', [0, 1])
def test_feliz_claves_y_todas_las_sesiones(cuentas, indice):
    cuenta = cuentas[0][indice]
    previas = [login(cuenta).json() for _ in range(2)]
    token = emitir(cuentas, indice)
    assert restablecer(token).status_code == 204
    assert leer(cuenta)['fallos_login'] == 0
    for tokens in previas:
        sesion_revocada(tokens)
    assert login(cuenta).status_code == 401
    assert login(cuenta, NUEVA).status_code == 200
    assert restablecer(token).status_code == 409


@pytest.mark.parametrize('segundos,estado', [(1799, 204), (1800, 422)])
def test_limite_exacto(cuentas, monkeypatch, segundos, estado):
    instante = datetime.now(reloj.SANTIAGO)
    monkeypatch.setattr(reloj, 'ahora', lambda conn: instante)
    token = emitir(cuentas)
    instante += timedelta(seconds=segundos)
    res = restablecer(token)
    assert res.status_code == estado
    if estado == 422:
        assert res.json()['code'] == 'ENLACE_EXPIRADO'


def test_segundo_enlace_y_clave_debil_no_consume(cuentas):
    primero = emitir(cuentas)
    segundo = emitir(cuentas)
    assert restablecer(primero).status_code == 409
    assert restablecer(segundo, 'debil').status_code == 422
    assert restablecer(segundo).status_code == 204


@pytest.mark.parametrize('estado', ['PENDIENTE', 'ELIMINADA'])
def test_cuenta_inhabilitada_no_emite_ni_restablece(cuentas, estado):
    cuenta = cuentas[0][0]
    token = emitir(cuentas)
    with psycopg.connect() as conn:
        conn.execute('UPDATE salvabolsa.usuarios SET estado=%s WHERE id=%s', (estado, cuenta['id']))
    respuesta = recuperar(cuenta['email'])
    assert respuesta.status_code == 202
    assert respuesta.json() == recuperar('ausente@example.com').json()
    assert len(cuentas[1]) == 1
    assert restablecer(token).status_code == 404


def test_bloqueada_se_desbloquea(cuentas):
    cuenta = cuentas[0][0]
    with psycopg.connect() as conn:
        conn.execute('''UPDATE salvabolsa.usuarios SET estado='BLOQUEADA', fallos_login=5,
            bloqueado_hasta=clock_timestamp()+interval '15 minutes' WHERE id=%s''', (cuenta['id'],))
    assert restablecer(emitir(cuentas)).status_code == 204
    usuario = leer(cuenta)
    assert (usuario['estado'], usuario['fallos_login'], usuario['bloqueado_hasta']) == ('ACTIVA', 0, None)
    assert login(cuenta, NUEVA).status_code == 200


def test_dos_restablecimientos_simultaneos(cuentas):
    token = emitir(cuentas)
    barrera = Barrier(2)
    def accion():
        barrera.wait(timeout=10)
        return restablecer(token)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futuros = [pool.submit(accion) for _ in range(2)]
        respuestas = [f.result(timeout=30) for f in futuros]
    assert sorted(r.status_code for r in respuestas) == [204, 409]
    assert next(r for r in respuestas if r.status_code == 409).json()['code'] == 'ENLACE_YA_USADO'


@pytest.mark.parametrize('primero', ['login', 'restablecer'])
def test_login_concurrente_no_deja_sesion_con_clave_vieja(cuentas, monkeypatch, primero):
    cuenta = cuentas[0][0]
    token = emitir(cuentas)
    bloqueado, continuar, iniciado = Event(), Event(), Event()
    ejecutar = psycopg.connect.execute
    def ejecutar_observado(conn, sql, params=None):
        if ('usuarios' in sql and 'FOR UPDATE' in sql
                and bloqueado.is_set() and not continuar.is_set()):
            iniciado.set()
        return ejecutar(conn, sql, params)
    monkeypatch.setattr(psycopg.connect, 'execute', ejecutar_observado)
    if primero == 'login':
        original = sesiones.verificar_clave
        def verificar(*args):
            bloqueado.set()
            assert continuar.wait(timeout=10)
            return original(*args)
        monkeypatch.setattr(sesiones, 'verificar_clave', verificar)
    else:
        original = sesiones.revocar_todas
        def revocar(*args):
            bloqueado.set()
            assert continuar.wait(timeout=10)
            return original(*args)
        monkeypatch.setattr(sesiones, 'revocar_todas', revocar)
    def segunda():
        return restablecer(token) if primero == 'login' else login(cuenta)
    with ThreadPoolExecutor(max_workers=2) as pool:
        primera = pool.submit(login, cuenta) if primero == 'login' else pool.submit(restablecer, token)
        try:
            assert bloqueado.wait(timeout=10)
            otra = pool.submit(segunda)
            assert iniciado.wait(timeout=10)
        finally:
            continuar.set()
        a, b = primera.result(timeout=30), otra.result(timeout=30)
    reset, ingreso = (b, a) if primero == 'login' else (a, b)
    assert reset.status_code == 204
    assert ingreso.status_code == (200 if primero == 'login' else 401)
    if ingreso.status_code == 200:
        sesion_revocada(ingreso.json())
    with psycopg.connect(row_factory=dict_row) as conn:
        assert conn.execute('SELECT id FROM salvabolsa.sesiones WHERE revocada_at IS NULL').fetchall() == []


def test_fallo_auditoria_revierte_todo(cuentas, monkeypatch):
    cuenta = cuentas[0][0]
    tokens = login(cuenta).json()
    token = emitir(cuentas)
    antes = leer(cuenta)
    with monkeypatch.context() as parche:
        parche.setattr(auditoria, 'registrar', MagicMock(side_effect=RuntimeError('Fallo de escritura')))
        with pytest.raises(RuntimeError):
            restablecer(token)
    assert leer(cuenta) == antes
    assert post('refresh', {'refreshToken': tokens['refreshToken']}).status_code == 200
    with psycopg.connect(row_factory=dict_row) as conn:
        assert conn.execute("SELECT id FROM salvabolsa.auditoria WHERE accion='PASSWORD_RESTABLECIDA'").fetchall() == []
        assert conn.execute('SELECT consumido_at FROM salvabolsa.tokens_cuenta').fetchone()['consumido_at'] is None
    assert restablecer(token).status_code == 204
