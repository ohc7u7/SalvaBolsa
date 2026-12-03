from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
from pathlib import Path
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
import pytest
import yaml
from fastapi.testclient import TestClient

from app.main import app
from app.servicios import reloj
from app.servicios.geo import distancia_metros

BASE = '/api/v1/publicaciones/cercanas'
AHORA = datetime(2026, 12, 3, 15, tzinfo=timezone.utc)


def fila(numero=1, **cambios):
    return dict(id=UUID(int=numero), nombre='Bolsa del día', precio_clp=2990, valor_minimo_clp=9500,
                inicio_at=AHORA + timedelta(hours=1), fin_at=AHORA + timedelta(hours=2),
                limite_retiro_at=AHORA + timedelta(hours=2, minutes=15), cierre_at=AHORA + timedelta(hours=3),
                comercio_id=UUID(int=100), comercio_nombre='Panadería Los Aromos', direccion='Prueba 123',
                comuna='Temuco', latitud=Decimal('-38.7359'), longitud=Decimal('-72.5904'),
                categoria='Panadería y pastelería', disponibles=2) | cambios


@pytest.fixture
def consulta(monkeypatch):
    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = [fila()]
    conn.execute.return_value.fetchone.return_value = {'comuna': 'Padre Las Casas'}
    monkeypatch.setattr(psycopg, 'connect', lambda **kwargs: nullcontext(conn))
    monkeypatch.setattr(reloj, 'ahora', lambda conn: AHORA)
    return TestClient(app), conn


def test_tarjeta_contrato(consulta):
    cliente, _ = consulta
    res = cliente.get(BASE, params={'comuna': 'TEMUCO'})
    assert res.status_code == 200
    datos = res.json()
    esquemas = yaml.safe_load(Path('docs/openapi.yaml').read_text(encoding='utf-8'))['components']['schemas']
    assert set(datos) == set(esquemas['PaginaPublicacionesCercanas']['properties'])
    tarjeta = datos['items'][0]
    assert set(tarjeta) == set(esquemas['PublicacionBase']['properties'])
    assert set(tarjeta['comercio']) == set(esquemas['ComercioResumen']['properties'])
    assert set(tarjeta['ventana']) == set(esquemas['VentanaRetiro']['properties'])
    assert tarjeta['distanciaMetros'] == 0
    assert tarjeta['bolsasDisponibles'] == 2
    assert tarjeta['descuentoPorcentaje'] == 69
    assert tarjeta['categoria'] == 'PANADERIA_PASTELERIA'
    assert tarjeta['precioRemate'] == 2990
    assert tarjeta['valorMinimoGarantizado'] == 9500
    assert datos['horaServidor'] == AHORA.astimezone(reloj.SANTIAGO).isoformat()
    assert all(valor.endswith('-03:00') for valor in tarjeta['ventana'].values())
    assert datos['meta'] == {'page': 0, 'size': 20, 'totalItems': 1, 'totalPages': 1}
    assert app.openapi()['paths'][BASE]['get']['operationId'] == 'descubrirPublicacionesCercanas'


@pytest.mark.parametrize('q,cantidad', [('aromos', 1), ('PANADERIA', 1), ('pasteleria', 1),
                                      ('%', 0), ('_', 0), ('', 1), ('   ', 1), ('inexistente', 0)])
def test_busqueda(consulta, q, cantidad):
    cliente, _ = consulta
    res = cliente.get(BASE, params={'comuna': 'TEMUCO', 'q': q})
    assert res.status_code == 200
    assert len(res.json()['items']) == cantidad


def test_categorias_radio_y_paginacion(consulta):
    cliente, conn = consulta
    conn.execute.return_value.fetchall.return_value = [fila(3, categoria='Lácteos'), fila(2), fila(1, categoria='Abarrotes')]
    params = [('comuna', 'TEMUCO'), ('categorias', 'LACTEOS'), ('categorias', 'PANADERIA_PASTELERIA')]
    assert [i['publicacionId'] for i in cliente.get(BASE, params=params).json()['items']] == [str(UUID(int=2)), str(UUID(int=3))]
    ids = []
    for page in range(4):
        datos = cliente.get(BASE, params={'comuna': 'TEMUCO', 'size': 1, 'page': page}).json()
        assert datos['meta']['totalPages'] == 3
        ids.extend(i['publicacionId'] for i in datos['items'])
    assert ids == [str(UUID(int=i)) for i in range(1, 4)]
    conn.execute.return_value.fetchall.return_value = [fila(latitud=Decimal('-38.74'))]
    distancia = distancia_metros(-38.7359, -72.5904, -38.74, -72.5904)
    for radio, cantidad in [(distancia, 1), (distancia - 1, 0)]:
        assert len(cliente.get(BASE, params={'comuna': 'TEMUCO', 'radioMetros': radio}).json()['items']) == cantidad


