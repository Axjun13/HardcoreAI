"""Build the HardcoreAI Windows release: HardcoreAI-Setup-<version>.exe.

    backend\\.venv\\Scripts\\python.exe packaging\\windows\\build_release.py [--out DIR] [--skip-frontend]

Steps (nothing is downloaded):
  1. stage/HardcoreAI/python    standalone CPython the backend venv is built on
                                (its 'home' in pyvenv.cfg) + the venv's packages
  2. stage/HardcoreAI/backend   backend sources + the seed data that ships
  3. stage/HardcoreAI/frontend  frontend/dist (run `npm run build` first)
  4. backend/.env in the stage  ONLY the public client settings in PUBLIC_ENV_KEYS;
                                private keys in the developer's .env never ship
  5. HardcoreAI.exe, Uninstall.exe, Setup.exe compiled with the .NET Framework csc
  6. payload.zip appended to Setup.exe (+ offset and magic trailer)
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"
HERE = Path(__file__).resolve().parent
CSC = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"

# Public values the desktop client needs; everything else in .env stays private.
PUBLIC_ENV_KEYS = ("SUPABASE_URL", "SUPABASE_ANON_KEY", "HARDCOREAI_PROXY_URL")
# Never written to a release, whatever the allow-list says.
FORBIDDEN_ENV_KEYS = re.compile(r"(SERVICE|SECRET|PASSWORD|PRIVATE|API_KEY|DATABASE_URL)", re.I)

BACKEND_SOURCE_DIRS = ("agent", "api", "boards", "core", "db", "llm", "rag", "schemas", "services", "vendor")
BACKEND_SOURCE_FILES = ("main.py", "__init__.py", "pyproject.toml", "renesas_boards.json", "requirements.txt")
# Shipped data: read at import time or copied to the user's data folder on first run.
DATA_ITEMS = ("boards_cache.json", "libraries.json", "stm32_mcu_metadata.json", "svd_cache", "packs", "models",
              "component_catalogue.json", "board_validation.json", "board_hardware_validation.json")
SKIP_NAMES = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
SKIP_SITE = {"_virtualenv.py", "_virtualenv.pth"}


def log(msg: str) -> None:
    print(f"[build] {msg}", flush=True)


def version() -> str:
    v = (REPO / "VERSION").read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+([-.+][0-9A-Za-z.-]+)?", v):
        raise SystemExit(f"VERSION must look like 1.2.3 (got {v!r})")
    return v


def runtime_home() -> Path:
    cfg = (BACKEND / ".venv" / "pyvenv.cfg").read_text(encoding="utf-8")
    home = re.search(r"^home\s*=\s*(.+)$", cfg, re.M)
    if not home:
        raise SystemExit("backend/.venv/pyvenv.cfg has no 'home'")
    path = Path(home.group(1).strip()).resolve()
    if not (path / "python.exe").exists() or not (path / "Lib" / "venv").is_dir():
        raise SystemExit(f"{path} is not a full CPython (needs python.exe and Lib/venv)")
    return path


def ignore(_dir: str, names: list[str]) -> set[str]:
    return {n for n in names if n in SKIP_NAMES or n.endswith((".pyc", ".pyo"))}


def copy_runtime(dst: Path) -> None:
    home = runtime_home()
    log(f"runtime: {home}")
    shutil.copytree(home, dst, ignore=lambda d, names: ignore(d, names) | (
        {"site-packages"} if Path(d).name == "Lib" else set()) | (
        {"include", "libs", "Scripts"} if Path(d) == home else set()))
    site_src = BACKEND / ".venv" / "Lib" / "site-packages"
    log(f"packages: {site_src}")
    shutil.copytree(site_src, dst / "Lib" / "site-packages",
                    ignore=lambda d, names: ignore(d, names) | (SKIP_SITE & set(names)))


def copy_backend(dst: Path) -> None:
    dst.mkdir(parents=True)
    for name in BACKEND_SOURCE_DIRS:
        if (BACKEND / name).is_dir():
            shutil.copytree(BACKEND / name, dst / name, ignore=ignore)
    for name in BACKEND_SOURCE_FILES:
        if (BACKEND / name).is_file():
            shutil.copy2(BACKEND / name, dst / name)
    data = dst / "data"
    data.mkdir()
    for name in DATA_ITEMS:
        src = BACKEND / "data" / name
        if src.is_dir():
            shutil.copytree(src, data / name, ignore=ignore)
        elif src.is_file():
            shutil.copy2(src, data / name)
        else:
            log(f"  (no data/{name}, skipped)")


def write_public_env(dst: Path) -> list[str]:
    values: dict[str, str] = {}
    for envf in (BACKEND / ".env",):
        if not envf.exists():
            continue
        for line in envf.read_text(encoding="utf-8").splitlines():
            if "=" not in line or line.lstrip().startswith("#"):
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if key in PUBLIC_ENV_KEYS and not FORBIDDEN_ENV_KEYS.search(key) and value.strip():
                values[key] = value.strip()
    lines = ["# HardcoreAI release settings: public client values only.",
             "HARDCOREAI_LOCAL_DB=1"]
    lines += [f"{k}={v}" for k, v in values.items()]
    (dst / ".env").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return sorted(values)


def make_icon(path: Path) -> None:
    """A simple app icon: the '>_' prompt mark on the brand green tile."""
    from PIL import Image, ImageDraw, ImageFont

    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((8, 8, size - 8, size - 8), radius=52, fill=(158, 222, 125, 255))
    try:
        font = ImageFont.truetype("consolab.ttf", 120)
    except OSError:
        font = ImageFont.load_default()
    d.text((size / 2, size / 2 + 4), ">_", font=font, fill=(17, 17, 17, 255), anchor="mm")
    img.save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


def numeric(v: str) -> str:
    parts = re.findall(r"\d+", v)[:3] + ["0"] * 3
    return ".".join(parts[:3]) + ".0"


def compile_exe(out: Path, sources: list[Path], icon: Path, refs: list[str], defines: list[str] = ()) -> None:
    args = [str(CSC), "/nologo", "/target:winexe", "/optimize+", "/platform:anycpu",
            f"/out:{out}", f"/win32icon:{icon}"]
    args += [f"/reference:{r}" for r in refs]
    args += [f"/define:{d}" for d in defines]
    args += [str(s) for s in sources]
    res = subprocess.run(args, capture_output=True, text=True)
    if res.returncode != 0:
        raise SystemExit(f"csc failed for {out.name}:\n{res.stdout}\n{res.stderr}")
    log(f"compiled {out.name} ({out.stat().st_size // 1024} KB)")


def zip_dir(src: Path, zip_path: Path) -> int:
    count = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for path in sorted(src.rglob("*")):
            if path.is_file():
                z.write(path, path.relative_to(src).as_posix())
                count += 1
    return count


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(REPO.parent / "hardcoreai-build"), help="build folder (default: next to the repo)")
    args = ap.parse_args()

    if sys.platform != "win32":
        raise SystemExit("The Windows release is built on Windows.")
    if not CSC.exists():
        raise SystemExit(f"csc.exe not found at {CSC}")
    dist = REPO / "frontend" / "dist" / "index.html"
    if not dist.exists():
        raise SystemExit("frontend/dist is missing: run `npm run build` in frontend first")

    ver = version()
    out = Path(args.out).resolve()
    stage_root = out / "stage"
    app = stage_root / "HardcoreAI"
    if out == REPO or REPO in out.parents:
        raise SystemExit(f"build folder must be outside the repository: {out}")
    if stage_root.exists():
        shutil.rmtree(stage_root)
    app.mkdir(parents=True)
    log(f"HardcoreAI {ver} -> {out}")

    copy_runtime(app / "python")
    copy_backend(app / "backend")
    shutil.copytree(REPO / "frontend" / "dist", app / "frontend" / "dist")
    keys = write_public_env(app / "backend")
    log(f"release .env keys: {', '.join(['HARDCOREAI_LOCAL_DB', *keys])}")
    (app / "VERSION").write_text(ver + "\n", encoding="utf-8")
    shutil.copy2(HERE / "LICENSES.txt", app / "LICENSES.txt")

    build = out / "obj"
    build.mkdir(parents=True, exist_ok=True)
    (build / "BuildInfo.cs").write_text(
        "static class BuildInfo {\n"
        f'    public const string Version = "{ver}";\n'
        f'    public const string NumericVersion = "{numeric(ver)}";\n'
        "}\n", encoding="utf-8")
    icon = build / "hardcoreai.ico"
    make_icon(icon)
    forms = ["System.dll", "System.Drawing.dll", "System.Windows.Forms.dll"]
    compile_exe(app / "HardcoreAI.exe", [HERE / "Launcher.cs", build / "BuildInfo.cs"], icon, forms + ["System.Management.dll"])
    compile_exe(app / "Uninstall.exe", [HERE / "Installer.cs", build / "BuildInfo.cs"], icon,
                forms + ["System.IO.Compression.dll", "System.IO.Compression.FileSystem.dll"], ["UNINSTALLER"])
    setup_stub = build / "Setup-stub.exe"
    compile_exe(setup_stub, [HERE / "Installer.cs", build / "BuildInfo.cs"], icon,
                forms + ["System.IO.Compression.dll", "System.IO.Compression.FileSystem.dll"])

    payload = build / "payload.zip"
    log("compressing the payload…")
    files = zip_dir(app, payload)
    setup = out / f"HardcoreAI-Setup-{ver}.exe"
    with open(setup, "wb") as f:
        f.write(setup_stub.read_bytes())
        offset = f.tell()
        with open(payload, "rb") as p:
            shutil.copyfileobj(p, f, 1024 * 1024)
        f.write(struct.pack("<q", offset) + b"HCAIPAY1")
    log(f"{setup.name}: {setup.stat().st_size / 1e6:.0f} MB, {files} files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
