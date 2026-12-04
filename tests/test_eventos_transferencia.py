import json
from uuid import uuid4

import pytest

from app.nucleo.errores import ErrorAPI
from app.servicios import eventos_transferencia

EVENTO = dict(eventId='evt_01', tipo='TRANSFERENCIA_COMPLETADA', ocurridoEn='2026-10-09T21:12:30-03:00',
              transferenciaId='tr_9a8b', referencia=str(uuid4()), monto=5433, moneda='CLP')


def cuerpo(**cambios):
    return json.dumps(EVENTO | cambios).encode()


def test_lee_evento_valido():
    datos = eventos_transferencia.leer(cuerpo(motivoFallo='CUENTA_DESTINO_INVALIDA', otro='se ignora'))
    assert (datos.tipo, str(datos.referencia), datos.monto) == ('TRANSFERENCIA_COMPLETADA', EVENTO['referencia'], 5433)
    assert datos.motivoFallo == 'CUENTA_DESTINO_INVALIDA'


@pytest.mark.parametrize('contenido', [
    b'{', b'[]', cuerpo(tipo='PAGO_APROBADO'), cuerpo(referencia='no-uuid'), cuerpo(moneda='USD'),
    cuerpo(monto=0), cuerpo(monto='5433'), cuerpo(ocurridoEn='2026-10-09T21:12:30'),
    cuerpo(eventId='a\x00b'), cuerpo(transferenciaId='x' * 151), cuerpo(motivoFallo='\x00'),
    json.dumps({k: v for k, v in EVENTO.items() if k != 'eventId'}).encode(),
])
def test_forma_invalida(contenido):
    with pytest.raises(ErrorAPI) as exc:
        eventos_transferencia.leer(contenido)
    assert (exc.value.estado, exc.value.codigo) == (400, 'VALIDACION_ESQUEMA')
