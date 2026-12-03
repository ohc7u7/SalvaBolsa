BEGIN;
LOCK TABLE salvabolsa.plantillas_bolsa IN ACCESS EXCLUSIVE MODE;

-- No atribuir fechas inventadas a plantillas históricas.
DO $$
BEGIN
    IF EXISTS (SELECT FROM salvabolsa.plantillas_bolsa) THEN
        RAISE EXCEPTION 'Hay plantillas previas: acordar la recuperación de sus fechas antes de migrar';
    END IF;
END;
$$;

ALTER TABLE salvabolsa.plantillas_bolsa
    ADD COLUMN creada_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    ADD COLUMN actualizada_at timestamptz NOT NULL DEFAULT statement_timestamp();

CREATE FUNCTION salvabolsa.fijar_fechas_plantilla() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.creada_at := OLD.creada_at;
    NEW.actualizada_at := OLD.actualizada_at;
    IF NEW IS DISTINCT FROM OLD THEN
        NEW.actualizada_at := statement_timestamp();
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER fechas_plantilla BEFORE UPDATE ON salvabolsa.plantillas_bolsa
FOR EACH ROW EXECUTE FUNCTION salvabolsa.fijar_fechas_plantilla();
COMMIT;
