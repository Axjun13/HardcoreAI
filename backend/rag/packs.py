"""Knowledge packs: prebuilt, read-only indexes for one MCU family.

A pack holds the vector store and keyword index for a family's vendor
documents (datasheet, reference manual, errata), so every project on that
family can search them without each user uploading the same PDFs.

Layout under ``RAG_PACKS_DIR`` (default ``data/packs``)::

    <pack_id>/manifest.json
    <pack_id>/chroma/            vector store
    <pack_id>/lexical.sqlite3    keyword index

Packs are shared by all users and never written by queries. They are built
with ``python -m rag.packs build`` and installed from a ``.zip`` archive:
either one on disk (CLI) or one listed in the catalog with its SHA-256
(API and CLI). The source PDFs are not shipped in the archive.

A pack is used only when its embedding model matches the running one;
vectors from another model are not comparable.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import tempfile
import threading
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from .metadata import normalise_family
from .service import SCOPE_PACK

PACK_FORMAT = 1
MANIFEST = "manifest.json"
DEFAULT_CATALOG = Path(__file__).with_name("pack_catalog.json")
PACK_SOURCES = Path(__file__).with_name("pack_sources.json")
# Uncompressed size cap for an archive, against zip bombs.
MAX_PACK_BYTES = int(os.getenv("RAG_MAX_PACK_MB", "2048")) * 1024 * 1024

_install_lock = threading.Lock()


class PackError(ValueError):
    pass


def packs_root() -> Path:
    from core.paths import DATA_DIR
    return Path(os.getenv("RAG_PACKS_DIR", str(DATA_DIR / "packs")))


def catalog_path() -> Path:
    return Path(os.getenv("RAG_PACK_CATALOG", str(DEFAULT_CATALOG)))


def _valid_id(pack_id: str) -> str:
    from .service import _safe_segment

    return _safe_segment(pack_id, "pack id")


def current_embed_model() -> str:
    from .service import EMBED_MODEL

    return EMBED_MODEL


# -- reading -----------------------------------------------------------------


def read_manifest(pack_dir: Path) -> dict[str, Any] | None:
    try:
        manifest = json.loads((pack_dir / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict) or manifest.get("id") != pack_dir.name:
        return None
    return manifest


def installed_packs(root: Path | None = None, embed_model: str | None = None) -> list[dict[str, Any]]:
    """Manifests of installed packs, each with a ``compatible`` flag."""
    root = root or packs_root()
    model = embed_model or current_embed_model()
    packs = []
    if not root.is_dir():
        return packs
    for pack_dir in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
        manifest = read_manifest(pack_dir)
        if manifest is None:
            continue
        manifest["compatible"] = manifest.get("embed_model") == model
        packs.append(manifest)
    return packs


def packs_for(
    selected: list[str] | None,
    chip_family: str,
    root: Path | None = None,
    embed_model: str | None = None,
) -> list[dict[str, Any]]:
    """Compatible packs a project searches.

    ``selected`` None means automatic: the packs whose families include the
    project's MCU family (none when the family is unknown). A list names the
    packs explicitly.
    """
    packs = [p for p in installed_packs(root, embed_model) if p["compatible"]]
    if selected is None:
        if not normalise_family(chip_family):
            return []
        wanted_keys = {normalise_family(chip_family), _profile_family(chip_family)}
        return [
            p for p in packs
            if any({normalise_family(f), _profile_family(f)} & wanted_keys for f in p.get("families", []))
        ]
    wanted = set(selected)
    return [p for p in packs if p["id"] in wanted]


def _profile_family(family: str) -> str:
    """The family profile's key for a board family name (NORDICNRF52 -> NRF52)."""
    try:
        from boards.families import family_key

        key = family_key(family=family)
        return "" if key == "GENERIC" else normalise_family(key)
    except Exception:  # noqa: BLE001
        return ""


