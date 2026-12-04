from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from app.servicios.geo import COMUNAS, comuna_api, comuna_bd, distancia_metros, en_zona, origen_busqueda
from app.nucleo.errores import ErrorAPI


def test_distancias():
    assert distancia_metros(Decimal('-38.7359'), Decimal('-72.5904'), -38.7359, -72.5904) == 0
    assert distancia_metros(0, 0, 0, 1) == 111195
    assert distancia_metros(-38, -72, -39, -73) == distancia_metros(-39, -73, -38, -72)


@pytest.mark.parametrize('comuna', COMUNAS)
def test_comunas_y_bordes(comuna):
    datos = COMUNAS[comuna]
    assert comuna_api(comuna_bd(comuna)) == comuna
    assert en_zona(*datos['centro'])
    for lat in datos['lat']:
        for lng in datos['lng']:
            assert en_zona(Decimal(str(lat)), Decimal(str(lng)))


@pytest.mark.parametrize('punto', [(-33.4489, -70.6693), (-38.950001, -72.6), (-38.5, -72.6),
                                    (-38.9, -72.650001), (-38.8, -72.249999)])
def test_fuera(punto):
    assert not en_zona(*punto)


def test_prioridad_y_origenes():
    conn = MagicMock()
    claims = {'rol': 'VECINO', 'sub': 'vecino'}
    conn.execute.return_value.fetchone.return_value = {'comuna': 'Padre Las Casas'}
    assert origen_busqueda(conn, claims, -38.7, -72.6, 'TEMUCO') == (-38.7, -72.6, 'GPS_DISPOSITIVO')
    conn.execute.assert_not_called()
    assert origen_busqueda(conn, claims, None, None, 'TEMUCO') == (*COMUNAS['PADRE_LAS_CASAS']['centro'], 'COMUNA_PERFIL')
    conn.execute.assert_called_once_with('SELECT comuna FROM salvabolsa.vecinos WHERE id=%s', ('vecino',))
    for sesion in [None, {'rol': 'COMERCIANTE'}]:
        assert origen_busqueda(conn, sesion, None, None, 'TEMUCO') == (*COMUNAS['TEMUCO']['centro'], 'COMUNA_PARAMETRO')
    conn.execute.return_value.fetchone.return_value = None
    assert origen_busqueda(conn, claims, None, None, 'TEMUCO')[2] == 'COMUNA_PARAMETRO'
    assert origen_busqueda(conn, None, None, None, None, exigir=False) is None
    assert origen_busqueda(conn, None, -33, -70, None, validar_zona=False) == (-33, -70, 'GPS_DISPOSITIVO')


@pytest.mark.parametrize('lat,lng,campo', [(None, -72, 'lat'), (-38, None, 'lng'), (91, 0, 'lat'), (0, 181, 'lng')])
def test_ejes_invalidos(lat, lng, campo):
    with pytest.raises(ErrorAPI) as error:
        origen_busqueda(None, None, lat, lng, None, exigir=False, validar_zona=False)
    assert (error.value.estado, error.value.codigo) == (400, 'VALIDACION_ESQUEMA')
    assert error.value.detalles[0]['campo'] == campo


@pytest.mark.parametrize('claims', [None, {'rol': 'COMERCIANTE'}])
def test_sin_ubicacion(claims):
    with pytest.raises(ErrorAPI) as error:
        origen_busqueda(None, claims, None, None, None)
    assert (error.value.estado, error.value.codigo) == (422, 'UBICACION_REQUERIDA')
    assert error.value.detalles == [{'campo': 'comuna', 'motivo': 'Sin coordenadas ni comuna de perfil', 'valor': ''}]


def test_gps_fuera_de_zona():
    with pytest.raises(ErrorAPI) as error:
        origen_busqueda(None, None, -33, -70, 'TEMUCO')
    assert (error.value.estado, error.value.codigo) == (422, 'FUERA_DE_ZONA_PILOTO')
