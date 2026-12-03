from zoneinfo import ZoneInfo

from psycopg.rows import dict_row

SANTIAGO = ZoneInfo("America/Santiago")


def ahora(conn):
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute("SELECT clock_timestamp() AS instante")
        return cursor.fetchone()["instante"].astimezone(SANTIAGO)
