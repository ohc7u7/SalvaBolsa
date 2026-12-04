BEGIN;

CREATE SEQUENCE salvabolsa.pedidos_numero_seq;
-- Evita reutilizar sufijos de pedidos anteriores a esta migración.
SELECT setval('salvabolsa.pedidos_numero_seq',
              GREATEST(COALESCE(MAX(substring(numero FROM '^P-[0-9]{8}-([0-9]+)$')::bigint), 0) + 1, 1),
              false)
FROM salvabolsa.pedidos;

COMMIT;
