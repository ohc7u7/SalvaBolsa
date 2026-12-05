"""Retiro total de saldo y envío recuperable, sin conexión durante la llamada externa."""
from datetime import timedelta
import logging
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from app.esquemas.finanzas import RetiroFondos, UMBRAL_MINIMO_CLP
from app.integraciones import pasarela
from app.repositorios import retiros_fondos as repo
from app.nucleo.errores import ErrorAPI
from . import cuentas_abono, estados, idempotencia, movimientos, reloj

logger = logging.getLogger(__name__)


def auditar(conn, tabla, identificador, anterior, nuevo, actor='SISTEMA'):
    estados.auditar(conn, tabla, identificador, anterior, nuevo, actor_tipo=actor)


def comercio_existente(conn, identificador, *, bloquear=False):
    fila = repo.comercio(conn, identificador, bloquear=bloquear)
    if fila is None:
        raise ErrorAPI(404, 'RECURSO_NO_ENCONTRADO', 'No se encontró el comercio.')
    return fila


def presentar(conn, fila):
    op = repo.operacion(conn, fila['id'])
    intentos = repo.intentos(conn, op['id']) if op else []
    return RetiroFondos(
        retiroFondosId=fila['id'], monto=fila['monto_clp'], estado=fila['estado'],
        cuentaDestino=cuentas_abono.enmascarada(repo.cuenta(conn, fila['cuenta_abono_id'])),
        solicitadoEn=fila['solicitada_at'].astimezone(reloj.SANTIAGO),
        transferidoEn=fila['confirmada_at'].astimezone(reloj.SANTIAGO) if fila['confirmada_at'] else None,
        transferenciaId=op['referencia_externa'] if op else None,
        intentos=[dict(intento=i['numero'], ejecutadoEn=i['iniciado_at'].astimezone(reloj.SANTIAGO),
                       resultado=i['resultado']) for i in intentos if i['resultado'] != 'EN_CURSO']
    ).model_dump(mode='json', exclude_none=True)


def obtener(conn, comercio_id, identificador):
    comercio_existente(conn, comercio_id)
    fila = repo.obtener(conn, identificador, comercio_id)
    if fila is None:
        raise ErrorAPI(404, 'RECURSO_NO_ENCONTRADO', 'No se encontró el retiro de fondos.')
    return presentar(conn, fila)


