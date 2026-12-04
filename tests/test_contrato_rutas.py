"""RD-05: superficie publicada y respuestas contra el contrato versionado."""
from datetime import datetime
from pathlib import Path
import re
from uuid import UUID

import pytest
import yaml

from app.main import app

CONTRATO = yaml.safe_load((Path(__file__).resolve().parents[1] / 'docs/openapi.yaml').read_text(encoding='utf-8'))
METODOS = {'get', 'post', 'put', 'patch', 'delete', 'head', 'options'}
# Perfil comercial y cuenta de abono todavía no tienen router publicado.
# Resumen, saldo, movimientos y webhook de transferencias siguen pendientes.
# El módulo de detalle público existe, pero main no publica esa operación.
PENDIENTES = {
    ('get', '/comercios/me'): 'Perfil comercial pendiente',
    ('patch', '/comercios/me'): 'Edición de perfil comercial pendiente',
    ('put', '/comercios/me/cuenta-abono'): 'Cuenta de abono pendiente',
    ('get', '/publicaciones/{publicacionId}'): 'Detalle público no incluido en main',
    ('get', '/comercios/me/finanzas/resumen-semanal'): 'Finanzas pendiente',
    ('get', '/comercios/me/finanzas/saldo'): 'Finanzas pendiente',
    ('get', '/comercios/me/finanzas/movimientos'): 'Finanzas pendiente',
    ('post', '/webhooks/pasarela/transferencias'): 'Eventos de transferencias pendiente',
}


# Valores publicados y contractuales exactos: retirar o actualizar la excepción
# requiere revisar cualquier cambio, incluso cuando se resuelva la diferencia.
DIFERENCIAS_PARAMETROS = {
    ('get', '/vecinos/me/pedidos'): {
        'motivo': 'pendiente: Orlando, metadatos de paginación',
        'parametros': {
            ('query', 'page'): (
                (False, 'form', True, dict(type='integer', minimum=0, maximum=2147483647, default=0)),
                (False, 'form', True, dict(type='integer', format='int32', minimum=0, default=0))),
            ('query', 'size'): (
                (False, 'form', True, dict(type='integer', minimum=1, maximum=100, default=20)),
                (False, 'form', True, dict(type='integer', format='int32', minimum=1, maximum=100, default=20))),
        },
    },
}


def resolver(nodo, documento=CONTRATO):
    while '$ref' in nodo:
        referencia = nodo['$ref']
        assert referencia.startswith('#/')
        base = documento
        for parte in referencia[2:].split('/'):
            base = base[parte]
        nodo = base | {k: v for k, v in nodo.items() if k != '$ref'}
    return nodo


def operaciones(documento, prefijo=''):
    return {(m, p.removeprefix(prefijo)): o for p, v in documento['paths'].items()
            for m, o in v.items() if m in METODOS}


def test_inventario_explicito():
    publicadas = operaciones(app.openapi(), '/api/v1')
    previstas = operaciones(CONTRATO)
    assert set(publicadas) <= set(previstas)
    assert set(previstas) - set(publicadas) == set(PENDIENTES)
    assert all(PENDIENTES.values())


def parametros(documento, path, metodo):
    ruta = documento['paths'][path]
    resultado = {}
    for parametro in ruta.get('parameters', []) + ruta[metodo].get('parameters', []):
        p = resolver(parametro, documento)
        estilo = p.get('style', 'form' if p['in'] in ('query', 'cookie') else 'simple')
        resultado[p['in'], p['name'].lower() if p['in'] == 'header' else p['name']] = (
            p.get('required', False), estilo, p.get('explode', estilo == 'form'),
            forma_parametro(p['schema'], documento))
    return resultado


def forma_parametro(esquema, documento):
    s = resolver(esquema, documento)
    # OpenAPI 3.1 expresa opcionales mediante anyOf; 3.0 mediante required=false.
    if 'anyOf' in s:
        ramas = [r for r in s['anyOf'] if r.get('type') != 'null']
        if len(ramas) == 1:
            s = resolver(ramas[0], documento) | {k: v for k, v in s.items() if k != 'anyOf'}
    claves = ('type', 'format', 'enum', 'pattern', 'minimum', 'maximum', 'minLength', 'maxLength', 'default')
    salida = {k: s[k] for k in claves if k in s and s[k] is not None}
    if 'enum' in salida:
        salida['enum'] = sorted(salida['enum'])
    if 'items' in s:
        salida['items'] = forma_parametro(s['items'], documento)
    return salida


