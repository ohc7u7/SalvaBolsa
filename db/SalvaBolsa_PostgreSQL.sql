BEGIN;
SET TIME ZONE 'America/Santiago';

CREATE SCHEMA salvabolsa;

CREATE TABLE salvabolsa.usuarios (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email varchar(254) NOT NULL,
    nombre varchar(100) NOT NULL,
    telefono varchar(12) NOT NULL,
    password_hash text NOT NULL,
    rol varchar(32) NOT NULL,
    estado varchar(32) NOT NULL DEFAULT 'PENDIENTE',
    fallos_login integer NOT NULL DEFAULT 0,
    bloqueado_hasta timestamptz,
    creado_at timestamptz NOT NULL DEFAULT now(),
    eliminado_at timestamptz,
    CONSTRAINT uq_usuarios_email UNIQUE (email),
    CONSTRAINT ck_usuarios_email CHECK (email = lower(email)),
    CONSTRAINT ck_usuarios_rol CHECK (rol IN ('VECINO', 'COMERCIO')),
    CONSTRAINT ck_usuarios_estado CHECK (estado IN ('PENDIENTE', 'ACTIVA', 'BLOQUEADA', 'ELIMINADA')),
    CONSTRAINT ck_usuarios_fallos_login CHECK (fallos_login >= 0),
    CONSTRAINT ck_usuarios_telefono CHECK (telefono ~ '^\+569[0-9]{8}$')
);

CREATE TABLE salvabolsa.sesiones (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    usuario_id uuid NOT NULL CONSTRAINT fk_sesiones_usuario REFERENCES salvabolsa.usuarios(id),
    refresh_hash bytea NOT NULL CONSTRAINT uq_sesiones_refresh_hash UNIQUE,
    creada_at timestamptz NOT NULL DEFAULT now(),
    ultima_actividad_at timestamptz NOT NULL DEFAULT now(),
    expira_at timestamptz NOT NULL,
    revocada_at timestamptz,
    CONSTRAINT ck_sesiones_expira CHECK (expira_at > creada_at)
);

CREATE TABLE salvabolsa.tokens_cuenta (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    usuario_id uuid NOT NULL CONSTRAINT fk_tokens_cuenta_usuario REFERENCES salvabolsa.usuarios(id),
    proposito varchar(32) NOT NULL,
    token_hash bytea NOT NULL CONSTRAINT uq_tokens_cuenta_token_hash UNIQUE,
    email_destino varchar(254),
    creado_at timestamptz NOT NULL DEFAULT now(),
    expira_at timestamptz NOT NULL,
    consumido_at timestamptz,
    CONSTRAINT ck_tokens_cuenta_proposito CHECK (proposito IN ('VERIFICAR_EMAIL', 'CAMBIAR_EMAIL', 'RESTABLECER_PASSWORD')),
    CONSTRAINT ck_tokens_cuenta_expira CHECK (expira_at > creado_at),
    CONSTRAINT ck_tokens_cuenta_destino CHECK (proposito <> 'CAMBIAR_EMAIL' OR email_destino IS NOT NULL)
);

CREATE TABLE salvabolsa.consentimientos (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    usuario_id uuid NOT NULL CONSTRAINT fk_consentimientos_usuario REFERENCES salvabolsa.usuarios(id),
    tipo varchar(32) NOT NULL,
    version_documento varchar(40) NOT NULL,
    otorgado_at timestamptz NOT NULL DEFAULT now(),
    revocado_at timestamptz,
    CONSTRAINT ck_consentimientos_tipo CHECK (tipo IN ('TERMINOS', 'PRIVACIDAD', 'UBICACION'))
);

CREATE TABLE salvabolsa.solicitudes_privacidad (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    usuario_id uuid NOT NULL CONSTRAINT fk_solicitudes_privacidad_usuario REFERENCES salvabolsa.usuarios(id),
    tipo varchar(32) NOT NULL,
    estado varchar(32) NOT NULL DEFAULT 'PENDIENTE',
    solicitada_at timestamptz NOT NULL DEFAULT now(),
    resuelta_at timestamptz,
    resultado text,
    CONSTRAINT ck_solicitudes_privacidad_tipo CHECK (tipo IN ('ACCESO', 'RECTIFICACION', 'SUPRESION', 'OPOSICION', 'PORTABILIDAD', 'BLOQUEO')),
    CONSTRAINT ck_solicitudes_privacidad_estado CHECK (estado IN ('PENDIENTE', 'RESUELTA', 'RECHAZADA'))
);

CREATE TABLE salvabolsa.auditoria (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    actor_usuario_id uuid CONSTRAINT fk_auditoria_actor_usuario REFERENCES salvabolsa.usuarios(id),
    actor_tipo varchar(32) NOT NULL,
    accion varchar(60) NOT NULL,
    entidad varchar(60) NOT NULL,
    entidad_id text NOT NULL,
    antes jsonb,
    despues jsonb,
    monto_clp bigint,
    correlacion_id uuid NOT NULL DEFAULT gen_random_uuid(),
    creado_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_auditoria_actor_tipo CHECK (actor_tipo IN ('VECINO', 'COMERCIO', 'SISTEMA', 'PASARELA'))
);

