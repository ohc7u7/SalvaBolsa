from datetime import datetime
from uuid import uuid4

import pytest

from app.servicios.bolsas_catalogo import SANTIAGO, preparar_borrador


@pytest.mark.parametrize("hora, vigente", [(11, True), (13, False), (14, False)])
def test_copiar_horario_local_en_otra_estacion(hora, vigente):
    origen = dict(plantilla_id=uuid4(), cantidad_inicial=4, precio_clp=2990, valor_minimo_clp=9500,
                  inicio_at=datetime(2026, 7, 1, 12, tzinfo=SANTIAGO),
                  fin_at=datetime(2026, 7, 1, 13, tzinfo=SANTIAGO))
    ahora = datetime(2026, 12, 2, hora, tzinfo=SANTIAGO)
    copia = preparar_borrador(uuid4(), origen, ahora)
    assert copia.borrador.ventanaInicio == ahora.replace(hour=12)
    assert copia.borrador.ventanaFin == ahora.replace(hour=13)
    assert copia.horarioValido is vigente
    assert bool(copia.advertencias) == (not vigente)
