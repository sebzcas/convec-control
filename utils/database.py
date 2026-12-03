import abc
import typing
import os
import psycopg2
import pymysql
import sqlite3


class BaseDB(abc.ABC):
    def __init__(self, host: str, port: int, username: str, password: str, database: str, charset: str = "utf8"):
        self._host = host
        self._port = port
        self._username = username
        self._password = password
        self._database = database
        self._charset = charset

    @abc.abstractmethod
    def _connect(self) -> typing.Any:
        ...

    def select(self, sql: str, *args, keys: list | tuple = None, **kwargs) -> tuple:
        db = self._connect()
        cursor = db.cursor()
        cursor.execute(sql.rstrip(';') + ';', *args, **kwargs)
        results = cursor.fetchall()
        cursor.close()
        db.close()
        if keys is None:
            return results
        return tuple([dict(zip(keys, result)) for result in results])

    def get_columns(self, schema: str, table: str) -> tuple:
        return self.select(
            sql=f"SELECT column_name, data_type, character_maximum_length FROM information_schema.columns"
                f" WHERE table_schema = '{schema}' AND table_name = '{table}';",
            keys=("name", "type", "max_len"))

    def get_constraints(self, schema: str, table: str) -> tuple:
        return self.select(
            sql=f"SELECT column_name, constraint_name, * FROM information_schema.key_column_usage"
                f" WHERE table_schema = '{schema}' AND table_name = '{table}';",
            keys=("name", "constraint"))

    def execute(self, sql: str, *args, **kwargs):
        db = self._connect()
        try:
            cursor = db.cursor()
            cursor.execute(sql.rstrip(';') + ';', *args, **kwargs)
            db.commit()
            # print('executed sql "%s" for database %s' % (sql, self._database))
        except Exception as e:
            db.rollback()
            raise e
        finally:
            db.close()
        return self

    @property
    def auth(self) -> dict:
        return {
            "host": self._host, "port": self._port, "username": self._username, "password": self._password,
            "database": self._database, "charset": self._charset}


class PostGreDB(BaseDB):
    def __init__(
            self, host: str, port: int, username: str, password: str,
            database: str, charset: str = "utf8", check_version: bool = False):
        BaseDB.__init__(self, host, port, username, password, database, charset)
        if check_version:
            db = self._connect()
            cursor = db.cursor()
            cursor.execute("SELECT VERSION()")
            # print("connected to postgresql database \'%s\' with version %s" % (self._database, cursor.fetchone()))
            db.close()

    def _connect(self):
        return psycopg2.connect(
            host=self._host, port=self._port, user=self._username, password=self._password, database=self._database)

    @staticmethod
    def dsn_to_auth(s: str) -> dict:
        _psycopg = getattr(psycopg2, "_psycopg")
        cfg = _psycopg.parse_dsn(s)
        return {
            "host": cfg.get("host"), "port": cfg.get("port", 5432),
            "username": cfg.get("user"), "password": cfg.get("password"), "database": cfg.get("dbname")}

    @staticmethod
    def from_dsn(s: str, **kwargs) -> "PostGreDB":
        return PostGreDB(**PostGreDB.dsn_to_auth(s), **kwargs)


class MysqlDB(BaseDB):
    def __init__(
            self, host: str, port: int, username: str, password: str,
            database: str, charset: str = "utf8", check_version: bool = False):
        BaseDB.__init__(self, host, port, username, password, database, charset)
        if check_version:
            db = self._connect()
            cursor = db.cursor()
            cursor.execute("SELECT VERSION()")
            # print("connected to mysql database \'%s\' with version %s" % (self._database, cursor.fetchone()))
            db.close()

    def _connect(self):
        return pymysql.connect(
            host=self._host, port=self._port, user=self._username, password=self._password, db=self._database)

    def get_columns(self, table: str, schema: str = "mysql") -> tuple:
        return super().get_columns(schema, table)


class SqliteDB(BaseDB):
    def __init__(self, database: str | os.PathLike[str], check_version: bool = False):
        BaseDB.__init__(self, "", -1, "", "", database)
        if check_version:
            db = self._connect()
            cursor = db.cursor()
            cursor.execute("SELECT sqlite_version();")
            # print(f"connected to sqlite3 database '{self._database}' with version {cursor.fetchone()}')
            db.close()

    def _connect(self):
        if not os.path.isfile(self._database):
            raise FileNotFoundError(f'no database "{self._database}" found')
        return sqlite3.connect(database=self._database)

    def executescript(self, sql: str, *args, **kwargs) -> "SqliteDB":
        db = self._connect()
        try:
            cursor = db.cursor()
            cursor.executescript(sql, *args, **kwargs)
            db.commit()
        except Exception as e:
            db.rollback()
            raise e
        finally:
            db.close()
        return self

    def delete_all(self, table: str):
        return self.executescript(f"DELETE FROM {table}; VACUUM;")
