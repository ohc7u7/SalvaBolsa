from threading import Event
from unittest.mock import MagicMock

import pytest

from app.jobs import planificador


class Conexion:
    def __init__(self, servidor):
        self.servidor = servidor
        self.cerrada = False
        self.perdida = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.cerrada = True
        if self.servidor.dueno is self:
            self.servidor.dueno = None

    def execute(self, sql, params=None):
        if self.perdida:
            raise ConnectionError('dato privado')
        resultado = MagicMock()
        if 'pg_try_advisory_lock' in sql:
            if self.servidor.dueno is None:
                self.servidor.dueno = self
            resultado.fetchone.return_value = {'activo': self.servidor.dueno is self}
        return resultado


class Servidor:
    def __init__(self):
        self.dueno = None
        self.conexiones = []

    def conectar(self, **kwargs):
        assert kwargs['autocommit'] is True
        conn = Conexion(self)
        self.conexiones.append(conn)
        return conn


def test_una_instancia_activa_y_relevo():
    servidor = Servidor()
    detener_a, detener_b = Event(), Event()
    acciones, esperas = [], []
    def tarea_b(**kwargs):
        acciones.append('b')
        detener_b.set()
    def esperar_b(segundos):
        esperas.append(segundos)
        if len(esperas) == 1:
            assert acciones == ['a']
            # La sesión activa se cierra; la segunda toma el relevo.
            servidor.dueno.__exit__()
    def tarea_a(**kwargs):
        acciones.append('a')
        planificador.ejecutar(detener=detener_b, esperar=esperar_b, reloj=lambda: 0,
                              tareas=[tarea_b], conectar=servidor.conectar)
        detener_a.set()
    planificador.ejecutar(detener=detener_a, esperar=lambda s: None, reloj=lambda: 0,
                          tareas=[tarea_a], conectar=servidor.conectar)
    assert acciones == ['a', 'b']
    assert esperas == [10, 10]
    assert servidor.dueno is None
    assert all(c.cerrada for c in servidor.conexiones)


def test_error_no_detiene_y_cadencia(caplog):
    servidor, detener = Servidor(), Event()
    llamadas, esperas = [], []
    def fallar(**kwargs):
        raise RuntimeError('dato privado')
    def bien(**kwargs):
        llamadas.append(1)
    def esperar(segundos):
        esperas.append(segundos)
        detener.set()
    tiempos = iter([100, 102])
    planificador.ejecutar(detener=detener, esperar=esperar, reloj=lambda: next(tiempos),
                          tareas=[fallar, bien], conectar=servidor.conectar)
    assert llamadas == [1] and esperas == [8]
    assert 'dato privado' not in caplog.text


def test_perdida_bloqueo_no_ejecuta_hasta_recuperar(caplog):
    servidor, detener = Servidor(), Event()
    llamadas = []
    def primera(**kwargs):
        llamadas.append('primera')
        if len(servidor.conexiones) == 1:
            servidor.dueno.perdida = True
    def segunda(**kwargs):
        llamadas.append('segunda')
        detener.set()
    planificador.ejecutar(detener=detener, esperar=lambda s: None, reloj=lambda: 0,
                          tareas=[primera, segunda], conectar=servidor.conectar)
    assert llamadas == ['primera', 'primera', 'segunda']
    assert all(c.cerrada for c in servidor.conexiones)
    assert 'dato privado' not in caplog.text


def test_parada_entre_tareas():
    servidor, detener = Servidor(), Event()
    segunda = MagicMock()
    def primera(**kwargs):
        detener.set()
    planificador.ejecutar(detener=detener, tareas=[primera, segunda], conectar=servidor.conectar)
    segunda.assert_not_called()
    assert servidor.dueno is None


@pytest.mark.parametrize('senal', [planificador.signal.SIGINT, planificador.signal.SIGTERM])
def test_senales_y_restauracion(monkeypatch, senal):
    manejadores, restaurados = {}, []
    def registrar(s, handler):
        if callable(handler):
            manejadores[s] = handler
        else:
            restaurados.append(s)
        return 0
    def ejecutar(**kwargs):
        manejadores[senal](senal, None)
        assert kwargs['detener'].is_set()
    monkeypatch.setattr(planificador.signal, 'signal', registrar)
    monkeypatch.setattr(planificador, 'ejecutar', ejecutar)
    planificador.main()
    assert set(restaurados) == {planificador.signal.SIGINT, planificador.signal.SIGTERM}
