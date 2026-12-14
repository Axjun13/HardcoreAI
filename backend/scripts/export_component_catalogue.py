"""Export the component catalogue (components + pins) to data/component_catalogue.json.

Run from backend/ with DATABASE_URL pointing at the development Postgres. The
desktop app seeds its local SQLite database from this file on first start.
Only catalogue rows are exported — never projects or user data.
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlmodel import Session, select  # noqa: E402

from core.config import IS_SQLITE  # noqa: E402
from db.models import Component, PinRow  # noqa: E402
from db.session import engine  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "data" / "component_catalogue.json"


def _plain(value):
    return value.isoformat() if isinstance(value, (date, datetime)) else value


def main() -> int:
    if IS_SQLITE:
        print("DATABASE_URL is not set: nothing to export from.", file=sys.stderr)
        return 1
    with Session(engine) as session:
        comps = session.exec(select(Component).order_by(Component.id)).all()
        pins = session.exec(select(PinRow).order_by(PinRow.id)).all()
    data = {
        "components": [{k: _plain(v) for k, v in c.model_dump().items()} for c in comps],
        "pins": [{k: _plain(v) for k, v in p.model_dump().items()} for p in pins],
    }
    OUT.write_text(json.dumps(data, indent=1), encoding="utf-8")
    print(f"{len(comps)} components, {len(pins)} pins -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
