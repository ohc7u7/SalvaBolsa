import psycopg
from psycopg.rows import dict_row


ESQUEMA = "-c search_path=salvabolsa,public"


def conexion():
    return psycopg.connect(row_factory=dict_row, options=ESQUEMA)


def lectura_consistente():
    return psycopg.connect(row_factory=dict_row, options=ESQUEMA + r" -c default_transaction_isolation=repeatable\ read")
