from dataclasses import dataclass
from hashlib import sha256
import json
from typing import Annotated
from uuid import UUID, NAMESPACE_URL, uuid5

from fastapi import Header
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.nucleo.errores import ErrorAPI
from .reloj import ahora


# La dependencia conserva el 400 propio por ausencia; OpenAPI documenta el requisito.
OPENAPI_CLAVE_OBLIGATORIA = {"parameters": [{
    "name": "X-Idempotency-Key", "in": "header", "required": True,
    "schema": {"type": "string", "format": "uuid"},
}]}


def clave_por_hecho(hecho):
    """Identidad estable para operaciones y movimientos de un mismo hecho."""
    return uuid5(NAMESPACE_URL, f'salvabolsa:{hecho}')


def clave_opcional(clave: Annotated[str | None, Header(alias="X-Idempotency-Key", json_schema_extra={"format": "uuid"})] = None):
    if clave is None:
        return None
    try:
        valor = UUID(clave)
        if valor.version == 4:
            return valor
    except (ValueError, TypeError, AttributeError):
        pass
    raise ErrorAPI(400, "VALIDACION_ESQUEMA", "X-Idempotency-Key debe ser un UUID v4.")


def clave_obligatoria(clave: Annotated[str | None, Header(alias="X-Idempotency-Key", include_in_schema=False)] = None):
    if clave is None:
        raise ErrorAPI(400, "VALIDACION_ESQUEMA", "Falta X-Idempotency-Key.")
    return clave_opcional(clave)


@dataclass(frozen=True)
class Respuesta:
    estado: int
    cuerpo: dict
    repetida: bool


def _hash_cuerpo(cuerpo):
    return sha256(json.dumps(cuerpo, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")).digest()


def ejecutar(conn, *, usuario_id, operacion, clave, cuerpo, accion):
    """Ejecutar dentro de la transacción abierta por quien llama."""
    cuerpo_hash = _hash_cuerpo(cuerpo)
    identidad = (usuario_id, operacion, clave)
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute("""
            INSERT INTO salvabolsa.idempotencia (usuario_id, operacion, clave, cuerpo_hash)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT DO NOTHING RETURNING clave
        """, (*identidad, cuerpo_hash))
        if cursor.fetchone() is None:
            cursor.execute("""
                SELECT cuerpo_hash, estado_http, respuesta, expira_at
                FROM salvabolsa.idempotencia
                WHERE usuario_id=%s AND operacion=%s AND clave=%s FOR UPDATE
            """, identidad)
            fila = cursor.fetchone()
            instante = ahora(conn)
            if fila["expira_at"] > instante:
                if fila["cuerpo_hash"] != cuerpo_hash:
                    raise ErrorAPI(409, "IDEMPOTENCY_KEY_REUTILIZADA",
                                   "La clave ya fue utilizada con otro cuerpo.")
                return Respuesta(fila["estado_http"], fila["respuesta"], True)
            cursor.execute("""
                UPDATE salvabolsa.idempotencia
                SET cuerpo_hash=%s, estado_http=NULL, respuesta=NULL,
                    creada_at=%s, expira_at=%s + interval '24 hours'
                WHERE usuario_id=%s AND operacion=%s AND clave=%s
            """, (cuerpo_hash, instante, instante, *identidad))
        estado, resultado = accion()
        cursor.execute("""
            UPDATE salvabolsa.idempotencia SET estado_http=%s, respuesta=%s
            WHERE usuario_id=%s AND operacion=%s AND clave=%s
        """, (estado, Jsonb(resultado), *identidad))
        return Respuesta(estado, resultado, False)


def a_json(respuesta):
    return JSONResponse(status_code=respuesta.estado, content=respuesta.cuerpo,
                        headers={"X-Idempotency-Replayed": "true"} if respuesta.repetida else None)
