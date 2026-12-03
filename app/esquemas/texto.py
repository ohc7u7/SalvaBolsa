def sin_caracter_nulo(valor):
    if isinstance(valor, str) and "\x00" in valor:
        raise ValueError("El texto contiene un carácter nulo.")
    return valor
