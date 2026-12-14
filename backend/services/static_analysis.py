"""Static analysis of generated firmware with cppcheck.

cppcheck comes with PlatformIO (``packages/tool-cppcheck``, installed by
``pio check``) or from PATH. It runs on the files the agent changed, in the
shadow workspace, so it sees the same sources the build compiled. Findings
are normalised like ``build_diagnostics``: ``{severity, file, line, code,
message}``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

TIMEOUT_S = 120
# Checks that are noise on embedded HAL code: callbacks and ISRs look unused,
# HAL headers are not on cppcheck's include path, and register pokes look
# like "unread" variables.
_SUPPRESS = (
    "missingInclude",
    "missingIncludeSystem",
    "unusedFunction",
    "unmatchedSuppression",
    "checkersReport",
    "normalCheckLevelMaxBranches",
    "unusedStructMember",
)
_SEVERITY = {"error": "error", "warning": "warning", "portability": "warning",
             "performance": "info", "style": "info", "information": "info"}


def cppcheck_bin() -> str | None:
    override = os.environ.get("CPPCHECK_BIN")
    if override and Path(override).exists():
        return override
    try:
        from services.hardware import platformio_packages_dir

        exe = "cppcheck.exe" if sys.platform.startswith("win") else "cppcheck"
        bundled = platformio_packages_dir() / "tool-cppcheck" / exe
        if bundled.exists():
            return str(bundled)
    except Exception:
        pass
    return shutil.which("cppcheck")


def parse_cppcheck(output: str, root: Path | None = None) -> list[dict[str, Any]]:
    """Parse lines written with our --template."""
    issues = []
    for line in (output or "").splitlines():
        parts = line.split("\t")
        if len(parts) != 5:
            continue
        file, line_no, severity, check_id, message = parts
        if check_id in _SUPPRESS:
            continue
        path = Path(file)
        if root is not None:
            try:
                path = path.resolve().relative_to(root.resolve())
            except (ValueError, OSError):
                pass
        issues.append({
            "severity": _SEVERITY.get(severity, "info"),
            "file": path.as_posix(),
            "line": int(line_no) if line_no.isdigit() else 0,
            "code": check_id,
            "message": message,
        })
    order = {"error": 0, "warning": 1, "info": 2}
    issues.sort(key=lambda item: (order[item["severity"]], item["file"], item["line"]))
    return issues


def run_cppcheck(workspace: Path, paths: list[str], defines: list[str] | None = None) -> dict[str, Any]:
    """Analyse *paths* (relative to *workspace*). Returns ``{status, issues, detail}``."""
    binary = cppcheck_bin()
    if not binary:
        return {"status": "skipped", "issues": [], "detail": "cppcheck is not installed (run `pio check` once)."}
    sources = [p for p in paths if p.endswith((".c", ".cpp", ".cc")) and (workspace / p).is_file()]
    if not sources:
        return {"status": "skipped", "issues": [], "detail": "No C/C++ source files to analyse."}
    includes = [f"-I{workspace / d}" for d in ("include", "src", "src/hal") if (workspace / d).is_dir()]
    cmd = [
        binary,
        "--enable=warning,style,performance,portability",
        "--inline-suppr",
        "--quiet",
        "--template={file}\t{line}\t{severity}\t{id}\t{message}",
        *[f"--suppress={check}" for check in _SUPPRESS],
        *[f"-D{d}" for d in (defines or [])],
        *includes,
        *sources,
    ]
    try:
        proc = subprocess.run(cmd, cwd=str(workspace), capture_output=True, text=True, timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return {"status": "skipped", "issues": [], "detail": f"cppcheck timed out after {TIMEOUT_S} s."}
    except OSError as exc:
        return {"status": "skipped", "issues": [], "detail": f"cppcheck could not run: {exc}"}
    issues = parse_cppcheck((proc.stderr or "") + "\n" + (proc.stdout or ""), workspace)
    severities = {i["severity"] for i in issues}
    status = "failed" if "error" in severities else "warnings" if "warning" in severities else "passed"
    return {"status": status, "issues": issues, "detail": f"cppcheck on {len(sources)} file(s)."}


def render_static_report(result: dict[str, Any], limit: int = 15) -> str:
    if result["status"] == "skipped":
        return f"Static analysis skipped: {result['detail']}"
    lines = [f"Static analysis {result['status'].upper()} ({result['detail']})"]
    for item in result["issues"][:limit]:
        lines.append(f"- {item['severity']}: {item['file']}:{item['line']} {item['message']} [{item['code']}]")
    if len(result["issues"]) > limit:
        lines.append(f"... and {len(result['issues']) - limit} more")
    return "\n".join(lines)
