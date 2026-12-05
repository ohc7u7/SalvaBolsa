from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from app.main import app
from test_rescates import pedidos  # Reutiliza la fixture PostgreSQL con rollback y opt-in.


URL = "/api/v1/vecinos/me/pedidos"
ESTADOS = ["EN_CARRITO", "CONFIRMADO", "RETIRADO", "NO_RETIRADO", "CANCELADO_REEMBOLSO"]


@pytest.fixture
def lectura(monkeypatch):
    ahora = datetime(2026, 12, 4, 12, tzinfo=ZoneInfo("America/Santiago"))
    fila = dict(id=uuid4(), numero="PEDIDO-14", vecino_id=uuid4(), comercio_id=uuid4(),
                politica_id=uuid4(), estado="CONFIRMADO", total_clp=3000,
                creado_at=ahora, actualizado_at=ahora, vence_retencion_at=ahora,
                inicio_retiro_at=ahora, limite_retiro_at=ahora + timedelta(hours=2),
                cierre_at=ahora + timedelta(hours=3), direccion_retiro_snapshot="Centro",
                aceptacion_version="1", aceptacion_at=ahora, nombre_comercio="Panadería",
                comuna="Temuco", total=1)
    detalle = dict(id=uuid4(), pedido_id=fila["id"], publicacion_id=uuid4(),
                   precio_clp=3000, valor_minimo_clp=9500, agregado_at=ahora,
                   quitado_at=None, nombre="Pan", fin_at=ahora + timedelta(hours=1),
                   categoria="Abarrotes", bolsa_id=uuid4(), reserva_estado="ADJUDICADA",
                   vence_at=ahora)
    pago = dict(id=uuid4(), pedido_id=fila["id"], estado="APROBADO", aplicado=True,
                aprobado_at=ahora, sesion_externa_id="sesion-prueba",
                transaccion_externa_id="transaccion-prueba")
    reembolso = dict(id=uuid4(), pedido_id=fila["id"], motivo="PAGO_TARDIO",
                     monto_clp=3000, estado="CONFIRMADO", creado_at=ahora,
                     confirmado_at=ahora, intentos=1, reembolso_pct=30,
                     total_liquidado=3000, comercio_clp=2100, vecino_clp=900,
                     liquidado_en=ahora)
    datos = dict(fila=fila, detalles=[detalle], pagos=[pago], devoluciones=[],
                 reembolso=reembolso, consultas=[], conexiones=[])

    class Resultado:
        def __init__(self, filas):
            self.filas = filas

        def fetchone(self):
            return self.filas[0] if self.filas else None

        def fetchall(self):
            return self.filas

    class Conexion:
        def execute(self, sql, params):
            datos["consultas"].append((sql, params))
            if "WITH propios" in sql:
                return Resultado([datos["fila"]])
            if "WHERE p.id=%s" in sql:
                return Resultado([datos["fila"]] if params == (fila["id"],) else [])
            assert params == (fila["vecino_id"], [fila["id"]])
            if "JOIN salvabolsa.detalles_pedido" in sql:
                return Resultado(datos["detalles"])
            if "JOIN salvabolsa.reembolsos" in sql:
                return Resultado(datos["devoluciones"])
            assert "SELECT pg.*" in sql
            return Resultado(datos["pagos"])

    def conectar(**kwargs):
        datos["conexiones"].append(kwargs)
        return nullcontext(Conexion())

    monkeypatch.setattr(psycopg, "connect", conectar)
    return datos


def comparar(lectura, firmar):
    cliente = TestClient(app)
    headers = firmar(lectura["fila"]["vecino_id"], rol="VECINO")
    lista = cliente.get(URL, headers=headers)
    detalle = cliente.get(f'{URL}/{lectura["fila"]["id"]}', headers=headers)
    assert detalle.status_code == lista.status_code
    if lista.status_code == 200:
        assert detalle.json() == lista.json()["items"][0]
    else:
        assert detalle.json()["code"] == lista.json()["code"]
    return detalle


@pytest.mark.parametrize("estado", ESTADOS)
def test_detalle_igual_a_lista(lectura, firmar, estado):
    lectura["fila"]["estado"] = estado
    lectura["detalles"][0]["reserva_estado"] = {
        "EN_CARRITO": "RETENIDA", "RETIRADO": "RETIRADA", "NO_RETIRADO": "NO_RETIRADA",
    }.get(estado, "ADJUDICADA")
    if estado == "EN_CARRITO":
        lectura["pagos"] = []
    if estado in {"NO_RETIRADO", "CANCELADO_REEMBOLSO"}:
        lectura["devoluciones"] = [lectura["reembolso"]]
    if estado == "NO_RETIRADO":
        lectura["reembolso"].update(motivo="NO_RETIRO", monto_clp=900)
    respuesta = comparar(lectura, firmar)
    assert respuesta.status_code == 200, respuesta.text
    assert type(respuesta.json()["total"]) is int
    assert all(c["row_factory"] is dict_row
               and r"-c default_transaction_isolation=repeatable\ read" in c["options"]
               for c in lectura["conexiones"])


