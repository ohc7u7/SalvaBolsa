"""Generar claves de desarrollo fuera del repositorio, sin sobrescribir."""
import argparse
import os
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


REPOSITORIO = Path(__file__).resolve().parents[1]


def crear_claves(directorio):
    destino = Path(directorio).expanduser().resolve()
    if destino == REPOSITORIO or REPOSITORIO in destino.parents:
        raise ValueError("El directorio de claves debe estar fuera del repositorio.")
    privada = destino / "privada.pem"
    publica = destino / "publica.pem"
    if privada.exists() or publica.exists():
        raise FileExistsError("Ya existen claves en el directorio; no se sobrescriben.")
    destino.mkdir(parents=True, exist_ok=True)
    clave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with privada.open("xb") as archivo:
        archivo.write(clave.private_bytes(serialization.Encoding.PEM,
                                          serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
    with publica.open("xb") as archivo:
        archivo.write(clave.public_key().public_bytes(serialization.Encoding.PEM,
                                                      serialization.PublicFormat.SubjectPublicKeyInfo))
    return privada, publica


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path)
    args = parser.parse_args()
    destino = args.dir
    if destino is None:
        local = os.getenv("LOCALAPPDATA")
        if not local:
            parser.error("Define LOCALAPPDATA o proporciona --dir.")
        destino = Path(local) / "SalvaBolsa" / "claves"
    try:
        privada, publica = crear_claves(destino)
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")
    for variable, ruta in (("PRIVATE", privada), ("PUBLIC", publica)):
        literal = str(ruta).replace("'", "''")
        print(f"$env:SALVABOLSA_JWT_{variable}_KEY = Get-Content -LiteralPath '{literal}' -Raw")


if __name__ == "__main__":
    main()
