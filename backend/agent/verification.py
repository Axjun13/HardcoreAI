"""Verification ledger: what was actually checked about generated firmware.

Every agent run that changes source files gets a report. Each level is
recorded only from evidence the backend produced itself:

1. ``generated``            files written in this run
2. ``compiled``             a PlatformIO build in the shadow workspace
3. ``static_checked``       cppcheck on the generated sources
4. ``config_checked``       pin, clock and peripheral checks against the part
5. ``simulated``            ran in the Renode simulator without faulting (and
                            printed what was expected, when that was given)
6. ``serial_observed``      the board printed on its serial port after flashing
7. ``hardware_confirmed``   the user confirmed it works on the hardware

The model's own words never raise a level. Hardware confirmation comes only
from the user, through the API. The report is streamed as a ``verification``
event, stored with the run, and used to correct closing messages that claim
more than was checked.
"""

from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

LEVELS = (
    "generated",
    "compiled",
    "static_checked",
    "config_checked",
    "simulated",
    "serial_observed",
    "hardware_confirmed",
)
LEVEL_LABELS = {
    "generated": "Generated",
    "compiled": "Compiled",
    "static_checked": "Static analysis",
    "config_checked": "Configuration checks",
    "simulated": "Runs in simulation",
    "serial_observed": "Observed on serial",
    "hardware_confirmed": "Confirmed on hardware",
}
# passed / failed / warnings (ran, found non-blocking issues) / skipped (could
# not run, e.g. tool missing) / not_run.
STATUSES = ("passed", "warnings", "failed", "skipped", "not_run")

SOURCE_SUFFIXES = (".c", ".cpp", ".cc", ".h", ".hpp", ".ino", ".s", ".S")

_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def is_source(path: str) -> bool:
    return path.endswith(SOURCE_SUFFIXES) or path.endswith("platformio.ini")


