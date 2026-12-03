import time

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


@pytest.fixture
def firmar(monkeypatch):
    clave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    publica = clave.public_key().public_bytes(serialization.Encoding.PEM,
                                              serialization.PublicFormat.SubjectPublicKeyInfo)
    monkeypatch.setenv("SALVABOLSA_JWT_PUBLIC_KEY", publica.decode())

    def cabecera(sub, cid=None, rol="COMERCIANTE", segundos=120):
        claims = {"sub": str(sub), "rol": rol, "exp": int(time.time()) + segundos}
        if cid is not None:
            claims["cid"] = str(cid)
        return {"Authorization": "Bearer " + jwt.encode(claims, clave, algorithm="RS256")}

    return cabecera
