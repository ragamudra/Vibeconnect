import sqlite3
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


def sqlite_path(url: str) -> Path:
    """The file behind a sqlite:/// URL. A relative path is tried from the working directory, then from
    the folder that holds the ``app`` package (where the publish bundle puts the snapshot)."""
    raw = url.split(":///", 1)[1].split("?", 1)[0]
    path = Path(raw)
    if not path.is_absolute() and not path.exists():
        alt = Path(__file__).resolve().parents[1] / raw
        if alt.exists():
            return alt
    return path


def make_read_only_engine(url: str):
    """Published site: the snapshot is opened read-only and immutable (no journal, no WAL, no locks);
    any write fails at the SQLite level, whatever the code above it does."""
    path = sqlite_path(url).resolve()
    if not path.exists():
        raise RuntimeError(f"Read-only database not found: {path.name}")
    uri = f"file:{path}?mode=ro&immutable=1"
    return create_engine("sqlite://", creator=lambda: sqlite3.connect(uri, uri=True, check_same_thread=False))


def make_engine(url: str, read_only: bool = False):
    if read_only:
        if not url.startswith("sqlite"):
            raise RuntimeError("READ_ONLY needs a SQLite snapshot")
        return make_read_only_engine(url)
    kwargs = {}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    engine = create_engine(url, **kwargs)
    if url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _fk_on(dbapi_conn, _):  # enforce foreign keys in SQLite
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()
    return engine


engine = make_engine(get_settings().database_url, read_only=get_settings().read_only)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def add_missing_columns(engine) -> list[str]:
    """Tiny additive migration for SQLite dev databases: adds columns that exist
    on models but not in the table. (Use Alembic once on Postgres.)"""
    from sqlalchemy import inspect, text

    added = []
    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            existing = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in existing:
                    continue
                ddl_type = col.type.compile(dialect=engine.dialect)
                default = ""
                if col.default is not None and getattr(col.default, "is_scalar", False):
                    v = col.default.arg
                    default = f" DEFAULT {int(v) if isinstance(v, bool) else repr(v) if isinstance(v, str) else v}"
                conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {ddl_type}{default}'))
                added.append(f"{table.name}.{col.name}")
    return added
