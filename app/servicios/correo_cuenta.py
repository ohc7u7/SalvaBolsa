from dataclasses import dataclass, field
from hashlib import sha256
from os import getenv
import secrets
from urllib.parse import urlencode

from app.integraciones import correo
from . import reloj


@dataclass(frozen=True)
class EnvioPendiente:
    destinatario: str = field(repr=False)
    proposito: str
    token: str = field(repr=False)

    def enviar(self):
        ruta = "/restablecer-password" if self.proposito == "RESTABLECER_PASSWORD" else "/verificar-correo"
        enlace = getenv("SALVABOLSA_WEB_URL", "http://localhost:5173").rstrip("/") + ruta
        enlace += "?" + urlencode({"token": self.token})
        correo.enviar(self.destinatario, "Confirma tu solicitud en Salva Bolsa",
                      "Abre este enlace para confirmar tu solicitud:\n" + enlace)


def emitir_token(conn, usuario_id, proposito, vigencia, email_destino=None):
    prefijo = {"VERIFICAR_EMAIL": "vrf_", "CAMBIAR_EMAIL": "vrf_",
               "RESTABLECER_PASSWORD": "rst_"}[proposito]
    usuario = conn.execute("SELECT email FROM salvabolsa.usuarios WHERE id=%s FOR UPDATE",
                           (usuario_id,)).fetchone()
    instante = reloj.ahora(conn)
    token = prefijo + secrets.token_urlsafe(32)
    conn.execute("""UPDATE salvabolsa.tokens_cuenta SET consumido_at=%s
        WHERE usuario_id=%s AND proposito=%s AND consumido_at IS NULL""",
                 (instante, usuario_id, proposito))
    conn.execute("""INSERT INTO salvabolsa.tokens_cuenta
        (usuario_id, proposito, token_hash, email_destino, creado_at, expira_at)
        VALUES (%s,%s,%s,%s,%s,%s)""",
                 (usuario_id, proposito, sha256(token.encode("utf-8")).digest(),
                  email_destino, instante, instante + vigencia))
    return EnvioPendiente(email_destino or usuario["email"], proposito, token)
