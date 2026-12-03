import pytest
from pydantic import ValidationError

from app.esquemas.perfil import CambiosPerfil


@pytest.mark.parametrize("datos", [
    {}, {"nombre": None}, {"nombre": ""}, {"nombre": "   "}, {"nombre": "x" * 81}, {"barrio": "x" * 81},
    {"telefono": "123"}, {"email": "correo-invalido"}, {"usuarioId": "otro"},
    {"preferencias": {"anticipacionRecordatorioMin": -1, "canales": ["EMAIL"]}},
    {"preferencias": {"anticipacionRecordatorioMin": 30, "canales": ["EMAIL", "EMAIL"]}},
])
def test_rechaza_cambios_invalidos(datos):
    with pytest.raises(ValidationError):
        CambiosPerfil.model_validate(datos)


def test_admite_editar_solo_el_barrio():
    cambio = CambiosPerfil(barrio="Pueblo Nuevo")
    assert cambio.model_dump(exclude_unset=True) == {"barrio": "Pueblo Nuevo"}
