"""Local SQLite database: create, upgrade and seed it at startup.

Upgrades are additive: tables that are missing are created, and columns a newer
version added to a model are appended with ``ALTER TABLE ... ADD COLUMN``. Rows
are never dropped, so installing a new version keeps every project.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path

from sqlalchemy import inspect, text
from sqlmodel import Session, SQLModel, select

from core.paths import BUNDLED_DATA_DIR, seed_data_dir
from db import models  # noqa: F401  (registers every table on SQLModel.metadata)
from db.session import engine

logger = logging.getLogger(__name__)

CATALOGUE_PATH = BUNDLED_DATA_DIR / "component_catalogue.json"


def _add_missing_columns() -> list[str]:
    added: list[str] = []
    insp = inspect(engine)
    with engine.begin() as conn:
        for table in SQLModel.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for column in table.columns:
                if column.name in have or column.primary_key:
                    continue
                ddl_type = column.type.compile(dialect=engine.dialect)
                default = ""
                if not column.nullable:
                    # SQLite needs a default to add a NOT NULL column to existing rows.
                    default = " DEFAULT 0" if ddl_type in {"INTEGER", "BOOLEAN", "FLOAT"} else " DEFAULT ''"
                null = "" if column.nullable else " NOT NULL"
                conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {ddl_type}{null}{default}'))
                added.append(f"{table.name}.{column.name}")
    return added


def _parse_dt(value):
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return value


def seed_catalogue(path: Path = CATALOGUE_PATH) -> int:
    """Load the bundled component catalogue into an empty components table."""
    if not path.exists():
        logger.warning("Component catalogue %s is missing; the parts list will be empty.", path)
        return 0
    with Session(engine) as session:
        if session.exec(select(models.Component).limit(1)).first() is not None:
            return 0
        data = json.loads(path.read_text(encoding="utf-8"))
        for row in data.get("components", []):
            row = {k: _parse_dt(v) if k.endswith("_at") else v for k, v in row.items()}
            session.add(models.Component(**row))
        session.flush()
        for row in data.get("pins", []):
            row = {k: _parse_dt(v) if k.endswith("_at") else v for k, v in row.items()}
            session.add(models.PinRow(**row))
        session.commit()
        return len(data.get("components", []))


def init_local_database() -> None:
    copied = seed_data_dir()
    if copied:
        logger.info("Copied bundled data into the user data folder: %s", ", ".join(copied))
    SQLModel.metadata.create_all(engine)
    added = _add_missing_columns()
    if added:
        logger.info("Database upgraded, added columns: %s", ", ".join(added))
    seeded = seed_catalogue()
    if seeded:
        logger.info("Seeded %d catalogue components", seeded)
