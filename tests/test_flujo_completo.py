"""T18: recorridos HTTP con sesiones persistidas y libro financiero real."""
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import jwt
import pytest

from app.integraciones import correo, pasarela
from app.servicios import reloj, sesiones
from test_carrito import AHORA, filas, pg
from test_credenciales import claves
from test_eventos_pago import SECRETO, enviar
from test_pagos import CUERPO as PAGO
from test_registro import DATOS as VECINO
from test_registro_comercio import datos as datos_comercio
from test_contrato_rutas import validar_respuesta

# pg usa firmar para sus datos de arranque. Restauramos la función auténtica
# antes de usar las cuentas nuevas: ningún token de esos datos entra al flujo.
TOCAR_SESION_REAL = sesiones.tocar_sesion
PLANTILLA = dict(nombre='Bolsa T18', categoria='PANADERIA_PASTELERIA',
                 descripcionContenido='Pan', alergenos=['GLUTEN'], valorReferencia=9500)
SCHEDULER = 'scheduler-exclusivo-pruebas-t18'


class Flujo:
    def __init__(self, pg):
        self.pg = pg
        self.cliente = pg['cliente']
        self.tiempo = AHORA
        self.respuestas = []
        self.correos = {}
        self.reembolsos = []

    def http(self, metodo, path, estado=200, headers=None, contrato=None, **kwargs):
        r = self.cliente.request(metodo, '/api/v1' + path, headers=headers, **kwargs)
        assert r.status_code == estado, (metodo, path, r.status_code)
        self.respuestas.append((r, metodo, contrato or path))
        return r.json() if r.content else None

    def login(self, cuenta):
        r = self.http('post', '/auth/login', json={k: cuenta[k] for k in ('email', 'password')})
        return {'Authorization': 'Bearer ' + r['accessToken']}

    def vecino(self):
        cuenta = VECINO | {'email': f'{uuid4().hex}@example.com'}
        self.http('post', '/auth/registro/vecino', 201, json=cuenta)
        token = self.correos.pop(cuenta['email'])
        self.http('post', '/auth/verificacion-email/confirmar', json={'token': token})
        return cuenta, self.login(cuenta)

    def comercio(self, rut='10000013-k'):
        cuerpo = datos_comercio(**{'responsable.email': f'{uuid4().hex}@example.com', 'rutComercial': rut})
        self.http('post', '/auth/registro/comercio', 201, json=cuerpo)
        cuenta = cuerpo['responsable']
        return cuenta, self.login(cuenta)

    def publicar(self, headers, cantidad=2):
        plantilla = self.http('post', '/comercios/me/plantillas', 201, headers, json=PLANTILLA)
        publicacion = self.http('post', '/comercios/me/publicaciones', 201, headers, json={
            'plantillaId': plantilla['plantillaId'], 'cantidad': cantidad, 'valorMinimoGarantizado': 9500,
            'precioRemate': 2990, 'ventanaInicio': AHORA.replace(hour=19).isoformat(),
            'ventanaFin': AHORA.replace(hour=20).isoformat(), 'declaracionSanitaria': True})
        return plantilla['plantillaId'], publicacion['publicacionId']

    def agregar(self, publicacion, headers):
        r = self.http('post', '/vecinos/me/carrito/items', 201, idem(headers),
                      json={'publicacionId': publicacion, 'cantidad': 1})
        return next(p for p in r['pedidos'] if any(i['publicacionId'] == publicacion for i in p['items']))

    def historial(self, pedido, headers, estado):
        path = '/vecinos/me/pedidos/' + pedido['pedidoId']
        detalle = self.http('get', path, headers=headers, contrato='/vecinos/me/pedidos/{pedidoId}')
        assert detalle['estado'] == estado
        lista = self.http('get', '/vecinos/me/pedidos', headers=headers)
        coincidencias = [p for p in lista['items'] if p['pedidoId'] == pedido['pedidoId']]
        assert len(coincidencias) == 1 and coincidencias[0]['estado'] == estado
        return detalle

    def historial_pendiente(self, pedido, headers):
        # Ambos endpoints comparten la representación pendiente de vista_pedido.
        self.http('get', '/vecinos/me/pedidos/' + pedido['pedidoId'], 500, headers,
                  contrato='/vecinos/me/pedidos/{pedidoId}')
        self.http('get', '/vecinos/me/pedidos', 500, headers)

    def pagar(self, pedido, headers):
        pago = self.http('post', '/vecinos/me/pedidos/' + pedido['pedidoId'] + '/pago', 201,
                         idem(headers), contrato='/vecinos/me/pedidos/{pedidoId}/pago', json=PAGO)
        return dict(eventId=str(uuid4()), tipo='PAGO_APROBADO', ocurridoEn=self.tiempo.isoformat(),
                    sesionPagoId=pago['sesionPagoId'], numeroPedido=pedido['numeroPedido'],
                    monto=pago['monto'], moneda='CLP', transaccionId=str(uuid4()))

    def evento(self, datos):
        r = enviar(self.cliente, datos)
        assert r.status_code == 200
        self.respuestas.append((r, 'post', '/webhooks/pasarela/pagos'))
        return r.json()

    def proceso(self, nombre, **kwargs):
        return self.http('post', '/internal/procesos/' + nombre,
                         headers={'X-Scheduler-Key': SCHEDULER}, **kwargs)

    def contrato(self):
        for respuesta, metodo, path in self.respuestas:
            validar_respuesta(respuesta, metodo, path)