CREATE TABLE salvabolsa.opciones_recordatorio (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    minutos smallint NOT NULL CONSTRAINT uq_opciones_recordatorio_minutos UNIQUE,
    activa boolean NOT NULL DEFAULT true,
    CONSTRAINT ck_opciones_recordatorio_minutos CHECK (minutos >= 0)
);

CREATE TABLE salvabolsa.vecinos (
    id uuid PRIMARY KEY CONSTRAINT fk_vecinos_usuario REFERENCES salvabolsa.usuarios(id),
    comuna varchar(30) NOT NULL,
    barrio varchar(100),
    recordatorio_id uuid NOT NULL CONSTRAINT fk_vecinos_recordatorio REFERENCES salvabolsa.opciones_recordatorio(id),
    CONSTRAINT ck_vecinos_comuna CHECK (comuna IN ('Temuco', 'Padre Las Casas'))
);

CREATE TABLE salvabolsa.comercios (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    usuario_id uuid NOT NULL CONSTRAINT fk_comercios_usuario REFERENCES salvabolsa.usuarios(id) CONSTRAINT uq_comercios_usuario UNIQUE,
    rut varchar(12) NOT NULL CONSTRAINT uq_comercios_rut UNIQUE,
    credencial_comercial varchar(100) NOT NULL,
    nombre varchar(100) NOT NULL,
    direccion varchar(250) NOT NULL,
    comuna varchar(30) NOT NULL,
    telefono varchar(12) NOT NULL,
    latitud numeric(9,6) NOT NULL,
    longitud numeric(9,6) NOT NULL,
    cierre_habitual time NOT NULL,
    retiro_inicio_habitual time NOT NULL,
    retiro_fin_habitual time NOT NULL,
    validacion_bloqueada_hasta timestamptz,
    CONSTRAINT ck_comercios_comuna CHECK (comuna IN ('Temuco', 'Padre Las Casas')),
    CONSTRAINT ck_comercios_latitud CHECK (latitud BETWEEN -90 AND 90),
    CONSTRAINT ck_comercios_longitud CHECK (longitud BETWEEN -180 AND 180),
    CONSTRAINT ck_comercios_retiro CHECK (retiro_inicio_habitual < retiro_fin_habitual),
    CONSTRAINT ck_comercios_cierre CHECK (retiro_fin_habitual <= cierre_habitual),
    CONSTRAINT ck_comercios_telefono CHECK (telefono ~ '^\+569[0-9]{8}$')
);

CREATE TABLE salvabolsa.preferencias_canal (
    usuario_id uuid NOT NULL CONSTRAINT fk_preferencias_canal_usuario REFERENCES salvabolsa.usuarios(id),
    canal varchar(10) NOT NULL,
    habilitado boolean NOT NULL DEFAULT true,
    PRIMARY KEY (usuario_id, canal),
    CONSTRAINT ck_preferencias_canal_canal CHECK (canal IN ('PUSH', 'EMAIL', 'SMS'))
);

CREATE TABLE salvabolsa.dispositivos_push (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    usuario_id uuid NOT NULL CONSTRAINT fk_dispositivos_push_usuario REFERENCES salvabolsa.usuarios(id),
    token_cifrado bytea NOT NULL,
    token_huella bytea NOT NULL CONSTRAINT uq_dispositivos_push_token_huella UNIQUE,
    plataforma varchar(32) NOT NULL,
    activo boolean NOT NULL DEFAULT true,
    actualizado_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_dispositivos_push_plataforma CHECK (plataforma IN ('ANDROID', 'IOS', 'WEB'))
);

CREATE TABLE salvabolsa.categorias (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    nombre varchar(40) NOT NULL CONSTRAINT uq_categorias_nombre UNIQUE
);

CREATE TABLE salvabolsa.politicas_negocio (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    vigente_desde timestamptz NOT NULL,
    retencion_min smallint NOT NULL DEFAULT 10,
    max_retenidas smallint NOT NULL DEFAULT 3,
    tolerancia_min smallint NOT NULL DEFAULT 15,
    descuento_min_pct numeric(5,2) NOT NULL DEFAULT 50,
    reembolso_no_retiro_pct numeric(5,2) NOT NULL DEFAULT 30,
    umbral_transferencia_clp bigint NOT NULL DEFAULT 5000,
    vigencia_qr_min smallint NOT NULL DEFAULT 180,
    comision_pct numeric(5,2) NOT NULL DEFAULT 0,
    regla_credencial_comercial text NOT NULL,
    CONSTRAINT ck_politicas_negocio_retencion CHECK (retencion_min > 0),
    CONSTRAINT ck_politicas_negocio_max_retenidas CHECK (max_retenidas > 0),
    CONSTRAINT ck_politicas_negocio_tolerancia CHECK (tolerancia_min >= 0),
    CONSTRAINT ck_politicas_negocio_descuento CHECK (descuento_min_pct BETWEEN 0 AND 100),
    CONSTRAINT ck_politicas_negocio_reembolso CHECK (reembolso_no_retiro_pct BETWEEN 0 AND 100),
    CONSTRAINT ck_politicas_negocio_umbral CHECK (umbral_transferencia_clp >= 0),
    CONSTRAINT ck_politicas_negocio_vigencia_qr CHECK (vigencia_qr_min > 0),
    CONSTRAINT ck_politicas_negocio_comision CHECK (comision_pct BETWEEN 0 AND 100)
);

