r"""Where HardcoreAI keeps its writable data.

``HARDCOREAI_DATA_DIR`` chooses the folder; the installed app sets it to
``%LOCALAPPDATA%\HardcoreAI\data`` because the install folder is read-only.
Without it, development keeps using ``backend/data``.

Files shipped with the app (the board cache, library registry, SVD cache, built
knowledge packs) live in ``backend/data`` of the install. ``seed_data_dir``
copies any that are missing into the user's folder on first run, and never
overwrites a file the user already has.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
BUNDLED_DATA_DIR = BACKEND_DIR / "data"
DATA_DIR = Path(os.environ.get("HARDCOREAI_DATA_DIR") or BUNDLED_DATA_DIR).expanduser()

# Read-mostly files and folders that ship with the app.
SEED_ITEMS = ("boards_cache.json", "libraries.json", "stm32_mcu_metadata.json", "svd_cache", "packs", "models")

# The embedding model cache. fastembed's own default is the system temp folder,
# which is cleared from time to time; the shipped model is seeded here so search
# works offline from the first run.
os.environ.setdefault("FASTEMBED_CACHE_PATH", str(DATA_DIR / "models"))


def seed_data_dir() -> list[str]:
    """Copy bundled seed files into DATA_DIR when they are missing. Returns what was copied."""
    copied: list[str] = []
    if DATA_DIR.resolve() == BUNDLED_DATA_DIR.resolve():
        return copied
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for name in SEED_ITEMS:
        src, dst = BUNDLED_DATA_DIR / name, DATA_DIR / name
        if not src.exists() or dst.exists():
            continue
        if src.is_dir():
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
        copied.append(name)
    return copied


# Seed on first import: modules such as the board registry read these files at
# import time, before the app's startup hook runs. This module is imported
# before any of them.
try:
    seed_data_dir()
except OSError as _exc:  # pragma: no cover - reported, the app can still start
    print(f"[paths] could not prepare the data folder {DATA_DIR}: {_exc}")