def load_catalog(path: Path | None = None) -> list[dict[str, Any]]:
    """Packs available to download: ``id``, ``title``, ``version``,
    ``families``, ``url``, ``sha256``, ``size_mb``."""
    try:
        data = json.loads((path or catalog_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    entries = data.get("packs", []) if isinstance(data, dict) else []
    return [e for e in entries if isinstance(e, dict) and e.get("id") and e.get("url") and e.get("sha256")]


# -- building ----------------------------------------------------------------


def build_pack(
    pack_id: str,
    title: str,
    families: list[str],
    files: list[Path],
    *,
    version: str = "1",
    source_urls: dict[str, str] | None = None,
    root: Path | None = None,
    embed_model: Any | None = None,
) -> Path:
    """Index *files* into a new pack directory and return it.

    An existing pack with the same id is replaced once the new one is built.
    """
    from .service import CHUNK_OVERLAP, CHUNK_SIZE, PDF_PARSER, RAGService, file_content_hash

    pack_id = _valid_id(pack_id)
    root = root or packs_root()
    root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".build-{pack_id}-", dir=root))
    try:
        svc = RAGService(scope=SCOPE_PACK, base_dir=staging, embed_model=embed_model)
        svc.config.data_dir.mkdir(parents=True, exist_ok=True)
        documents = []
        for path in files:
            path = Path(path)
            if not path.is_file():
                raise PackError(f"Not a file: {path}")
            shutil.copy2(path, svc.config.data_dir / path.name)
            url = (source_urls or {}).get(path.name, "")
            if url:
                svc._record_web_source(path.name, url)
            documents.append({"filename": path.name, "sha256": file_content_hash(path), "source_url": url})
        result = svc.ingest()
        if result.get("returncode") != 0:
            raise PackError(f"Indexing failed: {result.get('stderr')}")
        _, collection = svc._chroma_collection(create=False)
        chunks = collection.count()
        # Release Chroma's file handles before the directory moves.
        del collection
        svc.close()

        shutil.rmtree(svc.config.data_dir, ignore_errors=True)
        shutil.rmtree(svc.config.upload_dir, ignore_errors=True)
        model_name = getattr(embed_model, "model_name", None) or current_embed_model()
        manifest = {
            "format": PACK_FORMAT,
            "id": pack_id,
            "title": title,
            "version": str(version),
            "families": [normalise_family(f) for f in families if normalise_family(f)],
            "embed_model": model_name,
            "chunk_size": CHUNK_SIZE,
            "chunk_overlap": CHUNK_OVERLAP,
            "pdf_parser": PDF_PARSER,
            "chunks": chunks,
            "documents": documents,
            "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        (staging / MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        # Chroma may still hold the staging files open (Windows), so the pack
        # is copied to a fresh directory rather than renamed.
        ready = Path(tempfile.mkdtemp(prefix=f".ready-{pack_id}-", dir=root))
        shutil.copytree(staging, ready, dirs_exist_ok=True)
        try:
            return _replace_pack(ready, root / pack_id)
        except BaseException:
            shutil.rmtree(ready, ignore_errors=True)
            raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def export_pack(pack_id: str, destination: Path, root: Path | None = None) -> tuple[Path, str]:
    """Write the pack as a ``.zip`` archive; returns its path and SHA-256."""
    pack_dir = (root or packs_root()) / _valid_id(pack_id)
    if read_manifest(pack_dir) is None:
        raise PackError(f"No installed pack {pack_id!r}")
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(pack_dir.rglob("*")):
            if path.is_file():
                archive.write(path, PurePosixPath(*path.relative_to(pack_dir).parts).as_posix())
    return destination, _sha256(destination)


# -- installing --------------------------------------------------------------


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _safe_members(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    members, total = [], 0
    for info in archive.infolist():
        name = PurePosixPath(info.filename)
        if info.filename.startswith(("/", "\\")) or ".." in name.parts or ":" in info.filename or "\\" in info.filename:
            raise PackError(f"Unsafe path in pack archive: {info.filename!r}")
        total += info.file_size
        if total > MAX_PACK_BYTES:
            raise PackError("Pack archive is larger than the allowed size")
        members.append(info)
    return members


def install_pack(archive_path: Path, expected_sha256: str | None = None, root: Path | None = None) -> dict[str, Any]:
    """Install a pack archive, replacing an installed pack with the same id."""
    archive_path = Path(archive_path)
    if expected_sha256 and _sha256(archive_path).lower() != expected_sha256.strip().lower():
        raise PackError("Pack archive checksum does not match")
    root = root or packs_root()
    root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".install-", dir=root))
    try:
        with zipfile.ZipFile(archive_path) as archive:
            for info in _safe_members(archive):
                archive.extract(info, staging)
        manifest_file = staging / MANIFEST
        try:
            manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PackError("Pack archive has no valid manifest.json") from exc
        if manifest.get("format") != PACK_FORMAT:
            raise PackError(f"Unsupported pack format {manifest.get('format')!r}")
        pack_id = _valid_id(str(manifest.get("id", "")))
        if not (staging / "chroma").is_dir():
            raise PackError("Pack archive has no vector store")
        _replace_pack(staging, root / pack_id)
        return read_manifest(root / pack_id) or manifest
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def install_from_catalog(pack_id: str, root: Path | None = None, catalog: Path | None = None) -> dict[str, Any]:
    """Download a catalog pack, check its SHA-256 and install it."""
    import httpx

    entry = next((e for e in load_catalog(catalog) if e["id"] == pack_id), None)
    if entry is None:
        raise PackError(f"Pack {pack_id!r} is not in the catalog")
    with tempfile.TemporaryDirectory(prefix="hc-pack-") as tmp:
        target = Path(tmp) / "pack.zip"
        received = 0
        with httpx.Client(timeout=120.0, follow_redirects=True) as client:
            with client.stream("GET", entry["url"]) as resp:
                resp.raise_for_status()
                with target.open("wb") as handle:
                    for block in resp.iter_bytes():
                        received += len(block)
                        if received > MAX_PACK_BYTES:
                            raise PackError("Pack download is larger than the allowed size")
                        handle.write(block)
        return install_pack(target, entry["sha256"], root)


