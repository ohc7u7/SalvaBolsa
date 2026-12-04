import re


def normalizar(valor: str) -> str:
    """Valida módulo 11 y devuelve el RUT canónico, sin puntos ni ceros sobrantes."""
    if not re.fullmatch(r"[0-9]{7,8}-[0-9kK]", valor):
        raise ValueError("Formato de RUT inválido")
    numero, digito = valor.upper().split("-")
    suma = sum(int(cifra) * (2 + i % 6) for i, cifra in enumerate(reversed(numero)))
    resto = 11 - suma % 11
    esperado = "0" if resto == 11 else "K" if resto == 10 else str(resto)
    if digito != esperado:
        raise ValueError("Dígito verificador inválido")
    return f"{int(numero)}-{digito}"