@pytest.mark.parametrize("caso,estado,codigo", [
    ("ajeno", 403, "RECURSO_AJENO"),
    ("inexistente", 404, "RECURSO_NO_ENCONTRADO"),
    ("id_malo", 400, "VALIDACION_ESQUEMA"),
    ("sin_sesion", 401, "NO_AUTENTICADO"),
    ("comercio", 403, "ROL_NO_PERMITIDO"),
])
def test_errores_sin_cargar_movimientos(lectura, firmar, caso, estado, codigo):
    vecino = uuid4() if caso == "ajeno" else lectura["fila"]["vecino_id"]
    headers = firmar(vecino, rol="VECINO")
    pedido_id = lectura["fila"]["id"]
    if caso == "inexistente":
        pedido_id = uuid4()
    elif caso == "id_malo":
        pedido_id = "no-es-uuid"
    elif caso == "sin_sesion":
        headers = {}
    elif caso == "comercio":
        headers = firmar(uuid4(), uuid4())
    respuesta = TestClient(app).get(f"{URL}/{pedido_id}", headers=headers)
    assert respuesta.status_code == estado
    assert respuesta.json()["code"] == codigo
    assert len(lectura["consultas"]) == (1 if caso in {"ajeno", "inexistente"} else 0)


@pytest.mark.parametrize("estado", ["ANULADO", "CANCELADO_REEMBOLSO"])
@pytest.mark.parametrize("segundos,esperado", [(-1, "DISPONIBLE"), (0, "EXPIRADA"), (1, "EXPIRADA")])
def test_reserva_vencida_en_lista_y_detalle(lectura, firmar, estado, segundos, esperado):
    lectura["fila"]["estado"] = estado
    detalle = lectura["detalles"][0]
    detalle.update(reserva_estado="VENCIDA", cerrada_at=detalle["fin_at"] + timedelta(seconds=segundos))
    if estado == "CANCELADO_REEMBOLSO":
        lectura["devoluciones"] = [lectura["reembolso"]]
    respuesta = comparar(lectura, firmar)
    assert respuesta.status_code == 200
    assert respuesta.json()["items"][0]["estadoBolsa"] == esperado


CASOS_PENDIENTES = ["sin_bolsas_activas", "reserva_liberada", "ventanas_distintas"]


def preparar_caso(lectura, caso):
    if caso == "sin_bolsas_activas":
        lectura["detalles"][0]["quitado_at"] = lectura["fila"]["creado_at"]
    elif caso == "reserva_liberada":
        lectura["detalles"][0]["reserva_estado"] = "LIBERADA"
    elif caso == "ventanas_distintas":
        segundo = deepcopy(lectura["detalles"][0])
        segundo.update(id=uuid4(), bolsa_id=uuid4(), publicacion_id=uuid4(),
                       fin_at=segundo["fin_at"] + timedelta(minutes=15))
        lectura["detalles"].append(segundo)
        lectura["fila"]["total_clp"] = 6000
    else:
        lectura["devoluciones"] = [lectura["reembolso"]]
        if caso == "cobro_duplicado":
            lectura["reembolso"]["motivo"] = "COBRO_DUPLICADO"
        else:
            lectura["reembolso"].update(intentos=0, estado="PENDIENTE", confirmado_at=None)


@pytest.mark.parametrize("caso", CASOS_PENDIENTES)
def test_casos_raros_conservan_comportamiento_de_lista(lectura, firmar, caso):
    preparar_caso(lectura, caso)
    comparar(lectura, firmar)


@pytest.mark.xfail(strict=True, reason="pendiente: ajuste de vista_pedido")
@pytest.mark.parametrize("caso", CASOS_PENDIENTES)
def test_casos_pendientes_de_presentacion(lectura, firmar, caso):
    preparar_caso(lectura, caso)
    respuesta = comparar(lectura, firmar)
    assert respuesta.status_code == 200, respuesta.text


@pytest.mark.parametrize("estado", ESTADOS)
def test_postgres_detalle_igual_a_lista(pedidos, firmar, estado):
    (vecino, otro), agregar = pedidos
    pedido_id = agregar(vecino, estado, [1500, 2000])
    ajeno = agregar(otro, "CONFIRMADO", [1000])
    cliente = TestClient(app)
    headers = firmar(vecino, rol="VECINO")
    lista = cliente.get(URL, headers=headers)
    detalle = cliente.get(f"{URL}/{pedido_id}", headers=headers)
    assert lista.status_code == detalle.status_code == 200
    assert detalle.json() == lista.json()["items"][0]
    for identificador, status, codigo in [(ajeno, 403, "RECURSO_AJENO"),
                                          (uuid4(), 404, "RECURSO_NO_ENCONTRADO")]:
        respuesta = cliente.get(f"{URL}/{identificador}", headers=headers)
        assert respuesta.status_code == status
        assert respuesta.json()["code"] == codigo


def test_operation_id():
    operacion = app.openapi()["paths"][URL + "/{pedidoId}"]["get"]
    assert operacion["operationId"] == "obtenerPedidoVecino"


@pytest.mark.parametrize("caso,motivo,intentos", [
    ("cobro_duplicado", "COBRO_DUPLICADO_100", 1),
    ("devolucion_sin_intentos", "PAGO_TARDIO_100", 0),
])
def test_reembolso_en_lista_y_detalle(lectura, firmar, caso, motivo, intentos):
    preparar_caso(lectura, caso)
    respuesta = comparar(lectura, firmar)
    assert respuesta.status_code == 200
    devolucion = respuesta.json()["reembolsos"][0]
    assert (devolucion["motivo"], devolucion["intentos"]) == (motivo, intentos)
    if not intentos:
        assert devolucion["estado"] == "SOLICITADO"
        assert "completadoEn" not in devolucion
