import time
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


@pytest.fixture
def firmar_sesion_real(monkeypatch):
    clave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    publica = clave.public_key().public_bytes(serialization.Encoding.PEM,
                                              serialization.PublicFormat.SubjectPublicKeyInfo)
    monkeypatch.setenv("SALVABOLSA_JWT_PUBLIC_KEY", publica.decode())
    monkeypatch.setenv("SALVABOLSA_JWT_PRIVATE_KEY", clave.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()).decode())

    def cabecera(sub, cid=None, rol="COMERCIANTE", segundos=120):
        claims = {"sub": str(sub), "rol": rol, "sid": str(uuid4()),
                  "exp": int(time.time()) + segundos}
        if cid is not None:
            claims["cid"] = str(cid)
        return {"Authorization": "Bearer " + jwt.encode(claims, clave, algorithm="RS256")}

    return cabecera


@pytest.fixture
def firmar(monkeypatch, firmar_sesion_real):
    from app.servicios import sesiones

    identidades = {}

    def tocar(sid, sub):
        return identidades[(sid, sub)]

    monkeypatch.setattr(sesiones, "tocar_sesion", tocar)

    def cabecera(sub, cid=None, rol="COMERCIANTE", segundos=120):
        from uuid import UUID

        encabezado = firmar_sesion_real(sub, cid, rol, segundos)
        claims = jwt.decode(encabezado["Authorization"].split()[1], options={"verify_signature": False})
        identidades[(UUID(claims["sid"]), UUID(str(sub)))] = {
            "rol": rol, "cid": (UUID(str(cid)) if rol == "COMERCIANTE" else str(cid))
            if cid is not None else None}
        return encabezado

    return cabecera
