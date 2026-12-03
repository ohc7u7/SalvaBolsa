import subprocess
import sys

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
    with pytest.raises(FileExistsError):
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
    assert resultado.stdout.count("-Raw") == 2
    assert "BEGIN" not in resultado.stdout
