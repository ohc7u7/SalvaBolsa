import os


def origenes_web():
    origenes = os.getenv("SALVABOLSA_WEB_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
    return [origen.strip() for origen in origenes.split(",") if origen.strip()]
