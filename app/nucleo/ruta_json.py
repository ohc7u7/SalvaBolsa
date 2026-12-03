from fastapi import Request
from fastapi.routing import APIRoute

from .errores import ErrorAPI


class RutaJSON(APIRoute):
    def get_route_handler(self):
        atender = super().get_route_handler()
        if self.body_field is None:
            return atender

        async def atender_json(request: Request):
            try:
                (await request.body()).decode("utf-8")
            except UnicodeDecodeError:
                raise ErrorAPI(400, "VALIDACION_ESQUEMA", "Revisa el cuerpo enviado.",
                               [{"campo": "body", "motivo": "El cuerpo debe estar codificado en UTF-8."}]) from None
            return await atender(request)

        return atender_json