def idem(headers):
    return headers | {'X-Idempotency-Key': str(uuid4())}


@pytest.fixture
def flujo(pg, claves, monkeypatch):
    f = Flujo(pg)
    monkeypatch.setattr(sesiones, 'tocar_sesion', TOCAR_SESION_REAL)
    monkeypatch.setattr(reloj, 'ahora', lambda conn: f.tiempo)

    class FechaJWT(datetime):
        @classmethod
        def now(cls, tz=None):
            return f.tiempo.astimezone(tz)

    monkeypatch.setattr(jwt.api_jwt, 'datetime', FechaJWT)
    monkeypatch.setenv('SALVABOLSA_GEOCODIFICACION', 'simulador')
    monkeypatch.setenv('SALVABOLSA_PASARELA', 'simulador')
    monkeypatch.setenv('SALVABOLSA_PASARELA_SECRETO', SECRETO)
    monkeypatch.setenv('SALVABOLSA_SCHEDULER_KEY', SCHEDULER)

    def recibir(destino, asunto, texto):
        parametros = parse_qs(urlparse(texto.splitlines()[-1]).query)
        if 'token' in parametros:
            f.correos[destino] = parametros['token'][0]

    monkeypatch.setattr(correo, 'enviar', recibir)
    original = pasarela.reembolsar

    def reembolsar(**kwargs):
        referencia = original(**kwargs)
        f.reembolsos.append((referencia, kwargs['monto']))
        return referencia

    monkeypatch.setattr(pasarela, 'reembolsar', reembolsar)
    return f


def comprobar_dinero(pg):
    for pago in filas(pg, 'SELECT * FROM salvabolsa.pagos'):
        movimientos = filas(pg, 'SELECT * FROM salvabolsa.movimientos_financieros WHERE pago_id=%s', (pago['id'],))
        assert all(type(m['monto_clp']) is int and m['monto_clp'] > 0 for m in movimientos)
        entrada = sum(m['monto_clp'] for m in movimientos if m['origen'] == 'EXTERNO')
        saldos = {estado: sum((m['monto_clp'] if m['destino'] == estado else 0) -
                              (m['monto_clp'] if m['origen'] == estado else 0) for m in movimientos)
                  for estado in ('EN_CUSTODIA', 'DISPONIBLE', 'REEMBOLSADO')}
        assert entrada == (pago['monto_clp'] if pago['estado'] == 'APROBADO' else 0)
        assert entrada == sum(saldos.values()) and min(saldos.values()) >= 0
    for liquidacion in filas(pg, 'SELECT * FROM salvabolsa.liquidaciones'):
        assert liquidacion['comercio_clp'] + liquidacion['vecino_clp'] == liquidacion['total_clp']
        movimientos = filas(pg, 'SELECT * FROM salvabolsa.movimientos_financieros WHERE liquidacion_id=%s',
                             (liquidacion['id'],))
        assert sum(m['monto_clp'] for m in movimientos if m['destino'] == 'DISPONIBLE') == liquidacion['comercio_clp']
        if liquidacion['tipo'] == 'NO_RETIRO':
            assert liquidacion['vecino_clp'] == liquidacion['total_clp'] * 30 // 100
        else:
            assert liquidacion['comercio_clp'] == liquidacion['total_clp']