def remove_pack(pack_id: str, root: Path | None = None) -> bool:
    pack_dir = (root or packs_root()) / _valid_id(pack_id)
    if read_manifest(pack_dir) is None:
        return False
    with _install_lock:
        _forget_clients(pack_dir)
        try:
            shutil.rmtree(pack_dir)
        except PermissionError as exc:
            raise PackError(f"Pack {pack_id!r} is in use; restart the backend and remove it again") from exc
    return True


def _forget_clients(pack_dir: Path) -> None:
    """Drop cached Chroma clients for *pack_dir* so its files can be moved."""
    try:
        from chromadb.api.shared_system_client import SharedSystemClient

        SharedSystemClient.clear_system_cache()
    except Exception:
        pass


def _replace_pack(staging: Path, target: Path) -> Path:
    with _install_lock:
        old = None
        if target.exists():
            _forget_clients(target)
            old = target.with_name(f".old-{target.name}-{os.getpid()}")
            shutil.rmtree(old, ignore_errors=True)
            try:
                os.replace(target, old)
            except PermissionError as exc:
                raise PackError(
                    f"Pack {target.name!r} is in use; restart the backend and install again"
                ) from exc
        os.replace(staging, target)
        if old is not None:
            shutil.rmtree(old, ignore_errors=True)
    return target


# -- command line ------------------------------------------------------------


def pack_sources(path: Path | None = None) -> list[dict[str, Any]]:
    """Recipes for family packs: id, title, families, documents [{filename, url}]."""
    data = json.loads((path or PACK_SOURCES).read_text(encoding="utf-8"))
    return [e for e in data.get("packs", []) if isinstance(e, dict) and e.get("id") and e.get("documents")]


def sources_dir() -> Path:
    from services.hardware import DATA_DIR

    return Path(os.getenv("RAG_PACK_SOURCES_DIR", str(DATA_DIR / "pack_sources")))


def fetch_documents(recipe: dict[str, Any], folder: Path | None = None) -> tuple[list[Path], list[str]]:
    """Download a recipe's PDFs (kept, so rebuilds do not download again).
    Returns the files and a list of problems (bad URL, not a PDF)."""
    import httpx

    folder = (folder or sources_dir()) / _valid_id(recipe["id"])
    folder.mkdir(parents=True, exist_ok=True)
    files: list[Path] = []
    problems: list[str] = []
    headers = {"User-Agent": "Mozilla/5.0 (pack builder)"}
    with httpx.Client(follow_redirects=True, timeout=120, headers=headers) as client:
        for doc in recipe["documents"]:
            name = Path(doc["filename"]).name
            target = folder / name
            if target.is_file() and target.read_bytes()[:5] == b"%PDF-":
                files.append(target)
                continue
            if doc.get("manual"):
                # The vendor blocks automated downloads: the user saves the file.
                problems.append(f"{name}: download {doc['url']} in a browser and save it as {target}")
                continue
            try:
                response = client.get(doc["url"])
            except httpx.HTTPError as exc:
                problems.append(f"{name}: {exc}")
                continue
            if response.status_code != 200 or not response.content.startswith(b"%PDF-"):
                problems.append(f"{name}: {doc['url']} returned HTTP {response.status_code}"
                                + ("" if response.status_code != 200 else ", not a PDF")
                                + f"; download it in a browser and save it as {target}")
                continue
            target.write_bytes(response.content)
            files.append(target)
    return files, problems


