from email.message import EmailMessage
from os import getenv
import smtplib
import ssl


def enviar(destinatario, asunto, texto):
    host = getenv("SALVABOLSA_SMTP_HOST")
    if not host:
        if getenv("SALVABOLSA_CORREO_CONSOLA") == "1":
            print(f"Para: {destinatario}\nAsunto: {asunto}\n\n{texto}")
            return
        raise RuntimeError("El envío de correo no está configurado.")
    mensaje = EmailMessage()
    mensaje["From"] = getenv("SALVABOLSA_SMTP_FROM") or getenv("SALVABOLSA_SMTP_USER")
    mensaje["To"] = destinatario
    mensaje["Subject"] = asunto
    mensaje.set_content(texto)
    with smtplib.SMTP(host, int(getenv("SALVABOLSA_SMTP_PORT", "587")), timeout=10) as smtp:
        if getenv("SALVABOLSA_SMTP_TLS") != "0":
            smtp.starttls(context=ssl.create_default_context())
        usuario = getenv("SALVABOLSA_SMTP_USER")
        if usuario:
            smtp.login(usuario, getenv("SALVABOLSA_SMTP_PASSWORD", ""))
        smtp.send_message(mensaje)