CREATE TABLE salvabolsa.plantillas_bolsa (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    comercio_id uuid NOT NULL CONSTRAINT fk_plantillas_bolsa_comercio REFERENCES salvabolsa.comercios(id),
    categoria_id uuid NOT NULL CONSTRAINT fk_plantillas_bolsa_categoria REFERENCES salvabolsa.categorias(id),
    nombre varchar(60) NOT NULL,
    contenido_posible varchar(200) NOT NULL,
    alergenos text NOT NULL,
    valor_referencia_clp bigint NOT NULL,
    archivada_at timestamptz,
    CONSTRAINT ck_plantillas_bolsa_valor CHECK (valor_referencia_clp > 0)
);

CREATE TABLE salvabolsa.publicaciones (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    comercio_id uuid NOT NULL CONSTRAINT fk_publicaciones_comercio REFERENCES salvabolsa.comercios(id),
    plantilla_id uuid NOT NULL CONSTRAINT fk_publicaciones_plantilla REFERENCES salvabolsa.plantillas_bolsa(id),
    categoria_id uuid NOT NULL CONSTRAINT fk_publicaciones_categoria REFERENCES salvabolsa.categorias(id),
    politica_id uuid NOT NULL CONSTRAINT fk_publicaciones_politica REFERENCES salvabolsa.politicas_negocio(id),
    nombre varchar(60) NOT NULL,
    contenido_posible varchar(200) NOT NULL,
    alergenos text NOT NULL,
    precio_clp bigint NOT NULL,
    valor_minimo_clp bigint NOT NULL,
    cantidad_inicial integer NOT NULL,
    fecha_local date NOT NULL,
    inicio_at timestamptz NOT NULL,
    fin_at timestamptz NOT NULL,
    cierre_at timestamptz NOT NULL,
    limite_retiro_at timestamptz NOT NULL,
    declaracion_version varchar(40) NOT NULL,
    declaracion_aceptada_at timestamptz NOT NULL,
    creada_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_publicaciones_precio CHECK (precio_clp > 0),
    CONSTRAINT ck_publicaciones_valor CHECK (valor_minimo_clp > precio_clp),
    CONSTRAINT ck_publicaciones_cantidad CHECK (cantidad_inicial >= 1),
    CONSTRAINT ck_publicaciones_inicio CHECK (inicio_at < fin_at),
    CONSTRAINT ck_publicaciones_fin CHECK (fin_at <= limite_retiro_at),
    CONSTRAINT ck_publicaciones_limite CHECK (limite_retiro_at <= cierre_at)
);

CREATE TABLE salvabolsa.bolsas (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    publicacion_id uuid NOT NULL CONSTRAINT fk_bolsas_publicacion REFERENCES salvabolsa.publicaciones(id),
    estado varchar(32) NOT NULL DEFAULT 'DISPONIBLE',
    CONSTRAINT ck_bolsas_estado CHECK (estado IN ('DISPONIBLE', 'RESERVADA', 'RETIRADA', 'EXPIRADA', 'DESPUBLICADA'))
);

CREATE TABLE salvabolsa.pedidos (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    numero varchar(30) NOT NULL CONSTRAINT uq_pedidos_numero UNIQUE,
    vecino_id uuid NOT NULL CONSTRAINT fk_pedidos_vecino REFERENCES salvabolsa.vecinos(id),
    comercio_id uuid NOT NULL CONSTRAINT fk_pedidos_comercio REFERENCES salvabolsa.comercios(id),
    politica_id uuid NOT NULL CONSTRAINT fk_pedidos_politica REFERENCES salvabolsa.politicas_negocio(id),
    estado varchar(32) NOT NULL DEFAULT 'EN_CARRITO',
    total_clp bigint NOT NULL,
    creado_at timestamptz NOT NULL DEFAULT now(),
    actualizado_at timestamptz NOT NULL DEFAULT now(),
    vence_retencion_at timestamptz NOT NULL,
    inicio_retiro_at timestamptz NOT NULL,
    limite_retiro_at timestamptz NOT NULL,
    cierre_at timestamptz NOT NULL,
    direccion_retiro_snapshot varchar(250) NOT NULL,
    aceptacion_version varchar(40),
    aceptacion_at timestamptz,
    CONSTRAINT ck_pedidos_estado CHECK (estado IN ('EN_CARRITO', 'CONFIRMADO', 'RETIRADO', 'NO_RETIRADO', 'ANULADO', 'CANCELADO_REEMBOLSO')),
    CONSTRAINT ck_pedidos_total CHECK (total_clp >= 0),
    CONSTRAINT ck_pedidos_inicio CHECK (inicio_retiro_at <= limite_retiro_at),
    CONSTRAINT ck_pedidos_limite CHECK (limite_retiro_at <= cierre_at)
);

CREATE TABLE salvabolsa.detalles_pedido (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    pedido_id uuid NOT NULL CONSTRAINT fk_detalles_pedido_pedido REFERENCES salvabolsa.pedidos(id),
    publicacion_id uuid NOT NULL CONSTRAINT fk_detalles_pedido_publicacion REFERENCES salvabolsa.publicaciones(id),
    precio_clp bigint NOT NULL,
    valor_minimo_clp bigint NOT NULL,
    agregado_at timestamptz NOT NULL DEFAULT now(),
    quitado_at timestamptz,
    CONSTRAINT ck_detalles_pedido_precio CHECK (precio_clp > 0),
    CONSTRAINT ck_detalles_pedido_valor CHECK (valor_minimo_clp > precio_clp)
);

