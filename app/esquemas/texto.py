def sin_caracter_nulo(valor):
    if isinstance(valor, str) and "\x00" in valor:
        raise ValueError("El texto contiene un carácter nulo.")
    return valor


def nombre_con_contenido(nombre):
    if nombre is not None and not nombre.strip():
        raise ValueError("Escribe un nombre.")
    return nombre
