"""Generar claves de desarrollo fuera del repositorio, sin sobrescribir."""
import argparse
import base64
import os
import secrets
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa


REPOSITORIO = Path(__file__).resolve().parents[1]


def completar_par(privada, publica, generar):
    if privada.exists():
        if publica.exists():
            return
        clave = serialization.load_pem_private_key(privada.read_bytes(), password=None)
    else:
        if publica.exists():
            raise ValueError('No se puede recuperar una clave privada desde la pública; usa otro directorio.')
        clave = generar()
        with privada.open('xb') as archivo:
            archivo.write(clave.private_bytes(serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    with publica.open('xb') as archivo:
        archivo.write(clave.public_key().public_bytes(serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo))


def crear_claves(directorio):
    destino = Path(directorio).expanduser().resolve()
    if destino == REPOSITORIO or REPOSITORIO in destino.parents:
        raise ValueError("El directorio de claves debe estar fuera del repositorio.")
    privada = destino / "privada.pem"
    publica = destino / "publica.pem"
    qr_privada, qr_publica = destino / 'qr_privada.pem', destino / 'qr_publica.pem'
    codigo = destino / 'codigo.key'
    for priv, pub in ((privada, publica), (qr_privada, qr_publica)):
        if pub.exists() and not priv.exists():
            raise ValueError('No se puede recuperar una clave privada desde la pública; usa otro directorio.')
    destino.mkdir(parents=True, exist_ok=True)
    completar_par(privada, publica, lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048))
    completar_par(qr_privada, qr_publica, lambda: ec.generate_private_key(ec.SECP256R1()))
    if not codigo.exists():
        with codigo.open('xb') as archivo:
            archivo.write(base64.urlsafe_b64encode(secrets.token_bytes(32)))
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
    for variable, ruta in (("JWT_PRIVATE_KEY", privada), ("JWT_PUBLIC_KEY", publica),
                          ("QR_PRIVATE_KEY", privada.parent / 'qr_privada.pem'),
                          ("QR_PUBLIC_KEY", privada.parent / 'qr_publica.pem'),
                          ("CODIGO_KEY", privada.parent / 'codigo.key')):
        literal = str(ruta).replace("'", "''")
        print(f"$env:SALVABOLSA_{variable} = Get-Content -LiteralPath '{literal}' -Raw")
    print("$env:SALVABOLSA_QR_KID = 'sb-qr-1'")


if __name__ == "__main__":
    main()