CREATE TABLE salvabolsa.reservas (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    detalle_id uuid NOT NULL CONSTRAINT fk_reservas_detalle REFERENCES salvabolsa.detalles_pedido(id),
    bolsa_id uuid NOT NULL CONSTRAINT fk_reservas_bolsa REFERENCES salvabolsa.bolsas(id),
    estado varchar(32) NOT NULL DEFAULT 'RETENIDA',
    retenida_at timestamptz NOT NULL DEFAULT now(),
    vence_at timestamptz NOT NULL,
    cerrada_at timestamptz,
    CONSTRAINT ck_reservas_estado CHECK (estado IN ('RETENIDA', 'ADJUDICADA', 'RETIRADA', 'NO_RETIRADA', 'LIBERADA', 'VENCIDA')),
    CONSTRAINT ck_reservas_vence CHECK (vence_at >= retenida_at)
);

CREATE TABLE salvabolsa.pagos (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    pedido_id uuid NOT NULL CONSTRAINT fk_pagos_pedido REFERENCES salvabolsa.pedidos(id),
    proveedor varchar(40) NOT NULL,
    sesion_externa_id varchar(150),
    transaccion_externa_id varchar(150),
    idempotencia uuid NOT NULL CONSTRAINT uq_pagos_idempotencia UNIQUE,
    monto_clp bigint NOT NULL,
    estado varchar(32) NOT NULL DEFAULT 'CREADO',
    aplicado boolean NOT NULL DEFAULT false,
    creado_at timestamptz NOT NULL DEFAULT now(),
    vence_at timestamptz NOT NULL,
    aprobado_at timestamptz,
    CONSTRAINT ck_pagos_estado CHECK (estado IN ('CREADO', 'PENDIENTE', 'APROBADO', 'RECHAZADO', 'VENCIDO')),
    CONSTRAINT ck_pagos_monto CHECK (monto_clp > 0),
    CONSTRAINT ck_pagos_aplicado CHECK (NOT aplicado OR estado = 'APROBADO'),
    CONSTRAINT ck_pagos_aprobado CHECK (estado <> 'APROBADO' OR aprobado_at IS NOT NULL)
);

CREATE TABLE salvabolsa.credenciales_retiro (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    pedido_id uuid NOT NULL CONSTRAINT fk_credenciales_retiro_pedido REFERENCES salvabolsa.pedidos(id),
    comercio_id uuid NOT NULL CONSTRAINT fk_credenciales_retiro_comercio REFERENCES salvabolsa.comercios(id),
    jti uuid NOT NULL CONSTRAINT uq_credenciales_retiro_jti UNIQUE,
    codigo_hmac bytea NOT NULL,
    codigo_cifrado bytea NOT NULL,
    clave_version varchar(40) NOT NULL,
    emitida_at timestamptz NOT NULL DEFAULT now(),
    expira_at timestamptz NOT NULL,
    invalidada_at timestamptz,
    CONSTRAINT ck_credenciales_retiro_expira CHECK (expira_at > emitida_at)
);

CREATE TABLE salvabolsa.validaciones_retiro (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    comercio_id uuid NOT NULL CONSTRAINT fk_validaciones_retiro_comercio REFERENCES salvabolsa.comercios(id),
    credencial_id uuid CONSTRAINT fk_validaciones_retiro_credencial REFERENCES salvabolsa.credenciales_retiro(id),
    pedido_id uuid CONSTRAINT fk_validaciones_retiro_pedido REFERENCES salvabolsa.pedidos(id),
    metodo varchar(32) NOT NULL,
    resultado varchar(32) NOT NULL,
    motivo varchar(100),
    creada_at timestamptz NOT NULL DEFAULT now(),
    confirmada_at timestamptz,
    CONSTRAINT ck_validaciones_retiro_metodo CHECK (metodo IN ('QR', 'CODIGO_RESPALDO')),
    CONSTRAINT ck_validaciones_retiro_resultado CHECK (resultado IN ('VALIDA', 'RECHAZADA', 'CONFIRMADA')),
    CONSTRAINT ck_validaciones_retiro_confirmada CHECK ((resultado = 'CONFIRMADA') = (confirmada_at IS NOT NULL)),
    CONSTRAINT ck_validaciones_retiro_pedido CHECK (resultado = 'RECHAZADA' OR pedido_id IS NOT NULL)
);

CREATE TABLE salvabolsa.liquidaciones (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    pedido_id uuid NOT NULL CONSTRAINT fk_liquidaciones_pedido REFERENCES salvabolsa.pedidos(id) CONSTRAINT uq_liquidaciones_pedido UNIQUE,
    pago_id uuid NOT NULL CONSTRAINT fk_liquidaciones_pago REFERENCES salvabolsa.pagos(id) CONSTRAINT uq_liquidaciones_pago UNIQUE,
    tipo varchar(32) NOT NULL,
    total_clp bigint NOT NULL,
    comercio_clp bigint NOT NULL,
    vecino_clp bigint NOT NULL,
    reembolso_pct numeric(5,2) NOT NULL,
    creada_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_liquidaciones_tipo CHECK (tipo IN ('RETIRO', 'NO_RETIRO')),
    CONSTRAINT ck_liquidaciones_total CHECK (total_clp > 0),
    CONSTRAINT ck_liquidaciones_comercio CHECK (comercio_clp >= 0),
    CONSTRAINT ck_liquidaciones_vecino CHECK (vecino_clp >= 0),
    CONSTRAINT ck_liquidaciones_suma CHECK (comercio_clp + vecino_clp = total_clp),
    CONSTRAINT ck_liquidaciones_reembolso CHECK (reembolso_pct BETWEEN 0 AND 100),
    CONSTRAINT ck_liquidaciones_retiro CHECK (tipo <> 'RETIRO' OR vecino_clp = 0)
);

