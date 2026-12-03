import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.errors import CheckViolation, ObjectNotInPrerequisiteState, UniqueViolation
from psycopg.rows import dict_row
import pytest


pytestmark = pytest.mark.skipif(
    os.getenv("SALVA_TEST_POSTGRES") != "1",
    reason="Requiere SALVA_TEST_POSTGRES=1 y PostgreSQL con el esquema aplicado",
)

TABLAS = set("""
    usuarios sesiones tokens_cuenta consentimientos solicitudes_privacidad auditoria
    opciones_recordatorio vecinos comercios preferencias_canal dispositivos_push
    notificaciones envios_notificacion categorias politicas_negocio plantillas_bolsa
    publicaciones bolsas pedidos detalles_pedido reservas pagos credenciales_retiro
    validaciones_retiro liquidaciones reembolsos cuentas_abono transferencias
    movimientos_financieros operaciones_pasarela intentos_pasarela eventos_pasarela
""".split())


@pytest.fixture
def conn():
    with psycopg.connect(row_factory=dict_row) as conexion:
        with conexion.transaction(force_rollback=True):
            conexion.execute("SET LOCAL TIME ZONE 'America/Santiago'")
            yield conexion


def insertar(conn, tabla, **valores):
    consulta = sql.SQL("INSERT INTO {} ({}) VALUES ({}) RETURNING id").format(
        sql.Identifier("salvabolsa", tabla),
        sql.SQL(", ").join(map(sql.Identifier, valores)),
        sql.SQL(", ").join(sql.Placeholder() for _ in valores),
    )
    return conn.execute(consulta, tuple(valores.values())).fetchone()["id"]


def crear_padres(conn):
    """Crea una cadena independiente; la transacción de la prueba la revierte."""
    ahora = datetime.now(timezone.utc)
    fin = ahora + timedelta(hours=2)
    usuario = insertar(
        conn, "usuarios", email=f"{uuid4()}@example.invalid", nombre="Vecino prueba",
        telefono="+56912345678", password_hash="solo-prueba", rol="VECINO",
    )
    recordatorio = conn.execute(
        "SELECT id FROM salvabolsa.opciones_recordatorio WHERE minutos=30"
    ).fetchone()["id"]
    vecino = insertar(conn, "vecinos", id=usuario, comuna="Temuco", recordatorio_id=recordatorio)
    comerciante = insertar(
        conn, "usuarios", email=f"{uuid4()}@example.invalid", nombre="Comercio prueba",
        telefono="+56912345678", password_hash="solo-prueba", rol="COMERCIO",
    )
    comercio = insertar(
        conn, "comercios", usuario_id=comerciante, rut=uuid4().hex[:12],
        credencial_comercial="1234", nombre="Comercio prueba", direccion="Dirección prueba",
        comuna="Temuco", telefono="+56912345678", latitud=-38, longitud=-72,
        cierre_habitual="20:00", retiro_inicio_habitual="16:00", retiro_fin_habitual="19:00",
    )
    categoria = conn.execute(
        "SELECT id FROM salvabolsa.categorias WHERE nombre='Abarrotes'"
    ).fetchone()["id"]
    politica = conn.execute(
        "SELECT id FROM salvabolsa.politicas_negocio ORDER BY vigente_desde LIMIT 1"
    ).fetchone()["id"]
    plantilla = insertar(
        conn, "plantillas_bolsa", comercio_id=comercio, categoria_id=categoria,
        nombre="Bolsa prueba", contenido_posible="Pan", alergenos="GLUTEN",
        valor_referencia_clp=2000,
    )
    publicacion = insertar(
        conn, "publicaciones", comercio_id=comercio, plantilla_id=plantilla,
        categoria_id=categoria, politica_id=politica, nombre="Bolsa prueba",
        contenido_posible="Pan", alergenos="GLUTEN", precio_clp=1000,
        valor_minimo_clp=2000, cantidad_inicial=2,
        fecha_local=conn.execute("SELECT current_date AS fecha").fetchone()["fecha"],
        inicio_at=ahora, fin_at=fin, cierre_at=fin, limite_retiro_at=fin,
        declaracion_version="v1", declaracion_aceptada_at=ahora,
    )
    datos_pedido = dict(
        vecino_id=vecino, comercio_id=comercio, politica_id=politica,
        total_clp=1000, vence_retencion_at=fin, inicio_retiro_at=ahora,
        limite_retiro_at=fin, cierre_at=fin, direccion_retiro_snapshot="Dirección prueba",
    )
    pedido = insertar(conn, "pedidos", numero=uuid4().hex[:30], **datos_pedido)
    detalle = insertar(
        conn, "detalles_pedido", pedido_id=pedido, publicacion_id=publicacion,
        precio_clp=1000, valor_minimo_clp=2000,
    )
    bolsa = insertar(conn, "bolsas", publicacion_id=publicacion)
    reserva = insertar(conn, "reservas", detalle_id=detalle, bolsa_id=bolsa, vence_at=fin)
    pago = insertar(
        conn, "pagos", pedido_id=pedido, proveedor="prueba", idempotencia=uuid4(),
        monto_clp=1000, vence_at=fin,
    )
    reembolso = insertar(
        conn, "reembolsos", pago_id=pago, monto_clp=1000,
        motivo="PAGO_TARDIO", idempotencia=uuid4(),
    )
    return dict(
        usuarios=usuario, pedidos=pedido, bolsas=bolsa, reservas=reserva,
        pagos=pago, reembolsos=reembolso, comercio=comercio, publicacion=publicacion,
        detalle=detalle, datos_pedido=datos_pedido, fin=fin,
    )


