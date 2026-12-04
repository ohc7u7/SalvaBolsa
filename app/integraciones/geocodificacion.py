from dataclasses import dataclass
from hashlib import sha256
from os import getenv
import re

from app.servicios.geo import COMUNAS


@dataclass(frozen=True)
class Resultado:
    lat: float
    lng: float
    comuna: str


class ErrorGeocodificacion(Exception):
    pass


def buscar(direccion: str, comuna: str) -> Resultado | None:
    if getenv("SALVABOLSA_GEOCODIFICACION") != "simulador":
        raise ErrorGeocodificacion("Geocodificación no disponible")
    texto = direccion.casefold()
    if "inexistente" in texto:
        return None
    centros = {codigo: (datos["nombre"], datos["centro"]) for codigo, datos in COMUNAS.items()}
    centros["LAUTARO"] = ("Lautaro", (-38.53, -72.435))
    elegida = comuna
    for codigo, (nombre, _) in centros.items():
        if re.search(r"\b" + re.escape(nombre.casefold()) + r"\b", texto):
            elegida = codigo
            break
    if elegida not in centros:
        raise ErrorGeocodificacion("Comuna no disponible")
    nombre, (lat, lng) = centros[elegida]
    huella = sha256((comuna + "\0" + texto).encode()).digest()
    # Hasta 0,002 grados por eje: menos de 300 m en la zona piloto.
    lat += (int.from_bytes(huella[:2], "big") / 65535 - 0.5) * 0.004
    lng += (int.from_bytes(huella[2:4], "big") / 65535 - 0.5) * 0.004
    return Resultado(round(lat, 6), round(lng, 6), nombre)