CREATE TABLE salvabolsa.reembolsos (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    pago_id uuid NOT NULL CONSTRAINT fk_reembolsos_pago REFERENCES salvabolsa.pagos(id) CONSTRAINT uq_reembolsos_pago UNIQUE,
    liquidacion_id uuid CONSTRAINT fk_reembolsos_liquidacion REFERENCES salvabolsa.liquidaciones(id) CONSTRAINT uq_reembolsos_liquidacion UNIQUE,
    monto_clp bigint NOT NULL,
    motivo varchar(32) NOT NULL,
    estado varchar(32) NOT NULL DEFAULT 'PENDIENTE',
    idempotencia uuid NOT NULL CONSTRAINT uq_reembolsos_idempotencia UNIQUE,
    creado_at timestamptz NOT NULL DEFAULT now(),
    confirmado_at timestamptz,
    CONSTRAINT ck_reembolsos_monto CHECK (monto_clp > 0),
    CONSTRAINT ck_reembolsos_motivo CHECK (motivo IN ('PAGO_TARDIO', 'NO_RETIRO', 'COBRO_DUPLICADO')),
    CONSTRAINT ck_reembolsos_estado CHECK (estado IN ('PENDIENTE', 'ENVIADO', 'REINTENTANDO', 'CONFIRMADO', 'FALLIDO')),
    CONSTRAINT ck_reembolsos_liquidacion CHECK ((motivo = 'NO_RETIRO') = (liquidacion_id IS NOT NULL)),
    CONSTRAINT ck_reembolsos_confirmado CHECK (estado <> 'CONFIRMADO' OR confirmado_at IS NOT NULL)
);

CREATE TABLE salvabolsa.cuentas_abono (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    comercio_id uuid NOT NULL CONSTRAINT fk_cuentas_abono_comercio REFERENCES salvabolsa.comercios(id),
    datos_cifrados bytea NOT NULL,
    clave_version varchar(40) NOT NULL,
    ultimos_4 char(4) NOT NULL,
    creada_at timestamptz NOT NULL DEFAULT now(),
    desactivada_at timestamptz,
    CONSTRAINT ck_cuentas_abono_ultimos_4 CHECK (ultimos_4 ~ '^[0-9]{4}$')
);

CREATE TABLE salvabolsa.transferencias (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    comercio_id uuid NOT NULL CONSTRAINT fk_transferencias_comercio REFERENCES salvabolsa.comercios(id),
    cuenta_abono_id uuid NOT NULL CONSTRAINT fk_transferencias_cuenta_abono REFERENCES salvabolsa.cuentas_abono(id),
    monto_clp bigint NOT NULL,
    estado varchar(32) NOT NULL DEFAULT 'EN_TRANSFERENCIA',
    idempotencia uuid NOT NULL CONSTRAINT uq_transferencias_idempotencia UNIQUE,
    solicitada_at timestamptz NOT NULL DEFAULT now(),
    confirmada_at timestamptz,
    CONSTRAINT ck_transferencias_monto CHECK (monto_clp > 0),
    CONSTRAINT ck_transferencias_estado CHECK (estado IN ('EN_TRANSFERENCIA', 'TRANSFERIDO', 'FALLIDO_REVERTIDO')),
    CONSTRAINT ck_transferencias_confirmada CHECK (estado <> 'TRANSFERIDO' OR confirmada_at IS NOT NULL)
);

CREATE TABLE salvabolsa.movimientos_financieros (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    comercio_id uuid NOT NULL CONSTRAINT fk_movimientos_financieros_comercio REFERENCES salvabolsa.comercios(id),
    pago_id uuid CONSTRAINT fk_movimientos_financieros_pago REFERENCES salvabolsa.pagos(id),
    liquidacion_id uuid CONSTRAINT fk_movimientos_financieros_liquidacion REFERENCES salvabolsa.liquidaciones(id),
    reembolso_id uuid CONSTRAINT fk_movimientos_financieros_reembolso REFERENCES salvabolsa.reembolsos(id),
    transferencia_id uuid CONSTRAINT fk_movimientos_financieros_transferencia REFERENCES salvabolsa.transferencias(id),
    monto_clp bigint NOT NULL,
    origen varchar(32) NOT NULL,
    destino varchar(32) NOT NULL,
    idempotencia uuid NOT NULL CONSTRAINT uq_movimientos_financieros_idempotencia UNIQUE,
    creado_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_movimientos_financieros_monto CHECK (monto_clp > 0),
    CONSTRAINT ck_movimientos_financieros_origen CHECK (origen IN ('EXTERNO', 'EN_CUSTODIA', 'DISPONIBLE', 'EN_TRANSFERENCIA', 'TRANSFERIDO', 'REEMBOLSADO')),
    CONSTRAINT ck_movimientos_financieros_destino CHECK (destino IN ('EXTERNO', 'EN_CUSTODIA', 'DISPONIBLE', 'EN_TRANSFERENCIA', 'TRANSFERIDO', 'REEMBOLSADO')),
    CONSTRAINT ck_movimientos_financieros_distintos CHECK (origen <> destino),
    CONSTRAINT ck_movimientos_financieros_referencia CHECK (num_nonnulls(pago_id, liquidacion_id, reembolso_id, transferencia_id) >= 1)
);