def fetch_and_build(pack_id: str, export_dir: Path | None = None) -> dict[str, Any]:
    """Download and index one pack from ``pack_sources.json``."""
    recipe = next((r for r in pack_sources() if r["id"] == pack_id), None)
    if recipe is None:
        raise PackError(f"No source recipe for pack {pack_id!r}.")
    files, problems = fetch_documents(recipe)
    if not files:
        return {"id": pack_id, "built": False, "problems": problems}
    urls = {Path(d["filename"]).name: d["url"] for d in recipe["documents"]}
    pack_dir = build_pack(pack_id, recipe["title"], recipe["families"], files,
                          version=str(recipe.get("version", "1")), source_urls=urls)
    result = {"id": pack_id, "built": True, "chunks": (read_manifest(pack_dir) or {}).get("chunks"),
              "problems": problems}
    if export_dir:
        path, digest = export_pack(pack_id, Path(export_dir) / f"{pack_id}.zip")
        result.update(archive=str(path), sha256=digest, size_mb=round(path.stat().st_size / 1e6, 1))
    return result


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m rag.packs", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    build = sub.add_parser("build", help="index PDFs into a pack")
    build.add_argument("--id", required=True)
    build.add_argument("--title", required=True)
    build.add_argument("--family", action="append", required=True, help="MCU family, e.g. STM32F1; repeatable")
    build.add_argument("--version", default="1")
    build.add_argument("--source", action="append", default=[], help="FILENAME=URL of the official download")
    build.add_argument("--export", type=Path, help="also write the pack to this .zip")
    build.add_argument("files", nargs="+", type=Path)

    install = sub.add_parser("install", help="install a pack .zip or a catalog pack id")
    install.add_argument("source")
    install.add_argument("--sha256")

    fetch = sub.add_parser("fetch", help="download a family's official PDFs and build its pack")
    fetch.add_argument("ids", nargs="+", help="pack ids from pack_sources.json, or 'all'")
    fetch.add_argument("--export", type=Path, help="also write each pack as <dir>/<id>.zip (for hosting)")

    sub.add_parser("list", help="list installed packs")
    remove = sub.add_parser("remove", help="uninstall a pack")
    remove.add_argument("id")

    args = parser.parse_args(argv)
    if args.command == "build":
        sources = dict(item.split("=", 1) for item in args.source)
        pack_dir = build_pack(args.id, args.title, args.family, args.files, version=args.version, source_urls=sources)
        print(json.dumps(read_manifest(pack_dir), indent=2))
        if args.export:
            path, digest = export_pack(args.id, args.export)
            print(f"archive: {path}\nsha256: {digest}")
    elif args.command == "install":
        source = Path(args.source)
        manifest = install_pack(source, args.sha256) if source.is_file() else install_from_catalog(args.source)
        print(f"installed {manifest['id']} {manifest.get('version')}")
    elif args.command == "fetch":
        ids = [r["id"] for r in pack_sources()] if args.ids == ["all"] else args.ids
        for pack_id in ids:
            try:
                result = fetch_and_build(pack_id, args.export)
            except PackError as exc:
                result = {"id": pack_id, "built": False, "problems": [str(exc)]}
            print(json.dumps(result))
    elif args.command == "list":
        for pack in installed_packs():
            flag = "" if pack["compatible"] else f"  (needs embedding model {pack.get('embed_model')})"
            print(f"{pack['id']}  v{pack.get('version')}  {','.join(pack.get('families', []))}  {pack.get('title')}{flag}")
    elif args.command == "remove":
        print("removed" if remove_pack(args.id) else "not installed")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