@pytest.mark.parametrize('params', [{'lat': 91, 'lng': 0}, {'lng': 181}, {'lat': 'nan'}, {'lat': 'inf'},
                                    {'categorias': 'OTRA'}, {'comuna': 'OTRA'}, {'radioMetros': 99},
                                    {'radioMetros': 30001}, {'page': -1}, {'size': 0}, {'size': 101}, {'q': 'x' * 61}])
def test_parametros_invalidos(consulta, params):
    cliente, conn = consulta
    res = cliente.get(BASE, params={'comuna': 'TEMUCO'} | params)
    assert (res.status_code, res.json()['code']) == (400, 'VALIDACION_ESQUEMA')
    conn.execute.assert_not_called()


@pytest.mark.parametrize('params,codigo,campo', [({'lat': -38.7}, 'VALIDACION_ESQUEMA', 'lng'),
    ({'lng': -72.6}, 'VALIDACION_ESQUEMA', 'lat'), ({}, 'UBICACION_REQUERIDA', 'comuna'),
    ({'lat': -33.4489, 'lng': -70.6693}, 'FUERA_DE_ZONA_PILOTO', 'lat,lng')])
def test_errores_ubicacion(consulta, params, codigo, campo):
    cliente, _ = consulta
    res = cliente.get(BASE, params=params)
    assert res.status_code == (400 if codigo == 'VALIDACION_ESQUEMA' else 422)
    assert res.json()['code'] == codigo
    assert res.json()['details'][0]['campo'] == campo


def test_origenes_http(consulta, firmar):
    cliente, _ = consulta
    vecino = firmar(uuid4(), rol='VECINO')
    comercio = firmar(uuid4(), uuid4())
    assert cliente.get(BASE, headers=vecino, params={'comuna': 'TEMUCO'}).json()['origenUbicacion'] == 'COMUNA_PERFIL'
    assert cliente.get(BASE, headers=vecino, params={'lat': -38.7, 'lng': -72.6}).json()['origenUbicacion'] == 'GPS_DISPOSITIVO'
    assert cliente.get(BASE, headers=comercio).status_code == 422
    assert cliente.get(BASE, headers=comercio, params={'comuna': 'TEMUCO'}).json()['origenUbicacion'] == 'COMUNA_PARAMETRO'


@pytest.mark.parametrize('valor', ['', 'Basic falso', 'Bearer', 'Bearer falso'])
def test_token_invalido(consulta, firmar_sesion_real, valor):
    cliente, conn = consulta
    res = cliente.get(BASE, headers={'Authorization': valor}, params={'comuna': 'TEMUCO'})
    assert (res.status_code, res.json()['code']) == (401, 'CREDENCIALES_INVALIDAS')
    conn.execute.assert_not_called()


def test_token_vencido(consulta, firmar):
    cliente, conn = consulta
    res = cliente.get(BASE, headers=firmar(uuid4(), rol='VECINO', segundos=-10))
    assert (res.status_code, res.json()['code']) == (401, 'TOKEN_EXPIRADO')
    conn.execute.assert_not_called()


def test_lista_vacia(consulta):
    cliente, conn = consulta
    conn.execute.return_value.fetchall.return_value = []
    res = cliente.get(BASE, params={'comuna': 'TEMUCO'})
    assert res.status_code == 200
    assert res.json()['items'] == []
    assert res.json()['meta']['totalPages'] == 0


