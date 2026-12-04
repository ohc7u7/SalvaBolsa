from math import asin, cos, radians, sin, sqrt

from app.nucleo.errores import ErrorAPI


# Valores provisionales; el equipo debe confirmarlos
COMUNAS = {
    "TEMUCO": {"nombre": "Temuco", "centro": (-38.7359, -72.5904),
               "lat": (-38.85, -38.55), "lng": (-72.85, -72.45)},
    "PADRE_LAS_CASAS": {"nombre": "Padre Las Casas", "centro": (-38.7667, -72.6000),
                        "lat": (-38.95, -38.70), "lng": (-72.65, -72.25)},
}


def comuna_bd(comuna):
    return COMUNAS[comuna]["nombre"]


def comuna_api(comuna):
    return next(codigo for codigo, datos in COMUNAS.items() if datos["nombre"] == comuna)


def en_zona(lat, lng):
    lat, lng = float(lat), float(lng)
    return any(datos["lat"][0] <= lat <= datos["lat"][1]
               and datos["lng"][0] <= lng <= datos["lng"][1] for datos in COMUNAS.values())


def distancia_metros(lat1, lng1, lat2, lng2):
    lat1, lng1, lat2, lng2 = map(lambda x: radians(float(x)), (lat1, lng1, lat2, lng2))
    a = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lng2 - lng1) / 2) ** 2
    return round(2 * 6371000 * asin(sqrt(min(1, max(0, a)))))


def origen_busqueda(conn, claims, lat, lng, comuna, exigir=True, validar_zona=True):
    if (lat is None) != (lng is None):
        raise ErrorAPI(400, "VALIDACION_ESQUEMA", "Revisa los campos enviados.", [
            {"campo": "lat" if lat is None else "lng", "motivo": "Se requieren ambos ejes", "valor": ""},
        ])
    if lat is not None:
        for campo, valor, limite in (("lat", lat, 90), ("lng", lng, 180)):
            if not -limite <= valor <= limite:
                raise ErrorAPI(400, "VALIDACION_ESQUEMA", "Revisa los campos enviados.", [
                    {"campo": campo, "motivo": "Coordenada fuera de rango", "valor": str(valor)},
                ])
        if validar_zona and not en_zona(lat, lng):
            raise ErrorAPI(422, "FUERA_DE_ZONA_PILOTO",
                           "Salva Bolsa opera solo en Temuco y Padre Las Casas", [
                               {"campo": "lat,lng", "motivo": "Punto fuera de la zona piloto",
                                "valor": f"{lat},{lng}"},
                           ])
        return float(lat), float(lng), "GPS_DISPOSITIVO"
    if claims is not None and claims["rol"] == "VECINO":
        perfil = conn.execute("SELECT comuna FROM salvabolsa.vecinos WHERE id=%s",
                              (claims["sub"],)).fetchone()
        if perfil and perfil["comuna"]:
            return (*COMUNAS[comuna_api(perfil["comuna"])]["centro"], "COMUNA_PERFIL")
    if comuna is not None:
        return (*COMUNAS[comuna]["centro"], "COMUNA_PARAMETRO")
    if exigir:
        raise ErrorAPI(422, "UBICACION_REQUERIDA",
                       "Elige una comuna de la zona piloto para ver bolsas cercanas", [
                           {"campo": "comuna", "motivo": "Sin coordenadas ni comuna de perfil", "valor": ""},
                       ])
    return None