@pytest.mark.parametrize('metodo,path', sorted(operaciones(app.openapi(), '/api/v1')))
def test_operacion_publicada(metodo, path):
    publicado = app.openapi()
    real = publicado['paths']['/api/v1' + path][metodo]
    esperado = CONTRATO['paths'][path][metodo]
    assert real['operationId'] == esperado['operationId']
    assert {str(c) for c in real['responses'] if str(c).startswith('2')} == {
        str(c) for c in esperado['responses'] if str(c).startswith('2')}
    reales = parametros(publicado, '/api/v1' + path, metodo)
    esperados = parametros(CONTRATO, path, metodo)
    diferencias = {k: (reales.get(k), esperados.get(k)) for k in reales.keys() | esperados.keys()
                   if reales.get(k) != esperados.get(k)}
    conocida = DIFERENCIAS_PARAMETROS.get((metodo, path))
    assert diferencias == (conocida['parametros'] if conocida else {}), (
        conocida['motivo'] if conocida else 'Diferencia no prevista', diferencias)



def validar(valor, esquema, ubicacion='$'):
    """Subconjunto usado por el contrato; nunca muestra valores sensibles."""
    s = resolver(esquema)
    if valor is None and s.get('nullable'):
        return
    for union in ('oneOf', 'anyOf'):
        if union in s:
            validas = 0
            for rama in s[union]:
                try:
                    validar(valor, rama, ubicacion)
                    validas += 1
                except AssertionError:
                    pass
            assert validas == 1 if union == 'oneOf' else validas >= 1, ubicacion
            return
    if 'allOf' in s:
        combinado = {k: v for k, v in s.items() if k != 'allOf'}
        for rama in s['allOf']:
            rama = resolver(rama)
            combinado = combinado | {k: v for k, v in rama.items() if k not in ('properties', 'required')}
            combinado['properties'] = combinado.get('properties', {}) | rama.get('properties', {})
            combinado['required'] = combinado.get('required', []) + rama.get('required', [])
        return validar(valor, combinado, ubicacion)
    tipo = s.get('type')
    tipos = {'object': dict, 'array': list, 'string': str, 'integer': int, 'boolean': bool}
    if tipo in tipos:
        assert type(valor) is tipos[tipo], ubicacion
    elif tipo == 'number':
        assert type(valor) in (int, float), ubicacion
    if 'enum' in s:
        assert valor in s['enum'], ubicacion
    if isinstance(valor, dict):
        props = s.get('properties', {})
        assert set(s.get('required', [])) <= valor.keys(), ubicacion + ': obligatorios'
        assert valor.keys() <= props.keys(), ubicacion + ': campos adicionales'
        for campo, dato in valor.items():
            validar(dato, props[campo], ubicacion + '.' + campo)
    elif isinstance(valor, list):
        assert len(valor) >= s.get('minItems', 0), ubicacion
        assert len(valor) <= s.get('maxItems', float('inf')), ubicacion
        for dato in valor:
            validar(dato, s.get('items', {}), ubicacion + '[]')
    elif isinstance(valor, str):
        assert len(valor) >= s.get('minLength', 0), ubicacion
        assert len(valor) <= s.get('maxLength', float('inf')), ubicacion
        if 'pattern' in s:
            assert re.search(s['pattern'], valor), ubicacion + ': patrón'
        try:
            if s.get('format') == 'uuid':
                UUID(valor)
            elif s.get('format') == 'date-time':
                assert datetime.fromisoformat(valor.replace('Z', '+00:00')).tzinfo, ubicacion
        except ValueError:
            raise AssertionError(ubicacion + ': formato') from None
    elif type(valor) in (int, float):
        assert s.get('minimum', -float('inf')) <= valor <= s.get('maximum', float('inf')), ubicacion


def validar_respuesta(respuesta, metodo, path):
    operacion = CONTRATO['paths'][path][metodo.lower()]
    assert str(respuesta.status_code) in operacion['responses'], path
    definicion = resolver(operacion['responses'][str(respuesta.status_code)])
    if 'content' in definicion:
        validar(respuesta.json(), definicion['content']['application/json']['schema'], path)
    else:
        assert not respuesta.content, path


@pytest.mark.parametrize('dato', [{}, {'estado': 'OTRO'}, {'estado': 'ACTIVA', 'extra': 1}, {'estado': 'activa'}])
def test_validador_rechaza_obligatorios_extras_enum_patron(dato):
    with pytest.raises(AssertionError):
        validar(dato, {'type': 'object', 'required': ['estado'], 'properties': {
            'estado': {'type': 'string', 'enum': ['ACTIVA', 'activa'], 'pattern': '^[A-Z]+$'}}})


def test_routers_sin_operaciones_duplicadas():
    from fastapi import APIRouter
    from app import main

    rutas = [ruta for valor in vars(main).values() if isinstance(valor, APIRouter)
             for ruta in valor.routes]
    operaciones = [ruta.operation_id for ruta in rutas]
    endpoints = [(metodo, ruta.path) for ruta in rutas for metodo in ruta.methods]
    assert all(operaciones)
    assert len(operaciones) == len(set(operaciones))
    assert len(endpoints) == len(set(endpoints))