@pytest.fixture
def padres(conn):
    return crear_padres(conn)


def test_existen_las_32_tablas(conn):
    tablas = conn.execute("""
        SELECT table_name FROM information_schema.tables
        WHERE table_schema='salvabolsa' AND table_type='BASE TABLE'
    """).fetchall()
    assert len(TABLAS) == 32
    assert TABLAS <= {fila["table_name"] for fila in tablas}


def test_datos_iniciales(conn):
    categorias = conn.execute("SELECT nombre FROM salvabolsa.categorias").fetchall()
    assert {"Lácteos", "Panadería y pastelería", "Abarrotes", "Fiambrería", "Frutas y verduras"} <= {
        fila["nombre"] for fila in categorias
    }
    opciones = conn.execute("SELECT minutos FROM salvabolsa.opciones_recordatorio WHERE activa").fetchall()
    assert {15, 30, 60} <= {fila["minutos"] for fila in opciones}
    politicas = conn.execute("""
        SELECT retencion_min, max_retenidas, tolerancia_min, descuento_min_pct,
               reembolso_no_retiro_pct, umbral_transferencia_clp, vigencia_qr_min,
               comision_pct, regla_credencial_comercial
        FROM salvabolsa.politicas_negocio WHERE vigente_desde='2026-01-01 00:00-03'
    """).fetchall()
    assert dict(
        retencion_min=10, max_retenidas=3, tolerancia_min=15, descuento_min_pct=50,
        reembolso_no_retiro_pct=30, umbral_transferencia_clp=5000,
        vigencia_qr_min=180, comision_pct=0, regla_credencial_comercial="^[0-9]{4,10}$",
    ) in politicas


@pytest.mark.parametrize("tabla,columna", [
    ("usuarios", "rol"), ("pedidos", "estado"), ("bolsas", "estado"),
    ("reservas", "estado"), ("pagos", "estado"), ("reembolsos", "estado"),
])
def test_rechaza_valor_fuera_de_lista(conn, padres, tabla, columna):
    with pytest.raises(CheckViolation) as error:
        with conn.transaction():
            conn.execute(
                sql.SQL("UPDATE {} SET {}=%s WHERE id=%s").format(
                    sql.Identifier("salvabolsa", tabla), sql.Identifier(columna),
                ),
                ("FUERA_DE_LISTA", padres[tabla]),
            )
    assert error.value.diag.constraint_name == f"ck_{tabla}_{columna}"


def test_reserva_exclusiva_y_liberacion(conn, padres):
    detalle = insertar(
        conn, "detalles_pedido", pedido_id=padres["pedidos"],
        publicacion_id=padres["publicacion"], precio_clp=1000, valor_minimo_clp=2000,
    )
    with pytest.raises(UniqueViolation) as error:
        with conn.transaction():
            insertar(conn, "reservas", detalle_id=detalle,
                     bolsa_id=padres["bolsas"], vence_at=padres["fin"])
    assert error.value.diag.constraint_name == "ux_reservas_bolsa_activa"
    conn.execute("""
        UPDATE salvabolsa.reservas SET estado='LIBERADA', cerrada_at=now() WHERE id=%s
    """, (padres["reservas"],))
    insertar(conn, "auditoria", actor_tipo="SISTEMA", accion="LIBERAR_RESERVA",
             entidad="reservas", entidad_id=str(padres["reservas"]))
    segunda = insertar(conn, "reservas", detalle_id=detalle,
                       bolsa_id=padres["bolsas"], vence_at=padres["fin"])
    assert segunda != padres["reservas"]