def listar(conn, comercio_id, page, size):
    comercio_existente(conn, comercio_id)
    filas, total = repo.listar(conn, comercio_id, page, size)
    return dict(items=[presentar(conn, fila) for fila in filas],
                meta=dict(page=page, size=size, totalItems=total, totalPages=(total + size - 1) // size))


def umbral_retiro(conn, instante):
    configurado = repo.umbral_vigente(conn, instante)
    return max(UMBRAL_MINIMO_CLP, configurado or 0)


def solicitar(conn, comercio_id, datos, clave):
    # Serializa solicitudes de claves distintas antes de observar el saldo.
    comercio = comercio_existente(conn, comercio_id, bloquear=True)

    def crear():
        if not datos.confirmado:
            raise ErrorAPI(400, 'VALIDACION_ESQUEMA', 'Confirma el retiro del saldo disponible.')
        curso = repo.en_curso(conn, comercio_id)
        if curso:
            raise ErrorAPI(409, 'RETIRO_FONDOS_EN_CURSO', 'Ya tienes un retiro de fondos en curso',
                [dict(campo='retiroFondosId', motivo='Estado EN_TRANSFERENCIA', valor=str(curso['id']))])
        monto = movimientos.saldo_disponible(conn, comercio_id)
        instante = reloj.ahora(conn)
        umbral = umbral_retiro(conn, instante)
        if monto < umbral:
            minimo = f"{umbral:,}".replace(",", ".")
            raise ErrorAPI(422, 'SALDO_INSUFICIENTE', f'Necesitas al menos ${minimo} disponibles para retirar fondos',
                [dict(campo='saldoDisponible', motivo=f'Umbral mínimo {umbral} CLP', valor=str(monto))])
        cuenta = repo.cuenta_activa(conn, comercio_id)
        if cuenta is None:
            raise ErrorAPI(422, 'SIN_CUENTA_ABONO', 'Registra una cuenta de abono en Perfil del local',
                [dict(campo='cuentaAbono', motivo='No registrada', valor='')])
        cuentas_abono.enmascarada(cuenta)
        # La identidad económica sobrevive a la caducidad de la clave HTTP.
        fila = repo.crear(conn, comercio_id, cuenta['id'], monto, uuid4(), instante)
        auditar(conn, 'transferencias', fila['id'], None, 'EN_TRANSFERENCIA', 'COMERCIO')
        movimientos.registrar(conn, hecho=f"solicitar-transferencia:{fila['id']}", comercio_id=comercio_id,
            transferencia_id=fila['id'], monto=monto, origen='DISPONIBLE', destino='EN_TRANSFERENCIA',
            actor_tipo='COMERCIO')
        op = repo.crear_operacion(conn, fila, pasarela.PROVEEDOR, instante, instante + timedelta(hours=24))
        auditar(conn, 'operaciones_pasarela', op['id'], None, 'PENDIENTE', 'COMERCIO')
        return 201, presentar(conn, fila)

    return idempotencia.ejecutar(conn, usuario_id=comercio['usuario_id'], operacion='solicitarRetiroFondos',
        clave=clave, cuerpo=datos.model_dump(mode='json'), accion=crear)


def bloquear(conn, identificador):
    referencia = repo.obtener(conn, identificador)
    if referencia is None:
        raise ErrorAPI(404, 'RECURSO_NO_ENCONTRADO', 'No se encontró el retiro de fondos.')
    comercio_existente(conn, referencia['comercio_id'], bloquear=True)
    return (repo.obtener(conn, identificador, bloquear=True),
            repo.operacion(conn, identificador, bloquear=True))


def cambiar_operacion(conn, op, estado, proximo=None, actor='SISTEMA'):
    repo.cambiar_operacion(conn, op['id'], estado, proximo)
    auditar(conn, 'operaciones_pasarela', op['id'], op['estado'], estado, actor)


def resolver(conn, transferencia, instante, estado, destino, actor):
    # El webhook debe llamar antes de adquirir bloqueos de transferencia/operación.
    # Releer bajo bloqueo evita efectos repetidos incluso con una fila antigua.
    fila, op = bloquear(conn, transferencia['id'])
    if fila['estado'] != 'EN_TRANSFERENCIA':
        return False
    repo.cambiar_transferencia(conn, fila['id'], estado, instante)
    auditar(conn, 'transferencias', fila['id'], fila['estado'], estado, actor)
    movimientos.registrar(conn, hecho=f"resolver-transferencia:{fila['id']}",
        comercio_id=fila['comercio_id'], transferencia_id=fila['id'], monto=fila['monto_clp'],
        origen='EN_TRANSFERENCIA', destino=destino, actor_tipo=actor)
    cambiar_operacion(conn, op, 'CONFIRMADA' if estado == 'TRANSFERIDO' else 'FALLIDA', actor=actor)
    aviso = repo.notificar(conn, fila, estado, instante)
    if aviso:
        auditar(conn, 'notificaciones', aviso['id'], None, 'PENDIENTE', actor)
    return True


def confirmar_transferencia(conn, transferencia, instante):
    """Confirmar en la transacción del webhook, sin commit; orden comercio, transferencia, operación."""
    return resolver(conn, transferencia, instante, 'TRANSFERIDO', 'TRANSFERIDO', 'PASARELA')


def revertir_transferencia(conn, transferencia, instante):
    """Revertir una falla definitiva en la transacción del webhook, sin commit."""
    return resolver(conn, transferencia, instante, 'FALLIDO_REVERTIDO', 'DISPONIBLE', 'PASARELA')


def proximo_intento(op, instante):
    return min(instante + timedelta(minutes=15), op['reintentar_hasta'])


def cerrar_abandonados(conn, op, instante):
    for intento in repo.intentos(conn, op['id']):
        if intento['resultado'] == 'EN_CURSO':
            repo.terminar_intento(conn, intento['id'], 'SIN_RESPUESTA', instante)
            auditar(conn, 'intentos_pasarela', intento['id'], 'EN_CURSO', 'SIN_RESPUESTA')


def preparar(identificador):
    with psycopg.connect(row_factory=dict_row) as conn:
        fila, op = bloquear(conn, identificador)
        instante = reloj.ahora(conn)
        if (fila['estado'] != 'EN_TRANSFERENCIA'
                or op['estado'] not in ('PENDIENTE', 'REINTENTANDO', 'ENVIADA')
                or op['proximo_intento_at'] is None or op['proximo_intento_at'] > instante):
            return None
        cerrar_abandonados(conn, op, instante)
        if instante >= op['reintentar_hasta']:
            resolver(conn, fila, instante, 'FALLIDO_REVERTIDO', 'DISPONIBLE', 'SISTEMA')
            return None
        datos = cuentas_abono.descifrar(repo.cuenta(conn, fila['cuenta_abono_id']))
        intento = repo.reservar_intento(conn, op['id'], instante, proximo_intento(op, instante))
        auditar(conn, 'intentos_pasarela', intento, None, 'EN_CURSO')
        return fila, datos, intento, repo.eventos(conn, op['id'])


def finalizar(identificador, intento, referencia, eventos_previos):
    with psycopg.connect(row_factory=dict_row) as conn:
        fila, op = bloquear(conn, identificador)
        instante = reloj.ahora(conn)
        resultado = 'ACEPTADA' if referencia else 'SIN_RESPUESTA'
        if not repo.terminar_intento(conn, intento, resultado, instante):
            return
        auditar(conn, 'intentos_pasarela', intento, 'EN_CURSO', resultado)
        ultimo = repo.intentos(conn, op['id'])[-1]
        if (fila['estado'] != 'EN_TRANSFERENCIA' or ultimo['id'] != intento
                or repo.eventos(conn, op['id']) != eventos_previos):
            return
        if referencia:
            repo.guardar_referencia(conn, op['id'], referencia)
        if instante >= op['reintentar_hasta']:
            resolver(conn, fila, instante, 'FALLIDO_REVERTIDO', 'DISPONIBLE', 'SISTEMA')
        else:
            cambiar_operacion(conn, op, 'ENVIADA' if referencia else 'REINTENTANDO', proximo_intento(op, instante))


def enviar_uno(identificador):
    preparado = preparar(identificador)
    if preparado is None:
        return False
    fila, cuenta, intento, eventos = preparado
    referencia = None
    try:
        # No hay conexión abierta; todo reintento conserva la identidad externa.
        referencia = pasarela.transferir(transferencia_id=fila['id'], idempotencia=fila['idempotencia'],
                                         monto=fila['monto_clp'], cuenta=cuenta)
    except pasarela.ErrorPasarela:
        pass
    finalizar(fila['id'], intento, referencia, eventos)
    return True


def enviar_pendientes(limite=100, *, verificar=None):
    if type(limite) is not int or limite < 1:
        raise ValueError('Límite inválido.')
    with psycopg.connect(row_factory=dict_row) as conn:
        candidatos = repo.pendientes(conn, reloj.ahora(conn), limite)
    enviados = 0
    for fila in candidatos:
        if verificar:
            verificar()
        try:
            enviados += int(enviar_uno(fila['transferencia_id']))
        except Exception:
            logger.error('No se pudo procesar un retiro de fondos.')
    return enviados
