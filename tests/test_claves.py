import subprocess
import sys
import base64

import jwt
import pytest
from argon2 import extract_parameters, Type

from app.servicios.claves import HASH_FICTICIO, hash_clave, verificar_clave
from scripts.claves_dev import REPOSITORIO, crear_claves


def test_hash_argon2id_y_verificacion():
    clave = "Una contraseña de prueba"
    primero, segundo = hash_clave(clave), hash_clave(clave)
    assert primero != segundo
    assert extract_parameters(primero).type == Type.ID
    assert verificar_clave(clave, primero)
    assert not verificar_clave("incorrecta", primero)
    assert not verificar_clave("incorrecta", HASH_FICTICIO)


@pytest.mark.parametrize("hash_guardado", ["", "invalido", "$argon2id$v=19$incorrecto", None, 123])
def test_hash_invalido_no_lanza(hash_guardado):
    assert verificar_clave("clave", hash_guardado) is False


def test_claves_desarrollo_utilizables_y_sin_sobrescritura(tmp_path):
    privada, publica = crear_claves(tmp_path / "claves")
    original = privada.read_bytes()
    token = jwt.encode({"sub": "prueba"}, original, algorithm="RS256")
    assert jwt.decode(token, publica.read_bytes(), algorithms=["RS256"])["sub"] == "prueba"
    crear_claves(privada.parent)
    assert privada.read_bytes() == original


@pytest.mark.parametrize("destino", [REPOSITORIO, REPOSITORIO / "claves", REPOSITORIO / "app" / ".." / "claves"])
def test_rechaza_claves_dentro_del_repositorio(destino):
    with pytest.raises(ValueError, match="fuera del repositorio"):
        crear_claves(destino)


def test_script_imprime_comandos_sin_material_privado(tmp_path):
    resultado = subprocess.run([sys.executable, "scripts/claves_dev.py", "--dir", str(tmp_path / "cli")],
                               capture_output=True, text=True, check=True)
    assert "SALVABOLSA_JWT_PRIVATE_KEY = Get-Content -LiteralPath" in resultado.stdout
    assert "SALVABOLSA_JWT_PUBLIC_KEY = Get-Content -LiteralPath" in resultado.stdout
    assert resultado.stdout.count("-Raw") == 5
    assert 'SALVABOLSA_QR_PRIVATE_KEY' in resultado.stdout
    assert 'SALVABOLSA_QR_PUBLIC_KEY' in resultado.stdout
    assert 'SALVABOLSA_CODIGO_KEY' in resultado.stdout
    assert "SALVABOLSA_QR_KID = 'sb-qr-1'" in resultado.stdout
    assert "BEGIN" not in resultado.stdout


def test_claves_retiro_y_completar_faltantes(tmp_path):
    destino = tmp_path / 'claves'
    crear_claves(destino)
    originales = {p.name: p.read_bytes() for p in destino.iterdir()}
    assert len(base64.urlsafe_b64decode(originales['codigo.key'])) == 32
    token = jwt.encode({'pid': 'prueba'}, originales['qr_privada.pem'], algorithm='ES256')
    assert jwt.decode(token, originales['qr_publica.pem'], algorithms=['ES256'])['pid'] == 'prueba'
    for nombre in ('publica.pem', 'qr_publica.pem'):
        (destino / nombre).unlink()
    crear_claves(destino)
    assert {p.name: p.read_bytes() for p in destino.iterdir()} == originales
    for nombre in ('qr_privada.pem', 'qr_publica.pem', 'codigo.key'):
        (destino / nombre).unlink()
    crear_claves(destino)
    assert (destino / 'privada.pem').read_bytes() == originales['privada.pem']
    assert (destino / 'publica.pem').read_bytes() == originales['publica.pem']
    completos = {p.name: p.read_bytes() for p in destino.iterdir()}
    crear_claves(destino)
    assert {p.name: p.read_bytes() for p in destino.iterdir()} == completos


@pytest.mark.parametrize('nombre', ['privada.pem', 'qr_privada.pem'])
def test_publica_huerfana_no_se_sobrescribe(tmp_path, nombre):
    crear_claves(tmp_path)
    (tmp_path / nombre).unlink()
    originales = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    with pytest.raises(ValueError, match='privada'):
        crear_claves(tmp_path)
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == originales
