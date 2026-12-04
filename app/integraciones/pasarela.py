"""Simulador sin comunicaciones de red ni almacenamiento de datos de retorno."""
from dataclasses import dataclass
from hashlib import sha256
from os import getenv
from urllib.parse import quote

PROVEEDOR = 'SIMULADOR'


class ErrorPasarela(Exception):
    pass


@dataclass(frozen=True)
class SesionExterna:
    sesion_id: str
    url: str


def url_sesion(sesion_id):
    base = getenv('SALVABOLSA_PASARELA_URL', 'https://certificacion.pasarela.example/checkout')
    return base.rstrip('/') + '/' + quote(sesion_id, safe='')


def crear_sesion(*, pago_id, idempotencia, numero_pedido, monto, vence_at, url_retorno):
    if getenv('SALVABOLSA_PASARELA') != 'simulador':
        raise ErrorPasarela('Pasarela no disponible.')
    sesion_id = 'ps_' + sha256(str(idempotencia).encode('ascii')).hexdigest()
    return SesionExterna(sesion_id, url_sesion(sesion_id))


def reembolsar(*, pago_id, idempotencia, monto):
    if getenv('SALVABOLSA_PASARELA') != 'simulador':
        raise ErrorPasarela('Pasarela no disponible.')
    return 'rf_' + sha256(str(idempotencia).encode('ascii')).hexdigest()


def transferir(*, transferencia_id, idempotencia, monto, cuenta):
    if getenv('SALVABOLSA_PASARELA') != 'simulador':
        raise ErrorPasarela('Pasarela no disponible.')
    return 'tr_' + sha256(str(idempotencia).encode('ascii')).hexdigest()