@pytest.mark.skipif(os.getenv('SALVA_TEST_POSTGRES') != '1', reason='Requiere base local migrada')
def test_stock_cierre_y_estado_comercio_postgres(monkeypatch):
    with psycopg.connect(row_factory=dict_row) as conn, conn.transaction(force_rollback=True):
        usuario = conn.execute("""
            INSERT INTO salvabolsa.usuarios(email,nombre,telefono,password_hash,rol,estado)
            VALUES (%s,'Prueba','+56912345678','prueba','COMERCIO','ACTIVA') RETURNING id
        """, (f'{uuid4()}@example.invalid',)).fetchone()['id']
        nombre = f'Local {uuid4()}'
        comercio = conn.execute("""
            INSERT INTO salvabolsa.comercios(usuario_id,rut,credencial_comercial,nombre,direccion,comuna,
                telefono,latitud,longitud,cierre_habitual,retiro_inicio_habitual,retiro_fin_habitual)
            VALUES (%s,%s,'prueba',%s,'Prueba','Temuco','+56912345678',
                -38.7359,-72.5904,'20:00','16:00','19:00') RETURNING id
        """, (usuario, uuid4().hex[:12], nombre)).fetchone()['id']
        plantilla = conn.execute("""
            INSERT INTO salvabolsa.plantillas_bolsa(comercio_id,categoria_id,nombre,contenido_posible,
                alergenos,valor_referencia_clp)
            SELECT %s,id,'Bolsa','Pan','["GLUTEN"]',9500 FROM salvabolsa.categorias
            WHERE nombre='Panadería y pastelería' RETURNING id
        """, (comercio,)).fetchone()['id']
        politica = conn.execute('SELECT id FROM salvabolsa.politicas_negocio LIMIT 1').fetchone()['id']
        publicaciones = []
        for _ in range(4):
            publicacion = conn.execute("""
                INSERT INTO salvabolsa.publicaciones(comercio_id,plantilla_id,categoria_id,politica_id,
                    nombre,contenido_posible,alergenos,precio_clp,valor_minimo_clp,cantidad_inicial,
                    fecha_local,inicio_at,fin_at,cierre_at,limite_retiro_at,declaracion_version,declaracion_aceptada_at)
                SELECT comercio_id,id,categoria_id,%s,nombre,contenido_posible,alergenos,2990,9500,3,
                    %s,%s,%s,%s,%s,'prueba',%s FROM salvabolsa.plantillas_bolsa WHERE id=%s RETURNING id
            """, (politica, AHORA.date(), AHORA + timedelta(hours=1), AHORA + timedelta(hours=2),
                  AHORA + timedelta(hours=3), AHORA + timedelta(hours=2, minutes=15), AHORA, plantilla)).fetchone()['id']
            publicaciones.append(publicacion)
        for publicacion, estados in zip(publicaciones, [
            ['DISPONIBLE', 'DISPONIBLE', 'RESERVADA'], ['RESERVADA'], [], ['DISPONIBLE'],
        ]):
            for estado in estados:
                conn.execute('INSERT INTO salvabolsa.bolsas(publicacion_id,estado) VALUES (%s,%s)', (publicacion, estado))
        monkeypatch.setattr(psycopg, 'connect', lambda **kwargs: nullcontext(conn))
        monkeypatch.setattr(reloj, 'ahora', lambda conn: AHORA)
        cliente = TestClient(app)

        def buscar(**params):
            res = cliente.get(BASE, params={'comuna': 'TEMUCO', 'q': nombre} | params)
            assert res.status_code == 200, res.text
            return res.json()

        datos = buscar()
        assert {i['publicacionId']: i['bolsasDisponibles'] for i in datos['items']} == {
            str(publicaciones[0]): 2, str(publicaciones[3]): 1,
        }
        orden = sorted([str(publicaciones[0]), str(publicaciones[3])])
        assert [buscar(page=p, size=1)['items'][0]['publicacionId'] for p in range(2)] == orden
        assert buscar(page=2, size=1)['items'] == []
        for estado, cantidad in [('BLOQUEADA', 2), ('PENDIENTE', 0), ('ELIMINADA', 0), ('ACTIVA', 2)]:
            conn.execute('UPDATE salvabolsa.usuarios SET estado=%s WHERE id=%s', (estado, usuario))
            assert len(buscar()['items']) == cantidad
        fin = AHORA + timedelta(hours=2)
        monkeypatch.setattr(reloj, 'ahora', lambda conn: fin - timedelta(seconds=1))
        assert len(buscar()['items']) == 2
        monkeypatch.setattr(reloj, 'ahora', lambda conn: fin)
        assert buscar()['items'] == []