CREATE TABLE salvabolsa.operaciones_pasarela (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tipo varchar(32) NOT NULL,
    pago_id uuid CONSTRAINT fk_operaciones_pasarela_pago REFERENCES salvabolsa.pagos(id) CONSTRAINT uq_operaciones_pasarela_pago UNIQUE,
    reembolso_id uuid CONSTRAINT fk_operaciones_pasarela_reembolso REFERENCES salvabolsa.reembolsos(id) CONSTRAINT uq_operaciones_pasarela_reembolso UNIQUE,
    transferencia_id uuid CONSTRAINT fk_operaciones_pasarela_transferencia REFERENCES salvabolsa.transferencias(id) CONSTRAINT uq_operaciones_pasarela_transferencia UNIQUE,
    idempotencia uuid NOT NULL CONSTRAINT uq_operaciones_pasarela_idempotencia UNIQUE,
    proveedor varchar(40) NOT NULL,
    referencia_externa varchar(150),
    estado varchar(32) NOT NULL DEFAULT 'PENDIENTE',
    creada_at timestamptz NOT NULL DEFAULT now(),
    proximo_intento_at timestamptz,
    reintentar_hasta timestamptz NOT NULL,
    CONSTRAINT ck_operaciones_pasarela_tipo CHECK (tipo IN ('PAGO', 'REEMBOLSO', 'TRANSFERENCIA')),
    CONSTRAINT ck_operaciones_pasarela_estado CHECK (estado IN ('PENDIENTE', 'ENVIADA', 'REINTENTANDO', 'CONFIRMADA', 'FALLIDA')),
    CONSTRAINT ck_operaciones_pasarela_referencia CHECK (
        (tipo = 'PAGO' AND pago_id IS NOT NULL AND reembolso_id IS NULL AND transferencia_id IS NULL)
        OR (tipo = 'REEMBOLSO' AND pago_id IS NULL AND reembolso_id IS NOT NULL AND transferencia_id IS NULL)
        OR (tipo = 'TRANSFERENCIA' AND pago_id IS NULL AND reembolso_id IS NULL AND transferencia_id IS NOT NULL)
    )
);

CREATE TABLE salvabolsa.intentos_pasarela (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    operacion_id uuid NOT NULL CONSTRAINT fk_intentos_pasarela_operacion REFERENCES salvabolsa.operaciones_pasarela(id),
    numero integer NOT NULL,
    iniciado_at timestamptz NOT NULL,
    terminado_at timestamptz,
    resultado varchar(32) NOT NULL DEFAULT 'EN_CURSO',
    codigo_respuesta varchar(40),
    error text,
    CONSTRAINT ck_intentos_pasarela_numero CHECK (numero >= 1),
    CONSTRAINT ck_intentos_pasarela_resultado CHECK (resultado IN ('EN_CURSO', 'ACEPTADA', 'RECHAZADA', 'SIN_RESPUESTA')),
    CONSTRAINT uq_intentos_pasarela_operacion_numero UNIQUE (operacion_id, numero)
);

CREATE TABLE salvabolsa.eventos_pasarela (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    operacion_id uuid CONSTRAINT fk_eventos_pasarela_operacion REFERENCES salvabolsa.operaciones_pasarela(id),
    proveedor varchar(40) NOT NULL,
    evento_externo_id varchar(150) NOT NULL,
    referencia_externa varchar(150) NOT NULL,
    tipo varchar(60) NOT NULL,
    firma_verificada boolean NOT NULL,
    payload_minimizado jsonb NOT NULL,
    recibido_at timestamptz NOT NULL DEFAULT now(),
    procesado_at timestamptz,
    estado varchar(32) NOT NULL DEFAULT 'RECIBIDO',
    error text,
    CONSTRAINT ck_eventos_pasarela_estado CHECK (estado IN ('RECIBIDO', 'PROCESADO', 'IGNORADO', 'FALLIDO')),
    CONSTRAINT uq_eventos_pasarela_proveedor_evento UNIQUE (proveedor, evento_externo_id)
);

CREATE TABLE salvabolsa.notificaciones (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    usuario_id uuid NOT NULL CONSTRAINT fk_notificaciones_usuario REFERENCES salvabolsa.usuarios(id),
    pedido_id uuid CONSTRAINT fk_notificaciones_pedido REFERENCES salvabolsa.pedidos(id),
    transferencia_id uuid CONSTRAINT fk_notificaciones_transferencia REFERENCES salvabolsa.transferencias(id),
    tipo varchar(50) NOT NULL,
    deduplicacion varchar(200) NOT NULL CONSTRAINT uq_notificaciones_deduplicacion UNIQUE,
    programada_at timestamptz NOT NULL,
    estado varchar(32) NOT NULL DEFAULT 'PENDIENTE',
    CONSTRAINT ck_notificaciones_estado CHECK (estado IN ('PENDIENTE', 'ENVIADA', 'FALLIDA', 'CANCELADA'))
);

