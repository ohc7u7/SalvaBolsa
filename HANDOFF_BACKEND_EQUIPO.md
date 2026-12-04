# Traspaso del backend: pendientes y dependencias

Fecha: 2026-12-04. Rama de origen: `feature/backend-julio`.
Reparto según `Responsables_Endpoints_SalvaBolsa.xlsx` (49 operaciones del contrato 1.0.0).

## 1. Endpoints y procesos pendientes por integrante

### Julio Contreras (responsable de 14)

Las 14 rutas están implementadas y probadas con PostgreSQL:
18 previsualizarPublicacion, 19 publicarBolsas, 20 listarPublicacionesComercio,
21 obtenerPublicacionComercio, 23 despublicarBolsas, 24 ejecutarExpiracionBolsas,
25 descubrirPublicacionesCercanas, 30 agregarAlCarrito, 31 quitarDelCarrito,
32 vaciarCarrito, 33 ejecutarLiberacionRetenciones, 46 listarRetirosFondos,
47 solicitarRetiroFondos y 48 obtenerRetiroFondos.

Queda solo apoyar la revisión de las rutas de los demás.

### Joaquín Aravena

| # | Operación | Estado |
|---|-----------|--------|
| 1-4 | registrarVecino, registrarComercio, confirmar y reenviar verificación | Implementadas en esta rama. Falta su revisión. |
| 10 | obtenerPerfilLocal (`GET /comercios/me`) | **No existe** |
| 11 | actualizarPerfilLocal (`PATCH /comercios/me`) | **No existe** |
| 43 | obtenerResumenSemanal | **No existe** |
| 44 | obtenerSaldo | **No existe**. Puede usar `movimientos.saldo_disponible()`. |
| 45 | listarMovimientos | **No existe**. Lee `salvabolsa.movimientos_financieros`. |

### Sebastián Aillapan

| # | Operación | Estado |
|---|-----------|--------|
| 5-9 | login, refresh, logout, recuperación y restablecimiento de contraseña | Implementadas en esta rama. Falta su revisión. |
| 12 | registrarCuentaAbono (`PUT /comercios/me/cuenta-abono`) | Implementada en `app/controladores/comercios.py`. Cifra con `cuentas_abono.cifrar()`, valida el dígito verificador del RUT (422 `RUT_INVALIDO`) y conserva la cuenta anterior desactivada. Cambiarla responde 409 `CAMBIO_RESTRINGIDO` con un retiro en curso o pedidos CONFIRMADO; registrar la primera siempre se permite. |
| 29 | obtenerCarrito | Implementada. Falta su revisión. |
| 34-40 | iniciarPago, webhook de pagos, detalle del pedido, credencial, validar y confirmar retiro, cierre por no retiro | Implementadas en esta rama. Falta su revisión. |
| 49 | recibirEventoTransferencia (`POST /webhooks/pasarela/transferencias`) | Implementada en `app/servicios/eventos_transferencia.py`. `TRANSFERENCIA_FALLIDA` sigue el contrato: programa un reintento a los 15 min y solo revierte al saldo cuando vence el plazo de 24 h. |

Procesos de Sebastián en el despliegue:
- Ejecutar el planificador con `python -m app.jobs.planificador`. Corre cada 10 s. Libera retenciones, expira bolsas, liquida los no retiros y reintenta reembolsos y transferencias. Un bloqueo en la base impide que dos procesos lo ejecuten a la vez.
- Configurar las claves del README: QR, código de respaldo, pasarela, planificador y cuenta de abono.

### Orlando Caullan

| # | Operación | Estado |
|---|-----------|--------|
| 13-17, 22 | plantillas y borrador similar | Implementadas. |
| 26 | obtenerDetallePublicacion (`GET /publicaciones/{publicacionId}`) | **No está publicada** como ruta. La lógica existe en `app/detalle_publicacion.py`. |
| 27-28 | perfil del vecino | Implementadas. |
| 41 | listarMisRescates | Implementada. **Responde 500** en tres casos: una reserva VENCIDA, un reembolso sin intentos o ventanas distintas en un pedido. Hay 7 pruebas xfail estrictas que fallarán cuando se corrija; en ese momento hay que quitarles la marca. |
| 42 | obtenerMetricasVecino | Implementada. |