class VerificationLedger:
    def __init__(self, run_id: str = "", project_id: str = "", board_id: str = "") -> None:
        self.run_id = run_id
        self.project_id = project_id
        self.board_id = board_id
        self.files: list[str] = []
        self.checks: dict[str, dict[str, Any]] = {
            level: {"level": level, "label": LEVEL_LABELS[level], "status": "not_run", "detail": "", "at": None}
            for level in LEVELS
        }

    def record(self, level: str, status: str, detail: str = "", data: dict | None = None) -> None:
        if level not in self.checks:
            raise ValueError(f"Unknown verification level {level!r}")
        if status not in STATUSES:
            raise ValueError(f"Unknown verification status {status!r}")
        entry = {"level": level, "label": LEVEL_LABELS[level], "status": status, "detail": detail, "at": _now()}
        if data:
            entry["data"] = data
        self.checks[level] = entry

    def set_files(self, paths: list[str]) -> None:
        self.files = sorted(paths)
        if self.files:
            self.record("generated", "passed", f"{len(self.files)} file(s) written: " + ", ".join(self.files[:8]))

    def invalidate_after_edit(self) -> None:
        """Source changed after a check ran: those results no longer apply."""
        for level in ("compiled", "static_checked", "config_checked", "simulated", "serial_observed"):
            if self.checks[level]["status"] != "not_run":
                self.checks[level] = {
                    **self.checks[level],
                    "status": "not_run",
                    "detail": "Out of date: the code changed after this check.",
                }

    def status(self, level: str) -> str:
        return self.checks[level]["status"]

    def verified_level(self) -> str:
        """Highest level reached with nothing failed below it."""
        reached = ""
        for level in LEVELS:
            state = self.checks[level]["status"]
            if state in {"passed", "warnings"}:
                reached = level
            elif state == "failed":
                break
            elif level == "compiled":
                # Nothing above "generated" counts without a successful build.
                break
        if self.checks["hardware_confirmed"]["status"] == "passed":
            reached = "hardware_confirmed"
        return reached

    def summary(self) -> str:
        level = self.verified_level()
        if not level:
            return "No firmware was generated in this run."
        compiled = self.status("compiled")
        if level == "hardware_confirmed":
            return "Confirmed working on the hardware by the user."
        if compiled == "failed":
            return "Generated, but the build failed. This firmware is not working yet."
        if compiled in {"not_run", "skipped"}:
            return "Generated only: not compiled, not tested on hardware."
        done = [LEVEL_LABELS[l].lower() for l in LEVELS[1:LEVELS.index(level) + 1]
                if self.status(l) in {"passed", "warnings"}]
        return "Generated and " + ", ".join(done) + ". Not tested on hardware."

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "project_id": self.project_id,
            "board_id": self.board_id,
            "files": self.files,
            "checks": [self.checks[level] for level in LEVELS],
            "verified_level": self.verified_level(),
            "summary": self.summary(),
            "updated_at": _now(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VerificationLedger":
        ledger = cls(data.get("run_id", ""), data.get("project_id", ""), data.get("board_id", ""))
        ledger.files = list(data.get("files") or [])
        for entry in data.get("checks") or []:
            if entry.get("level") in ledger.checks:
                ledger.checks[entry["level"]] = entry
        return ledger


# -- claims in the closing message --------------------------------------------

# Phrases that claim more than generation. Checked case-insensitively.
_HARDWARE_CLAIMS = re.compile(
    r"\b(tested (?:it |this )?on (?:the |your )?(?:board|hardware|device)|verified on (?:the )?hardware|"
    r"(?:is |are )?(?:fully )?(?:tested|working) (?:firmware|code)|works on (?:the |your )?(?:board|hardware)|"
    r"confirmed (?:to )?work(?:s|ing)?|(?:has been|was) tested|production[- ]ready)\b",
    re.I,
)
# Statements of what happened when the firmware ran.
_SIM_CLAIMS = re.compile(
    r"\b(crash(?:es|ed)? (?:at|in|on)|crash location|(?:hard|bus|usage|mem ?manage)fault (?:at|in|on)|"
    r"(?:ran|runs|running) in (?:the )?(?:simulat\w*|renode)|simulation (?:shows?|showed|passed|output)|"
    r"output verified|(?:was|were) (?:printed|received|observed))\b",
    re.I,
)
_BUILD_CLAIMS = re.compile(
    r"\b(compiles? (?:cleanly|successfully|without errors)|build (?:succeeded|passed|is successful)|"
    r"(?:it |this )?builds? (?:cleanly|successfully))\b",
    re.I,
)


def guard_final_text(text: str, ledger: VerificationLedger) -> str:
    """Append a correction when the closing message claims unchecked results."""
    if not ledger.files and ledger.status("compiled") == "not_run":
        return text
    notes = []
    if _HARDWARE_CLAIMS.search(text or "") and ledger.status("hardware_confirmed") != "passed":
        notes.append("it has not been tested on hardware")
    if _SIM_CLAIMS.search(text or "") and ledger.status("simulated") not in {"passed", "failed", "warnings"}:
        notes.append("the firmware was not run in simulation, so any crash location or output described "
                     "above is a prediction")
    if _BUILD_CLAIMS.search(text or "") and ledger.status("compiled") not in {"passed", "warnings"}:
        notes.append(
            "the build failed" if ledger.status("compiled") == "failed" else "it has not been compiled"
        )
    footer = f"**Verification:** {ledger.summary()}"
    if notes:
        footer = f"**Correction:** despite the wording above, {' and '.join(notes)}.\n{footer}"
    return (text or "").rstrip() + "\n\n" + footer


# -- storage ------------------------------------------------------------------


def _store_dir() -> Path:
    from services.hardware import DATA_DIR

    return Path(os.getenv("VERIFICATION_DIR", str(DATA_DIR / "verification")))


def _report_path(project_id: str, run_id: str) -> Path:
    from rag.service import _safe_segment

    safe_run = re.sub(r"[^A-Za-z0-9_-]", "", str(run_id))[:64]
    if not safe_run:
        raise ValueError("Invalid run id")
    return _store_dir() / _safe_segment(str(project_id), "project id") / f"{safe_run}.json"


def save_report(ledger: VerificationLedger) -> dict[str, Any]:
    data = ledger.to_dict()
    path = _report_path(ledger.project_id, ledger.run_id)
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=1), encoding="utf-8")
    return data


def load_report(project_id: str, run_id: str) -> dict[str, Any] | None:
    try:
        return json.loads(_report_path(project_id, run_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def latest_report(project_id: str) -> dict[str, Any] | None:
    from rag.service import _safe_segment

    folder = _store_dir() / _safe_segment(str(project_id), "project id")
    if not folder.is_dir():
        return None
    files = sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in files:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return None


def confirm_hardware(project_id: str, run_id: str, works: bool, note: str = "") -> dict[str, Any] | None:
    """Record the user's own report of whether the firmware works on hardware."""
    data = load_report(project_id, run_id)
    if data is None:
        return None
    ledger = VerificationLedger.from_dict(data)
    detail = (note or "").strip()[:500]
    ledger.record(
        "hardware_confirmed",
        "passed" if works else "failed",
        ("Confirmed by the user" if works else "The user reports it does not work") + (f": {detail}" if detail else "."),
    )
    return save_report(ledger)