CREATE TABLE salvabolsa.envios_notificacion (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    notificacion_id uuid NOT NULL CONSTRAINT fk_envios_notificacion_notificacion REFERENCES salvabolsa.notificaciones(id),
    dispositivo_id uuid CONSTRAINT fk_envios_notificacion_dispositivo REFERENCES salvabolsa.dispositivos_push(id),
    canal varchar(32) NOT NULL,
    destino_cifrado bytea NOT NULL,
    intento integer NOT NULL DEFAULT 1,
    estado varchar(32) NOT NULL DEFAULT 'PENDIENTE',
    creado_at timestamptz NOT NULL DEFAULT now(),
    enviado_at timestamptz,
    error text,
    CONSTRAINT ck_envios_notificacion_canal CHECK (canal IN ('PUSH', 'EMAIL', 'SMS')),
    CONSTRAINT ck_envios_notificacion_estado CHECK (estado IN ('PENDIENTE', 'ENVIADO', 'FALLIDO')),
    CONSTRAINT ck_envios_notificacion_intento CHECK (intento >= 1)
);

-- Los índices parciales no sustituyen los índices completos de claves foráneas.
CREATE INDEX ix_sesiones_usuario ON salvabolsa.sesiones (usuario_id);
CREATE INDEX ix_tokens_cuenta_usuario ON salvabolsa.tokens_cuenta (usuario_id);
CREATE INDEX ix_consentimientos_usuario ON salvabolsa.consentimientos (usuario_id);
CREATE INDEX ix_solicitudes_privacidad_usuario ON salvabolsa.solicitudes_privacidad (usuario_id);
CREATE INDEX ix_auditoria_actor_usuario ON salvabolsa.auditoria (actor_usuario_id);
CREATE INDEX ix_auditoria_entidad ON salvabolsa.auditoria (entidad, entidad_id, creado_at);
CREATE INDEX ix_vecinos_recordatorio ON salvabolsa.vecinos (recordatorio_id);
CREATE INDEX ix_dispositivos_push_usuario ON salvabolsa.dispositivos_push (usuario_id);
CREATE INDEX ix_politicas_negocio_vigente ON salvabolsa.politicas_negocio (vigente_desde DESC);
CREATE INDEX ix_plantillas_bolsa_comercio ON salvabolsa.plantillas_bolsa (comercio_id);
CREATE INDEX ix_plantillas_bolsa_categoria ON salvabolsa.plantillas_bolsa (categoria_id);
CREATE INDEX ix_publicaciones_comercio_creada ON salvabolsa.publicaciones (comercio_id, creada_at DESC);
CREATE INDEX ix_publicaciones_plantilla ON salvabolsa.publicaciones (plantilla_id);
CREATE INDEX ix_publicaciones_categoria ON salvabolsa.publicaciones (categoria_id);
CREATE INDEX ix_publicaciones_politica ON salvabolsa.publicaciones (politica_id);
CREATE INDEX ix_publicaciones_fin ON salvabolsa.publicaciones (fin_at);
CREATE INDEX ix_bolsas_publicacion_estado ON salvabolsa.bolsas (publicacion_id, estado, id);
CREATE INDEX ix_pedidos_vecino_creado ON salvabolsa.pedidos (vecino_id, creado_at DESC);
CREATE INDEX ix_pedidos_comercio_estado ON salvabolsa.pedidos (comercio_id, estado);
CREATE INDEX ix_pedidos_politica ON salvabolsa.pedidos (politica_id);
CREATE UNIQUE INDEX ux_pedidos_carrito ON salvabolsa.pedidos (vecino_id, comercio_id) WHERE estado = 'EN_CARRITO';
CREATE INDEX ix_pedidos_retencion ON salvabolsa.pedidos (vence_retencion_at) WHERE estado = 'EN_CARRITO';
CREATE INDEX ix_pedidos_cierre ON salvabolsa.pedidos (cierre_at) WHERE estado = 'CONFIRMADO';
CREATE INDEX ix_detalles_pedido_pedido ON salvabolsa.detalles_pedido (pedido_id);
CREATE INDEX ix_detalles_pedido_publicacion ON salvabolsa.detalles_pedido (publicacion_id);
CREATE INDEX ix_reservas_detalle ON salvabolsa.reservas (detalle_id);
CREATE INDEX ix_reservas_bolsa ON salvabolsa.reservas (bolsa_id);
CREATE UNIQUE INDEX ux_reservas_bolsa_activa ON salvabolsa.reservas (bolsa_id) WHERE estado IN ('RETENIDA', 'ADJUDICADA');
CREATE UNIQUE INDEX ux_reservas_detalle_activa ON salvabolsa.reservas (detalle_id) WHERE estado IN ('RETENIDA', 'ADJUDICADA');
CREATE INDEX ix_pagos_pedido ON salvabolsa.pagos (pedido_id);
CREATE UNIQUE INDEX ux_pagos_pedido_aplicado ON salvabolsa.pagos (pedido_id) WHERE aplicado;
CREATE UNIQUE INDEX ux_pagos_sesion_externa ON salvabolsa.pagos (proveedor, sesion_externa_id) WHERE sesion_externa_id IS NOT NULL;
CREATE UNIQUE INDEX ux_pagos_transaccion_externa ON salvabolsa.pagos (proveedor, transaccion_externa_id) WHERE transaccion_externa_id IS NOT NULL;
CREATE INDEX ix_credenciales_retiro_pedido ON salvabolsa.credenciales_retiro (pedido_id);
CREATE INDEX ix_credenciales_retiro_comercio ON salvabolsa.credenciales_retiro (comercio_id);
CREATE UNIQUE INDEX ux_credenciales_retiro_pedido_activa ON salvabolsa.credenciales_retiro (pedido_id) WHERE invalidada_at IS NULL;
CREATE UNIQUE INDEX ux_credenciales_retiro_codigo_activo ON salvabolsa.credenciales_retiro (comercio_id, codigo_hmac) WHERE invalidada_at IS NULL;
CREATE INDEX ix_validaciones_retiro_comercio_creada ON salvabolsa.validaciones_retiro (comercio_id, creada_at);
CREATE INDEX ix_validaciones_retiro_credencial ON salvabolsa.validaciones_retiro (credencial_id);
CREATE INDEX ix_validaciones_retiro_pedido ON salvabolsa.validaciones_retiro (pedido_id);
CREATE UNIQUE INDEX ux_validaciones_retiro_confirmada ON salvabolsa.validaciones_retiro (pedido_id) WHERE resultado = 'CONFIRMADA';
CREATE INDEX ix_cuentas_abono_comercio ON salvabolsa.cuentas_abono (comercio_id);
CREATE UNIQUE INDEX ux_cuentas_abono_activa ON salvabolsa.cuentas_abono (comercio_id) WHERE desactivada_at IS NULL;
CREATE INDEX ix_transferencias_comercio ON salvabolsa.transferencias (comercio_id);
CREATE INDEX ix_transferencias_cuenta_abono ON salvabolsa.transferencias (cuenta_abono_id);
CREATE UNIQUE INDEX ux_transferencias_en_curso ON salvabolsa.transferencias (comercio_id) WHERE estado = 'EN_TRANSFERENCIA';
CREATE INDEX ix_movimientos_financieros_comercio_creado ON salvabolsa.movimientos_financieros (comercio_id, creado_at);
CREATE INDEX ix_movimientos_financieros_pago ON salvabolsa.movimientos_financieros (pago_id);
CREATE INDEX ix_movimientos_financieros_liquidacion ON salvabolsa.movimientos_financieros (liquidacion_id);
CREATE INDEX ix_movimientos_financieros_reembolso ON salvabolsa.movimientos_financieros (reembolso_id);
CREATE INDEX ix_movimientos_financieros_transferencia ON salvabolsa.movimientos_financieros (transferencia_id);
CREATE INDEX ix_operaciones_pasarela_proximo_intento ON salvabolsa.operaciones_pasarela (proximo_intento_at) WHERE estado IN ('PENDIENTE', 'REINTENTANDO');
CREATE INDEX ix_eventos_pasarela_operacion ON salvabolsa.eventos_pasarela (operacion_id);
CREATE INDEX ix_notificaciones_usuario ON salvabolsa.notificaciones (usuario_id);
CREATE INDEX ix_notificaciones_pedido ON salvabolsa.notificaciones (pedido_id);
CREATE INDEX ix_notificaciones_transferencia ON salvabolsa.notificaciones (transferencia_id);
CREATE INDEX ix_notificaciones_programada ON salvabolsa.notificaciones (programada_at) WHERE estado = 'PENDIENTE';
CREATE INDEX ix_envios_notificacion_notificacion ON salvabolsa.envios_notificacion (notificacion_id);
CREATE INDEX ix_envios_notificacion_dispositivo ON salvabolsa.envios_notificacion (dispositivo_id);

