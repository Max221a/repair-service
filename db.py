import os
from contextlib import contextmanager

import mysql.connector
from dotenv import load_dotenv

load_dotenv()


@contextmanager
def transaction():
    connection = mysql.connector.connect(
        host=os.environ["DB_HOST"], port=int(os.environ["DB_PORT"]),
        database=os.environ["MYSQL_DATABASE"], user=os.environ["MYSQL_USER"],
        password=os.environ["MYSQL_PASSWORD"], charset="utf8mb4",
        connection_timeout=5,
    )
    try:
        with connection.cursor(dictionary=True, buffered=True) as cursor:
            yield cursor
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def rows(cursor, sql, args=()):
    cursor.execute(sql, args)
    return cursor.fetchall()


def one(cursor, sql, args=()):
    cursor.execute(sql, args)
    return cursor.fetchone()

