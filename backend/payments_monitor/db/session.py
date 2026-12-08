from pathlib import Path

from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import URL
from sqlalchemy.orm import sessionmaker

from .models import Base, Report


class Database:
    def __init__(self, data_dir: Path) -> None:
        self.engine = create_engine(URL.create("sqlite", database=str(data_dir / "reports.sqlite3")))
        event.listen(self.engine, "connect", self.configure_sqlite)
        self.sessions = sessionmaker(bind=self.engine, expire_on_commit=False)

    @staticmethod
    def configure_sqlite(connection, _record) -> None:
        cursor = connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys = ON")
            cursor.execute("PRAGMA busy_timeout = 5000")
            cursor.execute("PRAGMA journal_mode = WAL")
        finally:
            cursor.close()

    def initialize(self, data_dir: Path) -> None:
        data_dir.mkdir(parents=True, exist_ok=True)
        Base.metadata.create_all(self.engine)
        with self.engine.begin() as connection:
            columns = {column["name"] for column in inspect(connection).get_columns(Report.__tablename__)}
            if "published_period" not in columns:
                connection.exec_driver_sql("ALTER TABLE report_versions ADD COLUMN published_period VARCHAR")