def comprobar_estados(pg, pedido, estados):
    registros = filas(pg, '''SELECT p.estado AS pedido, r.estado AS reserva, b.estado AS bolsa
        FROM salvabolsa.pedidos p JOIN salvabolsa.detalles_pedido d ON d.pedido_id=p.id
        JOIN salvabolsa.reservas r ON r.detalle_id=d.id JOIN salvabolsa.bolsas b ON b.id=r.bolsa_id
        WHERE p.id=%s''', (pedido['pedidoId'],))
    assert registros
    assert {(r['pedido'], r['reserva'], r['bolsa']) for r in registros} == {estados}


@pytest.mark.parametrize('final', ['retiro', 'no_retiro', 'retencion_vencida'])
def test_flujo_http(flujo, final):
    f = flujo
    cuenta, vecino = f.vecino()
    _, comercio = f.comercio()
    _, publicacion = f.publicar(comercio)
    descubrimiento = f.http('get', '/publicaciones/cercanas', headers=vecino, params={'comuna': 'TEMUCO'})
    assert publicacion in {p['publicacionId'] for p in descubrimiento['items']}
    pedido = f.agregar(publicacion, vecino)
    f.historial(pedido, vecino, 'RESERVADA')
    if final == 'retencion_vencida':
        f.tiempo += timedelta(minutes=10)
        f.proceso('retenciones/liberar')
        detalle = f.historial(pedido, vecino, 'ANULADA')
        assert detalle['items'][0]['estadoBolsa'] == 'DISPONIBLE'
        comprobar_estados(f.pg, pedido, ('ANULADO', 'VENCIDA', 'DISPONIBLE'))
        listado = f.http('get', '/publicaciones/cercanas', headers=vecino, params={'comuna': 'TEMUCO'})
        assert next(p for p in listado['items'] if p['publicacionId'] == publicacion)['bolsasDisponibles'] == 2
        assert not filas(f.pg, 'SELECT id FROM salvabolsa.pagos')
    else:
        evento = f.pagar(pedido, vecino)
        f.historial(pedido, vecino, 'RESERVADA')
        assert f.evento(evento)['efecto'] == 'PEDIDO_CONFIRMADO'
        assert f.evento(evento)['resultado'] == 'DUPLICADO_IGNORADO'
        f.historial(pedido, vecino, 'CONFIRMADA')
        comprobar_estados(f.pg, pedido, ('CONFIRMADO', 'ADJUDICADA', 'RESERVADA'))
        if final == 'retiro':
            f.tiempo = AHORA.replace(hour=19)
            vecino = f.login(cuenta)
            credencial = f.http('get', '/vecinos/me/pedidos/' + pedido['pedidoId'] + '/credencial',
                                headers=vecino, contrato='/vecinos/me/pedidos/{pedidoId}/credencial')
            validacion = f.http('post', '/comercios/me/validaciones-retiro', headers=comercio,
                                json={'metodo': 'QR', 'qrToken': credencial['qrToken']})
            f.historial(pedido, vecino, 'CONFIRMADA')
            cabecera_entrega = idem(comercio)
            ruta_entrega = '/comercios/me/validaciones-retiro/' + validacion['validacionId'] + '/confirmar'
            entrega = f.http('post', ruta_entrega, headers=cabecera_entrega,
                             contrato='/comercios/me/validaciones-retiro/{validacionId}/confirmar')
            repetida = f.http('post', ruta_entrega, headers=cabecera_entrega,
                              contrato='/comercios/me/validaciones-retiro/{validacionId}/confirmar')
            assert repetida == entrega
            f.historial(pedido, vecino, 'RETIRADA')
            comprobar_estados(f.pg, pedido, ('RETIRADO', 'RETIRADA', 'RETIRADA'))
        else:
            f.tiempo = AHORA.replace(hour=21)
            cierre = f.proceso('cierre/liquidar-no-retiro')
            assert cierre['totalCompensado'] == 2093 and cierre['totalReembolsado'] == 897
            assert f.proceso('cierre/liquidar-no-retiro')['liquidaciones'] == []
            vecino = f.login(cuenta)
            f.historial_pendiente(pedido, vecino)
            # Repetir el evento aprobado activa el envío pendiente en el webhook,
            # sin invocar servicios ni fabricar referencias de la pasarela.
            f.evento(evento)
            assert len(f.reembolsos) == 1
            referencia, monto = f.reembolsos[0]
            devolucion = evento | dict(eventId=str(uuid4()), tipo='REEMBOLSO_COMPLETADO',
                                      reembolsoId=referencia, monto=monto, ocurridoEn=f.tiempo.isoformat())
            assert f.evento(devolucion)['efecto'] == 'REEMBOLSO_CONFIRMADO'
            assert f.evento(devolucion)['resultado'] == 'DUPLICADO_IGNORADO'
            detalle = f.historial(pedido, vecino, 'EXPIRADA_NO_SHOW')
            assert detalle['reembolsos'][0]['estado'] == 'COMPLETADO'
            comprobar_estados(f.pg, pedido, ('NO_RETIRADO', 'NO_RETIRADA', 'EXPIRADA'))
        liquidaciones = filas(f.pg, 'SELECT * FROM salvabolsa.liquidaciones WHERE pedido_id=%s',
                              (pedido['pedidoId'],))
        assert len(liquidaciones) == 1
        liquidacion = liquidaciones[0]
        assert liquidacion['total_clp'] == pedido['total'] == 2990
        movimientos = filas(f.pg, 'SELECT * FROM salvabolsa.movimientos_financieros WHERE pago_id=%s',
                             (liquidacion['pago_id'],))
        assert sum(m['monto_clp'] for m in movimientos if m['destino'] == 'REEMBOLSADO') == liquidacion['vecino_clp']
        assert sum(m['monto_clp'] for m in movimientos if m['origen'] == 'EN_CUSTODIA') == pedido['total']
    comprobar_dinero(f.pg)
    f.contrato()