CREATE FUNCTION salvabolsa.rechazar_cambio() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'La tabla %.% es inmutable', TG_TABLE_SCHEMA, TG_TABLE_NAME
        USING ERRCODE = '55000';
END;
$$;

CREATE TRIGGER rechazar_cambio BEFORE UPDATE OR DELETE ON salvabolsa.auditoria
FOR EACH ROW EXECUTE FUNCTION salvabolsa.rechazar_cambio();
CREATE TRIGGER rechazar_cambio BEFORE UPDATE OR DELETE ON salvabolsa.politicas_negocio
FOR EACH ROW EXECUTE FUNCTION salvabolsa.rechazar_cambio();
CREATE TRIGGER rechazar_cambio BEFORE UPDATE OR DELETE ON salvabolsa.movimientos_financieros
FOR EACH ROW EXECUTE FUNCTION salvabolsa.rechazar_cambio();

INSERT INTO salvabolsa.categorias (nombre) VALUES
    ('Lácteos'), ('Panadería y pastelería'), ('Abarrotes'), ('Fiambrería'), ('Frutas y verduras');
INSERT INTO salvabolsa.opciones_recordatorio (minutos) VALUES (15), (30), (60);
INSERT INTO salvabolsa.politicas_negocio (vigente_desde, regla_credencial_comercial)
VALUES ('2026-01-01 00:00-03', '^[0-9]{4,10}$');

COMMIT;
