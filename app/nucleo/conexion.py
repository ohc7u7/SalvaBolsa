import psycopg
from psycopg.rows import dict_row


def conexion():
    return psycopg.connect(row_factory=dict_row)


def lectura_consistente():
    return psycopg.connect(row_factory=dict_row, options=r"-c default_transaction_isolation=repeatable\ read")