@pytest.fixture(params=[pytest.param('no_retiro', marks=pytest.mark.xfail(
    strict=True, reason='El contrato exige al menos un intento de reembolso')), 'retencion_vencida'])
def detalle_pendiente(flujo, request):
    f = flujo
    cuenta, vecino = f.vecino()
    _, comercio = f.comercio()
    _, publicacion = f.publicar(comercio)
    pedido = f.agregar(publicacion, vecino)
    if request.param == 'no_retiro':
        assert f.evento(f.pagar(pedido, vecino))['efecto'] == 'PEDIDO_CONFIRMADO'
        f.tiempo = AHORA.replace(hour=21)
        f.proceso('cierre/liquidar-no-retiro')
        vecino = f.login(cuenta)
        assert filas(f.pg, 'SELECT intentos FROM salvabolsa.reembolsos') == [{'intentos': 0}]
        comprobar_estados(f.pg, pedido, ('NO_RETIRADO', 'NO_RETIRADA', 'EXPIRADA'))
    else:
        f.tiempo += timedelta(minutes=10)
        f.proceso('retenciones/liberar')
        comprobar_estados(f.pg, pedido, ('ANULADO', 'VENCIDA', 'DISPONIBLE'))
    comprobar_dinero(f.pg)
    return f.cliente.get('/api/v1/vecinos/me/pedidos/' + pedido['pedidoId'], headers=vecino)


def test_detalle_pendiente_responde_200(detalle_pendiente):
    assert detalle_pendiente.status_code == 200


# Cada operación publicada cuyo recurso se identifica en el path; las rutas
# públicas pendientes se controlan mediante el inventario del contrato.
ACCESOS = [
    ('get', '/comercios/me/plantillas/{plantillaId}', None, 'comercio'),
    ('put', '/comercios/me/plantillas/{plantillaId}', PLANTILLA, 'comercio'),
    ('post', '/comercios/me/plantillas/{plantillaId}/archivar', None, 'comercio'),
    ('get', '/comercios/me/publicaciones/{publicacionId}', None, 'comercio'),
    ('get', '/comercios/me/publicaciones/{publicacionId}/similar', None, 'comercio'),
    ('post', '/comercios/me/publicaciones/{publicacionId}/despublicar', {'cantidad': 1}, 'comercio'),
    ('delete', '/vecinos/me/carrito/items/{itemId}', None, 'vecino'),
    ('get', '/vecinos/me/pedidos/{pedidoId}', None, 'vecino'),
    ('post', '/vecinos/me/pedidos/{pedidoId}/pago', PAGO, 'vecino'),
    ('get', '/vecinos/me/pedidos/{pedidoId}/credencial', None, 'vecino'),
    ('post', '/comercios/me/validaciones-retiro/{validacionId}/confirmar', None, 'comercio'),
]


def test_inventario_accesos_identificadores():
    from test_contrato_rutas import operaciones
    from test_retiros_fondos import ACCESOS_RETIROS_FONDOS
    from app.main import app
    # Los retiros usan su escenario de cuenta cifrada y prueban acceso ajeno con 404.
    assert {(m, p) for m, p in operaciones(app.openapi(), '/api/v1') if '{' in p} == {
        (m, p) for m, p, _, _ in ACCESOS} | ACCESOS_RETIROS_FONDOS | {('get', '/publicaciones/{publicacionId}')}


