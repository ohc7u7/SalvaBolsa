from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError


_hasher = PasswordHasher()
HASH_FICTICIO = "$argon2id$v=19$m=65536,t=3,p=4$Mz2W2dZBE7yUfJP987TDTg$cYJs56ruPc31cxR7r8eFpluvtC6DCzdf0ySY6H9d0K0"


def hash_clave(clave: str) -> str:
    return _hasher.hash(clave)


def verificar_clave(clave: str, hash_guardado: str) -> bool:
    try:
        return _hasher.verify(hash_guardado, clave)
    except (InvalidHashError, VerificationError, TypeError, ValueError, AttributeError):
        return False
