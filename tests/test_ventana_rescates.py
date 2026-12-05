from datetime import datetime, timedelta

import pytest

from test_carrito import AHORA, agregar, pg


@pytest.mark.parametrize("caso,segunda_inicio,fin_esperado,cantidad", [
    ("cruce", 30, 60, 2),
    ("sin_cruce", 65, 75, 2),
    ("tocan", 60, 75, 2),
    ("quitados", 65, 75, 0),
    ("liberada", 65, 60, 1),
    ("todas_liberadas", 65, 75, 0),
])
def test_ventana_y_bolsas_del_pedido(pg, firmar, caso, segunda_inicio, fin_esperado, cantidad):
    def hora(minutos):
        return AHORA + timedelta(minutes=minutos)

    primera = pg["publicar"](cantidad=1, inicio=hora(0), fin=hora(60), limite=hora(75))
    segunda = pg["publicar"](cantidad=1, inicio=hora(segunda_inicio), fin=hora(120), limite=hora(135))
    assert agregar(pg, primera).status_code == 201
    carrito = agregar(pg, segunda)
    assert carrito.status_code == 201
    pedido = carrito.json()["pedidos"][0]["pedidoId"]
    with pg["conectar"]() as conn:
        conn.execute("UPDATE salvabolsa.pedidos SET estado='CONFIRMADO' WHERE id=%s", (pedido,))
        conn.execute("""
            UPDATE salvabolsa.reservas r SET estado='ADJUDICADA'
            FROM salvabolsa.detalles_pedido d WHERE d.id=r.detalle_id AND d.pedido_id=%s
        """, (pedido,))
        if caso == "quitados":
            conn.execute("UPDATE salvabolsa.detalles_pedido SET quitado_at=now() WHERE pedido_id=%s", (pedido,))
        if caso in {"liberada", "todas_liberadas"}:
            conn.execute("""
                UPDATE salvabolsa.reservas r SET estado='LIBERADA', cerrada_at=now()
                FROM salvabolsa.detalles_pedido d
                WHERE d.id=r.detalle_id AND d.pedido_id=%s AND (d.publicacion_id=%s OR %s)
            """, (pedido, segunda, caso == "todas_liberadas"))

    url = "/api/v1/vecinos/me/pedidos"
    cliente = pg["cliente"]
    lista = cliente.get(url, headers=pg["headers"])
    detalle = cliente.get(f"{url}/{pedido}", headers=pg["headers"])
    assert lista.status_code == detalle.status_code == 200
    compra = detalle.json()
    assert lista.json()["items"] == [compra]
    assert compra["estado"] == "CONFIRMADA" and compra["reembolsos"] == []
    assert len(compra["items"]) == cantidad
    if caso == "liberada":
        assert compra["items"][0]["publicacionId"] == str(primera)
    ventana = compra["ventana"]
    assert datetime.fromisoformat(ventana["inicio"]) == hora(0 if caso == "liberada" else segunda_inicio)
    assert datetime.fromisoformat(ventana["fin"]) == hora(fin_esperado)
    assert datetime.fromisoformat(ventana["limiteRetiro"]) == hora(75)
    otro = firmar(pg["nuevo_vecino"](), rol="VECINO")
    assert cliente.get(url, headers=otro).json()["meta"]["totalItems"] == 0
    assert cliente.get(f"{url}/{pedido}", headers=otro).status_code == 403
