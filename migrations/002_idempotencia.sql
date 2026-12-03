BEGIN;

CREATE TABLE salvabolsa.idempotencia (
    usuario_id uuid NOT NULL CONSTRAINT fk_idempotencia_usuario REFERENCES salvabolsa.usuarios(id),
    operacion varchar(60) NOT NULL,
    clave uuid NOT NULL,
    cuerpo_hash bytea NOT NULL,
    estado_http smallint NULL,
    respuesta jsonb NULL,
    creada_at timestamptz NOT NULL DEFAULT now(),
    expira_at timestamptz NOT NULL DEFAULT now() + interval '24 hours',
    PRIMARY KEY (usuario_id, operacion, clave),
    CONSTRAINT ck_idempotencia_expira CHECK (expira_at > creada_at)
);

CREATE INDEX ix_idempotencia_expira_at ON salvabolsa.idempotencia (expira_at);

COMMIT;