def test_carrito_unico_y_confirmados_multiples(conn, padres):
    with pytest.raises(UniqueViolation) as error:
        with conn.transaction():
            insertar(conn, "pedidos", numero=uuid4().hex[:30], **padres["datos_pedido"])
    assert error.value.diag.constraint_name == "ux_pedidos_carrito"
    confirmados = [
        insertar(conn, "pedidos", numero=uuid4().hex[:30], estado="CONFIRMADO",
                 **padres["datos_pedido"])
        for _ in range(2)
    ]
    assert len(set(confirmados)) == 2


def test_pago_aplicado_unico(conn, padres):
    datos = dict(
        pedido_id=padres["pedidos"], proveedor="prueba", monto_clp=1000,
        estado="APROBADO", aplicado=True, vence_at=padres["fin"],
        aprobado_at=datetime.now(timezone.utc),
    )
    insertar(conn, "pagos", idempotencia=uuid4(), **datos)
    with pytest.raises(UniqueViolation) as error:
        with conn.transaction():
            insertar(conn, "pagos", idempotencia=uuid4(), **datos)
    assert error.value.diag.constraint_name == "ux_pagos_pedido_aplicado"


def test_liquidacion_exige_suma_correcta(conn, padres):
    with pytest.raises(CheckViolation) as error:
        with conn.transaction():
            insertar(
                conn, "liquidaciones", pedido_id=padres["pedidos"], pago_id=padres["pagos"],
                tipo="NO_RETIRO", total_clp=1000, comercio_clp=700, vecino_clp=200,
                reembolso_pct=30,
            )
    assert error.value.diag.constraint_name == "ck_liquidaciones_suma"


def test_operacion_exige_fk_del_tipo(conn, padres):
    with pytest.raises(CheckViolation) as error:
        with conn.transaction():
            insertar(
                conn, "operaciones_pasarela", tipo="TRANSFERENCIA", pago_id=padres["pagos"],
                idempotencia=uuid4(), proveedor="prueba", reintentar_hasta=padres["fin"],
            )
    assert error.value.diag.constraint_name == "ck_operaciones_pasarela_referencia"


@pytest.mark.parametrize("tabla", ["auditoria", "politicas_negocio", "movimientos_financieros"])
@pytest.mark.parametrize("operacion", ["UPDATE", "DELETE"])
def test_tablas_inmutables(conn, padres, tabla, operacion):
    if tabla == "auditoria":
        fila = insertar(conn, tabla, actor_tipo="SISTEMA", accion="PRUEBA",
                        entidad="pedidos", entidad_id=str(padres["pedidos"]))
    elif tabla == "politicas_negocio":
        fila = insertar(conn, tabla, vigente_desde=datetime.now(timezone.utc),
                        regla_credencial_comercial="^[0-9]{4,10}$")
    else:
        fila = insertar(conn, tabla, comercio_id=padres["comercio"], pago_id=padres["pagos"],
                        monto_clp=1000, origen="EXTERNO", destino="EN_CUSTODIA",
                        idempotencia=uuid4())
    tabla_sql = sql.Identifier("salvabolsa", tabla)
    assert conn.execute(sql.SQL("SELECT id FROM {} WHERE id=%s").format(tabla_sql),
                        (fila,)).fetchone()["id"] == fila
    sentencia = (
        sql.SQL("UPDATE {} SET id=id WHERE id=%s") if operacion == "UPDATE"
        else sql.SQL("DELETE FROM {} WHERE id=%s")
    )
    with pytest.raises(ObjectNotInPrerequisiteState, match="es inmutable"):
        with conn.transaction():
            conn.execute(sentencia.format(tabla_sql), (fila,))
    assert conn.execute(sql.SQL("SELECT id FROM {} WHERE id=%s").format(tabla_sql),
                        (fila,)).fetchone()["id"] == fila