@pytest.mark.parametrize('metodo,path,cuerpo,rol', ACCESOS)
def test_accesos_cruzados(flujo, metodo, path, cuerpo, rol):
    f = flujo
    cuenta, vecino = f.vecino()
    _, otro_vecino = f.vecino()
    _, comercio = f.comercio()
    _, otro_comercio = f.comercio('10000004-0')
    plantilla, publicacion = f.publicar(comercio)
    pedido = f.agregar(publicacion, vecino)
    ids = dict(plantillaId=plantilla, publicacionId=publicacion,
               pedidoId=pedido['pedidoId'], itemId=pedido['items'][0]['itemId'])
    if 'validacionId' in path or 'credencial' in path:
        f.evento(f.pagar(pedido, vecino))
        f.tiempo = AHORA.replace(hour=19)
        vecino = f.login(cuenta)
        # El otro vecino también necesita una sesión vigente tras avanzar la hora.
        # Su cuenta se crea nuevamente para que las credenciales sean reales.
        _, otro_vecino = f.vecino()
        credencial = f.http('get', '/vecinos/me/pedidos/' + pedido['pedidoId'] + '/credencial',
                            headers=vecino, contrato='/vecinos/me/pedidos/{pedidoId}/credencial')
        validacion = f.http('post', '/comercios/me/validaciones-retiro', headers=comercio,
                            json={'metodo': 'QR', 'qrToken': credencial['qrToken']})
        ids['validacionId'] = validacion['validacionId']
    titular, ajeno, equivocado = ((comercio, otro_comercio, vecino) if rol == 'comercio'
                                 else (vecino, otro_vecino, comercio))
    for headers, identificadores, esperado in [
        ({}, ids, 401), (ajeno, ids, 403), (equivocado, ids, 403),
        (titular, {k: str(uuid4()) for k in ids}, 404),
        (titular, {k: 'mal' for k in ids}, 400),
    ]:
        f.http(metodo, path.format(**identificadores), esperado, idem(headers), contrato=path, json=cuerpo)
    f.contrato()


def test_detalle_publico_de_la_bolsa(flujo):
    _, comercio = flujo.comercio()
    _, vecino = flujo.vecino()
    _, publicacion = flujo.publicar(comercio, cantidad=1)
    contrato = '/publicaciones/{publicacionId}'
    ruta = '/publicaciones/' + publicacion

    def consultar(**kwargs):
        return flujo.http('get', ruta, contrato=contrato, **kwargs)

    oferta = consultar()
    assert 'distanciaMetros' not in oferta
    assert oferta['agregable'] and oferta['bolsasDisponibles'] == 1
    assert (oferta['ahorroMinimo'], oferta['descuentoPorcentaje']) == (6510, 69)
    assert oferta['alergenos'] == PLANTILLA['alergenos']
    assert oferta['descripcionContenido'] == PLANTILLA['descripcionContenido']
    assert '30 %' in oferta['avisos']['reglaNoRetiro']
    assert '70 %' in oferta['avisos']['reglaNoRetiro']
    ubicacion = oferta['comercio']['ubicacion']
    assert consultar(headers=vecino, params=ubicacion)['distanciaMetros'] == 0
    assert consultar(headers=vecino)['distanciaMetros'] == consultar(params={'comuna': VECINO['comuna']})['distanciaMetros']
    assert consultar(estado=400, params={'lat': ubicacion['lat']})['code'] == 'VALIDACION_ESQUEMA'
    assert consultar(estado=401, headers={'Authorization': 'Bearer invalido'})['code'] == 'CREDENCIALES_INVALIDAS'
    for identificador, estado in [('incorrecto', 400), (str(uuid4()), 404)]:
        flujo.http('get', '/publicaciones/' + identificador, estado, contrato=contrato)

    flujo.agregar(publicacion, vecino)
    agotada = consultar()
    assert agotada['bolsasDisponibles'] == 0 and not agotada['agregable']
    _, otra = flujo.publicar(comercio)
    flujo.tiempo = AHORA.replace(hour=20)
    vencida = flujo.http('get', '/publicaciones/' + otra, contrato=contrato)
    assert vencida['bolsasDisponibles'] == 0 and not vencida['agregable']
    flujo.contrato()