### Decisiones pendientes del equipo

1. **Pago con monto distinto al total.** Pasa cuando el vecino edita el carrito después de un pago rechazado o vencido, y luego llega la aprobación de la sesión anterior. Hoy el pedido queda CONFIRMADO con un pago que no coincide con el total. Falta acordar si se devuelve todo. Está reproducido en `tests/test_eventos_pago.py` (4 casos xfail).
2. **COBRO_DUPLICADO** y el efecto de cobro duplicado al 100 % no están en el contrato 1.0.
3. **Cambios del contrato 1.0.1**: ventanas distintas en un pedido, devoluciones sin intentos y el resto de esa versión.
4. **`urlRetorno`** acepta cualquier dominio http o https. Conviene limitarlo a los dominios de la aplicación.
5. **Configuración antes de cobrar.** Si faltan las claves del QR, el evento de pago responde 500 y se revierte. Propuesta:
   - `iniciarPago` llama a `credenciales.configuracion()` y revisa el secreto de la pasarela antes de crear la sesión.
   - Si falta algo, responde 500 sin abrir la sesión de pago.
   - Además, la aplicación debería fallar al arrancar si falta una clave.

## 2. Dependencias de los módulos creados o cambiados hoy

| Módulo | Qué hace | Depende de o bloquea a |
|--------|----------|------------------------|
| `app/controladores/finanzas.py`, `app/servicios/retiros_fondos.py`, `app/repositorios/retiros_fondos.py` | Rutas 46 a 48 del retiro de fondos | El comercio registra su cuenta con la **#12** y la pasarela informa el resultado con la **#49**; ambas ya están publicadas. |
| `app/servicios/cuentas_abono.py` | Cifra y descifra la cuenta de abono con AES-GCM (`SALVABOLSA_CUENTA_ABONO_KEY`, `SALVABOLSA_CUENTA_ABONO_KID`) | La **#12** guarda `datos_cifrados` con el `id` de la fila como dato asociado, más `ultimos_4`. La **#10 obtenerPerfilLocal** (Joaquín) puede usar `enmascarada()` sobre `repositorios.retiros_fondos.cuenta_activa()`. |
| `app/integraciones/pasarela.py` (`transferir`) | Simulador de la orden de transferencia | Sebastián conecta la pasarela real de certificación junto con la #49. |
| `app/jobs/planificador.py` | Agrega el reintento de transferencias | El despliegue (T27, Sebastián) debe ejecutarlo como proceso aparte. |
| `app/servicios/movimientos.py` | Movimientos DISPONIBLE, EN_TRANSFERENCIA y TRANSFERIDO | Es la base de **#44 obtenerSaldo** y **#45 listarMovimientos** (Joaquín). |
| `app/servicios/eventos_pago.py` | Avisa al vecino del pago tardío reembolsado, espera hasta 5 s por una bolsa libre bloqueada y rechaza con 400 los caracteres nulos | Comparte el orden de bloqueo con la **#33** liberar retenciones: vecino, pedido y bolsas por id. La **#49** debe firmar y validar del mismo modo. |
| `app/servicios/credenciales.py` | Renueva la credencial si cambia `SALVABOLSA_QR_KID` | Afecta a la **#37** (credencial) y la **#38** (validar retiro): un QR firmado con el kid anterior deja de validar. |
| Notificaciones `PAGO_TARDIO_REEMBOLSO_TOTAL` y de transferencias | Filas en `salvabolsa.notificaciones` | Falta el proceso que las envíe por push o correo (RF-25). Hoy solo quedan PENDIENTE. |
