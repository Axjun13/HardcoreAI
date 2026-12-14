"""The Toolbox: the concrete tools the agent calls in each phase.

A Toolbox is constructed per agent run with the project, its DB session, the
component catalogue, and a working copy of the workbench. Tools mutate that
working copy (and, in phase 2, code-file content) in memory; the caller commits
once the phase finishes.

Two tool sets:
  WiringToolbox — place/move/rotate/remove components, wire/unwire pins.
  CodingToolbox — inspect the finished netlist, read/write code files.

Both share read-only inspection tools so the model can always re-orient itself.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from . import editmatch
from .parser import ToolSpec, tool

import re as _re


def _extract_fenced_code(body: str) -> str:
    """Pull the file content out of a write_file body.

    The model is told to put the file in a ```fence``` after the CALL line, but it
    frequently wraps that fence in prose ("Here's the code:\n```c\n...\n```\nKey
    changes: ..."). Earlier we only stripped a fence when the body *started* with
    one, so a leading sentence caused the entire prose+fence blob to be saved as
    the file — producing a markdown "C file" that never compiles.

    Strategy:
      1. If there is at least one ``` fenced block anywhere, return the contents
         of the FIRST one (prose before/after is discarded).
      2. Otherwise return the stripped body unchanged (a bare code body).
    """
    text = (body or "").strip()
    if "```" not in text:
        return text

    # Match the first fenced block; the opening fence may carry a language tag
    # (```c, ```cpp, ...). DOTALL so the body can span lines; non-greedy so we
    # stop at the first closing fence.
    m = _re.search(r"```[^\n]*\n(.*?)```", text, _re.DOTALL)
    if m:
        return m.group(1).strip()

    # An opening fence with no closing fence: drop the opening line, keep the rest.
    lines = text.split("\n")
    if lines and lines[0].lstrip().startswith("```"):
        return "\n".join(lines[1:]).strip()
    return text


def _extract_markdown_body(body: str) -> str:
    """Extract a markdown file body from the call text.

    Markdown READMEs commonly embed ``` code fences, so we cannot use the
    non-greedy code extractor (it would stop at the first inner closing fence).
    Only unwrap when the entire body is a single outer fence — i.e. it starts
    with ``` and the only other ``` is the final line. Otherwise return the body
    as-is, which is what the model most often emits for a README.
    """
    text = (body or "").strip()
    if not text.startswith("```"):
        return text
    lines = text.split("\n")
    # First line is the opening fence (maybe ```markdown / ```md).
    rest = lines[1:]
    # An outer fence: the LAST non-empty line is a lone closing fence and there
    # is no other fence in between (so it isn't wrapping nested code blocks).
    if rest and rest[-1].strip() == "```" and "```" not in "\n".join(rest[:-1]):
        return "\n".join(rest[:-1]).strip()
    return text


def _looks_like_c(text: str, is_header: bool = False) -> bool:
    """Heuristic: does this body look like C source rather than English prose?

    Used by write_file to reject the failure mode where the model's explanatory
    answer (or a half-finished thought) gets saved as code and clobbers main.c.
    We require at least one structural C signal AND a low ratio of prose-like
    sentences. Deliberately lenient so genuine code is never rejected.
    """
    t = text.strip()
    if not t:
        return False
    # Strong, unambiguous C signals — any one is enough.
    strong = ("#include", "int main", "void ", "HAL_", "__HAL_", "uint8_t",
              "uint16_t", "uint32_t", "while (", "while(", "GPIO_", "typedef",
              "#define", "return ", "static ", "#ifndef", "#endif")
    has_strong = any(s in t for s in strong)
    if is_header:
        # Header files may only contain preprocessor guards/defines, skip punctuation checks
        return has_strong
    # Structural punctuation density: real C is full of ; { } ( ).
    braces = t.count("{") + t.count("}")
    semis = t.count(";")
    # A page of prose has almost none of these.
    structural = braces >= 1 or semis >= 2
    return has_strong and structural


class AskUserException(Exception):
    """Raised when the agent wants to ask the user a question."""
    def __init__(self, question: str, options: list[str] = None):
        super().__init__(question)
        self.question = question
        self.options = options or []

class ProposePlanException(Exception):
    """Raised when the agent proposes a plan for user approval."""
    def __init__(self, plan: str):
        super().__init__(plan)
        self.plan = plan

class ConfirmActionException(Exception):
    """Raised when a side-effecting action (build/flash) needs user approval.

    Carries the tool name so the UI can show a specific 'Agent wants to build /
    flash — Allow / Reject' prompt. A matching explicit 'yes' allows the action;
    session auto-approve additionally covers builds, but never flashing."""
    def __init__(self, action: str, question: str):
        super().__init__(question)
        self.action = action
        self.question = question

# ---------------------------------------------------------------------------
# Base toolbox — shared inspection tools + the working workbench copy.
# ---------------------------------------------------------------------------


class Toolbox:
    """Holds per-run state and exposes tools as bound methods.

    `workbench` is a mutable dict {placed_components, wires, viewport}. `catalogue`
    maps slug -> ComponentDefinition (the pydantic model from main.py). Subclasses
    add phase-specific tools; `specs()` collects every @tool method on the class.
    """

    def __init__(
        self,
        *,
        project_name: str,
        problem: str,
        catalogue: dict[str, Any],
        workbench: dict[str, Any],
        files: dict[str, dict[str, Any]] | None = None,
        user_id: str | None = None,
        project_id: str | None = None,
        build_output: str = "",
        auto_approve: bool = False,
        probe: str | None = None,
        target_board_id: str | None = None,
    ) -> None:
        self.project_name = project_name
        self.problem = problem
        self.catalogue = catalogue
        self.workbench = workbench
        # files: path -> {"language": str, "content": str}
        self.files = files or {}
        # Set by run_phase before invoking a wants_body tool: the verbatim text
        # following the CALL line, from which file_edit parses its ``` fences.
        self.call_body = ""
        self.user_id = user_id
        self.project_id = project_id
        self.build_output = build_output or ""
        # Immutable unless select_project_board succeeds.  Tool-level target
        # validation is the backstop when a model ignores the prompt and tries
        # to generate firmware for another MCU family.
        self.target_board_id = target_board_id
        # Approved Research pin map, set by the solver; generate_hal uses it.
        self.pin_assignments: list[dict] = []
        # Session-level auto-approve toggle. It covers plans, file changes, and
        # builds. Physical-device flashing always remains separately gated.
        self.auto_approve = auto_approve
        self.probe = probe
        # Immutable snapshot of the files as they were when the run started. Used
        # to (a) render an accurate before/after diff for each proposal and (b)
        # let the agent loop detect which files a tool actually changed.
        import copy as _copy
        self.baseline = _copy.deepcopy(self.files)
        # Last content we surfaced as a proposal per path, so a multi-step run
        # only re-emits a file when it actually changed again since last emit.
        self._last_emitted: dict[str, str | None] = {
            p: m.get("content") for p, m in self.baseline.items()
        }
        # Build-fix loop guard: failed builds in a row, and the last error set,
        # so a "fix" that changes nothing is caught.
        self._failed_builds = 0
        self._last_failure_signature: frozenset[str] | None = None
        # Phase 2: shared run facts and the verification ledger (set by the
        # solver; tools also work without them).
        from agent.verification import VerificationLedger

        self.context = None
        self.device = None
        self.research_state: dict[str, Any] = {}
        self.ledger = VerificationLedger(project_id=str(project_id or ""), board_id=str(target_board_id or ""))
        # Signature of the sources at the last build / flash, so checks know
        # whether they still describe the current code.
        self._built_signature: str | None = None
        self._flashed_signature: str | None = None
        self._firmware_path = ""

    def drain_pending_changes(self) -> list[str]:
        """Return paths whose content changed since they were last surfaced.

        A path counts when it is new, deleted, or its content differs from what
        we last emitted (baseline initially). The diff the UI renders always uses
        the original baseline, so it shows the full cumulative change."""
        changed: list[str] = []
        all_paths = set(self.files) | set(self._last_emitted)
        for path in sorted(all_paths):
            cur = self.files.get(path)
            cur_content = cur.get("content") if cur else None
            if cur_content != self._last_emitted.get(path):
                changed.append(path)
                self._last_emitted[path] = cur_content
        return changed

    # -- registry --------------------------------------------------------

    @classmethod
    def specs(cls) -> list[ToolSpec]:
        """Every @tool method on this class (and its bases), declaration order."""
        seen: dict[str, ToolSpec] = {}
        for klass in reversed(cls.__mro__):
            for name, member in vars(klass).items():
                spec = getattr(member, "_tool_spec", None)
                if spec is not None:
                    seen[name] = spec
        return list(seen.values())

    # -- helpers (not tools) --------------------------------------------

    def _find_component(self, ref: str) -> dict[str, Any] | None:
        """Resolve a component reference: its id, or its display name (case-insensitive)."""
        ref = str(ref).strip()
        for c in self.workbench["placed_components"]:
            if c["id"] == ref:
                return c
        low = ref.lower()
        matches = [c for c in self.workbench["placed_components"] if c["display_name"].lower() == low]
        if len(matches) == 1:
            return matches[0]
        matches = [c for c in self.workbench["placed_components"] if c.get("definition_id", "").lower() == low]
        return matches[0] if len(matches) == 1 else None

    def _definition(self, slug: str) -> Any | None:
        return self.catalogue.get(slug)

    def _pin_exists(self, component: dict[str, Any], pin_name: str) -> bool:
        definition = self._definition(component.get("definition_id", ""))
        if not definition:
            return False
        return any(p.name == pin_name for p in definition.pins)

    def _describe_component(self, c: dict[str, Any]) -> str:
        definition = self._definition(c.get("definition_id", ""))
        pins = ", ".join(p.name for p in definition.pins) if definition else "?"
        return (
            f"[{c['id']}] {c['display_name']} ({c.get('definition_id')}) "
            f"at ({int(c['x'])},{int(c['y'])}) rot {c.get('rotation', 0)} — pins: {pins}"
        )

    # -- shared inspection tools ----------------------------------------

    @tool
    def ask_user(self, question: str, options: str = "") -> str:
        """Pause execution and ask the user a clarifying question. Use this if the prompt is ambiguous. Options can be a comma-separated list of choices."""
        opts = [o.strip() for o in options.split(",") if o.strip()]
        raise AskUserException(question, opts)

    @tool
    def propose_plan(self, plan: str) -> str:
        """Pause execution and present an implementation plan to the user for approval. Use this after reading the manual but before wiring or coding."""
        if self.auto_approve:
            return "Plan auto-approved. Continue with the implementation."
        raise ProposePlanException(plan)

    @tool
    def show_problem(self) -> str:
        """Re-read the hardware problem statement you must solve."""
        return self.problem or "(no problem statement provided)"

    @tool
    def list_workbench(self) -> str:
        """List every component currently placed on the workbench, with their pins."""
        comps = self.workbench["placed_components"]
        if not comps:
            return "Workbench is empty."
        lines = [self._describe_component(c) for c in comps]
        return f"{len(comps)} component(s):\n" + "\n".join(lines)

    @tool
    def list_wires(self) -> str:
        """List every wire (pin-to-pin connection) currently on the workbench."""
        wires = self.workbench["wires"]
        if not wires:
            return "No wires yet."
        out = []
        for w in wires:
            out.append(
                f"[{w['id']}] {w['from']['componentId']}.{w['from']['pinName']} "
                f"-> {w['to']['componentId']}.{w['to']['pinName']}"
            )
        return f"{len(wires)} wire(s):\n" + "\n".join(out)

    @tool
    def component_context(self) -> str:
        """Show selected components, resolved pin layout, inferred libraries, datasheets, and buy links."""
        from services.component_resolution import context_to_markdown, resolve_component_context

        selected_ids = []
        if self.project_id:
            from services.research import load_research_state, selected_component_ids
            selected_ids = selected_component_ids(load_research_state(self.project_id))
        return context_to_markdown(resolve_component_context(
            catalogue=self.catalogue,
            workbench=self.workbench,
            selected_component_ids=selected_ids,
        ))

    @tool
    def prepare_component_libraries(self) -> str:
        """Store the resolved component snapshot and add inferred libraries to platformio.ini."""
        if not self.project_id:
            return "ERROR: No project is associated with this run; cannot prepare component libraries."
        from services.component_resolution import (
            install_component_libraries,
            resolve_component_context,
            write_component_manifest,
        )

        from services.research import load_research_state, selected_component_ids
        context = resolve_component_context(
            catalogue=self.catalogue,
            workbench=self.workbench,
            selected_component_ids=selected_component_ids(load_research_state(self.project_id)),
        )
        manifest = write_component_manifest(self.project_id, context)
        results = install_component_libraries(self.project_id, context)
        # Keep the agent's in-memory/DB proposal state aligned with the service,
        # which writes lib_deps to the on-disk project workspace.
        from services.hardware import workspace_dir
        ini_path = workspace_dir(self.project_id) / "platformio.ini"
        if ini_path.exists():
            self.files["platformio.ini"] = {
                "language": "ini",
                "content": ini_path.read_text(encoding="utf-8"),
            }
        if not results:
            return f"Stored component context at {manifest}. No installable libraries were inferred."
        lines = [
            f"- {'OK' if result.get('success') else 'FAILED'}: {result.get('message', '')}"
            for result in results
        ]
        return f"Stored component context at {manifest}.\nLibrary results:\n" + "\n".join(lines)

    @tool
    def describe_component(self, component: str) -> str:
        """Show one placed component's details and the role of each of its pins."""
        c = self._find_component(component)
        if not c:
            return f"No placed component matches '{component}'. You must pass the numeric ID (e.g. '64') shown in brackets in list_workbench."
        definition = self._definition(c.get("definition_id", ""))
        if not definition:
            return self._describe_component(c)
        pins = "\n".join(
            f"  {p.name} (label '{p.label}', role {p.role}, side {p.side})"
            for p in definition.pins
        )
        return f"{self._describe_component(c)}\nPins:\n{pins}"

    def _target_family(self) -> str:
        if not self.target_board_id:
            return ""
        try:
            from boards.registry import registry

            target = registry.get(self.target_board_id)
        except Exception:
            return ""
        family = getattr(target, "family", "") if target else ""
        return "" if not family or family.startswith("unknown") else family

    @tool
    def search_hardware_manuals(self, query: str) -> str:
        """Search the user's uploaded reference manuals and datasheets for hardware information."""
        if not self.user_id or not self.project_id:
            return "ERROR: user_id or project_id is not set. Cannot access the project knowledge base."
        from rag import RAGService
        try:
            svc = RAGService(user_id=str(self.user_id), project_id=str(self.project_id))
            # Keep answers to this project's MCU family; untagged documents
            # (web pages, generic notes) are always eligible.
            result = svc.query(query, chip_family=self._target_family())
            if result.get("returncode") != 0:
                err = result.get('stderr', '').strip()
                if "no such table: chunks" in err:
                    return "No documents have been uploaded to the hardware manual database yet."
                return f"ERROR: RAG query failed: {err}"
            context = result.get("context", "")
            if not isinstance(context, str) or not context.strip():
                return "No relevant information found in the uploaded manuals."
            return context.strip()
        except Exception as e:
            return f"ERROR: Failed to search manuals: {e}"

    @tool
    def search_and_ingest_web(self, query: str, num_results: int = 3) -> str:
        """Search the web for hardware/electronics information, fetch the top
        result pages, and add them to the RAG knowledge base so you can immediately
        query them with search_hardware_manuals.

        Use this when the user asks about a component, datasheet, or specification that
        is not already in the uploaded documents. After calling this tool, call
        search_hardware_manuals with the same query to retrieve the ingested content.

        Returns a plain-text summary of what was ingested (or any errors encountered).
        """
        if not self.user_id or not self.project_id:
            return "ERROR: user_id or project_id is not set. Cannot access the project knowledge base."
        from rag import RAGService
        try:
            svc = RAGService(user_id=str(self.user_id), project_id=str(self.project_id))

            # Step 1: Search the web for relevant pages.
            results = svc.search_web(query, num_results=int(num_results))
            if not results:
                return "Web search returned no results for this query."
            if results and results[0].get("error"):
                return f"Web search failed: {results[0]['error']}"

            # Step 2: Ingest each result page into the RAG index.
            lines = [f"Web search for '{query}' returned {len(results)} result(s):"]
            ingested = 0
            for i, r in enumerate(results, start=1):
                url = r.get("url", "")
                title = r.get("title", url)
                if not url:
                    continue
                ingest_result = svc.ingest_url(url)
                if ingest_result.get("skipped"):
                    lines.append(f"  [{i}] SKIPPED (already indexed): {title} — {url}")
                elif ingest_result.get("error"):
                    lines.append(f"  [{i}] ERROR: {ingest_result['error']} — {url}")
                else:
                    size_kb = ingest_result.get("size", 0) // 1024
                    lines.append(f"  [{i}] INGESTED ({size_kb} KB): {title} — {url}")
                    ingested += 1

            lines.append("")
            lines.append(
                f"Ingested {ingested} new page(s). "
                "Now call search_hardware_manuals with your original query to retrieve the content."
            )
            return "\n".join(lines)
        except Exception as e:
            return f"ERROR: search_and_ingest_web failed: {e}"

    @tool
    def read_build_output(self) -> str:
        """Read the log of a PREVIOUS build (does NOT compile; use build() to compile)."""
        output = (self.build_output or "").strip()
        if not output:
            return "Build Output console is empty. Ask the user to build the project, or have them copy and paste the Build Output if this snapshot is unavailable."
        from services.build_diagnostics import parse_build_output, summarize_build

        diagnosis = parse_build_output(output)
        if diagnosis.errors or diagnosis.size:
            # The structured report is what matters; the raw tail is a backstop.
            report = summarize_build(success=not diagnosis.errors, output=output, files=self.files)
            return report + "\n\n(raw log tail)\n" + output[-2000:]
        if len(output) > 12000:
            output = output[-12000:]
            return "(showing the last 12000 characters of Build Output)\n" + output
        return output

    @tool
    def build(self, confirmed: bool = False) -> str:
        """Actually compile the firmware with PlatformIO (same as the Build button).

        Use this whenever asked to build/compile/make, and after writing code to
        check it compiles. Stores the full compiler output so a later
        read_build_output() returns it. After a successful build it also runs
        static analysis, configuration checks (pins, clocks, peripherals) and a
        register-name check, and reports their findings.

        Builds run in a private copy of the project (the shadow workspace), so
        they never touch the user's files and need no approval. Flashing a board
        is separate and always needs approval. `confirmed` is ignored."""
        if not self.project_id:
            return "ERROR: No project is associated with this run; cannot build."
        if getattr(self, "user_confirmed_action", "") == "build":
            self.user_confirmed_action = ""
        return self._run_build_and_checks()

    def _staged_changes(self) -> dict[str, str | None]:
        """This run's unapproved edits: path -> new content (None = deleted)."""
        return {
            path: (meta or {}).get("content", "") if path in self.files else None
            for path in set(self.files) | set(self.baseline)
            for meta in [self.files.get(path)]
            if (meta or {}).get("content") != (self.baseline.get(path) or {}).get("content")
        }

    def changed_source_paths(self) -> list[str]:
        from agent.verification import is_source

        return sorted(p for p, content in self._staged_changes().items() if content is not None and is_source(p))

    def source_signature(self) -> str:
        import hashlib

        digest = hashlib.sha256()
        for path in sorted(self.files):
            digest.update(path.encode())
            digest.update(str((self.files[path] or {}).get("content", "")).encode())
        return digest.hexdigest()

    def needs_build(self) -> bool:
        """True when this run changed sources that no build has seen yet."""
        return bool(self.changed_source_paths()) and self._built_signature != self.source_signature()

    def _run_build_and_checks(self) -> str:
        from services import hardware

        staged = self._staged_changes()
        try:
            shadow = hardware.prepare_shadow_workspace(self.project_id, staged)
        except OSError as exc:
            return f"ERROR: could not prepare the build folder: {exc}"
        result = hardware.build_project(self.project_id, workspace=shadow)
        # Persist the real output so read_build_output() reflects this build.
        self.build_output = result.output or ""
        self._built_signature = self.source_signature()
        self.ledger.invalidate_after_edit()
        if result.success:
            self.ledger.record("compiled", "passed", f"PlatformIO build succeeded in {result.duration_s}s.",
                               {"firmware_path": str(result.firmware_path or "")})
            self._firmware_path = str(result.firmware_path or "")
        else:
            self.ledger.record("compiled", "failed", f"PlatformIO build failed (exit {result.returncode}).")
        report = self._build_report(result)
        if result.success:
            report += "\n\n" + self._post_build_checks(Path(shadow) if shadow else None)
        return report

    def _post_build_checks(self, workspace) -> str:
        """Static analysis, configuration and register checks on this run's code."""
        from services.config_checks import render_config_report, run_config_checks
        from services.static_analysis import render_static_report, run_cppcheck

        sections = []
        changed = [p for p in self.changed_source_paths() if not p.endswith("platformio.ini")]
        if workspace is not None and changed:
            static = run_cppcheck(Path(workspace), changed)
        else:
            static = {"status": "skipped", "issues": [], "detail": "No changed C/C++ sources."}
        self.ledger.record("static_checked", static["status"], static["detail"], {"issues": static["issues"][:50]})
        sections.append(render_static_report(static))

        config = run_config_checks(self.files, self.device, self.research_state)
        mcu = str(getattr(self.device, "mcu", "") or "")
        if mcu:
            try:
                from boards.registers import check_code

                code = "\n".join(
                    str((self.files.get(p) or {}).get("content", "")) for p in changed
                )
                registers = check_code(mcu, code)
            except Exception as exc:  # noqa: BLE001 — a missing SVD must not break the build report
                registers = {"status": "skipped", "issues": [], "detail": str(exc)}
            if registers["status"] != "skipped":
                config["issues"] = list(config.get("issues", [])) + registers["issues"]
                config.setdefault("checked", []).append("register names (" + registers["detail"].rstrip(".") + ")")
                rank = {"skipped": 0, "passed": 1, "warnings": 2, "failed": 3}
                if rank[registers["status"]] > rank.get(config["status"], 0):
                    config["status"] = registers["status"]
        detail = "; ".join(config.get("checked", [])) or config.get("detail", "")
        self.ledger.record("config_checked", config["status"], detail, {"issues": config.get("issues", [])[:50]})
        sections.append(render_config_report(config))
        if any(item.get("severity") == "error" for item in static["issues"] + config.get("issues", [])):
            sections.append("Fix the errors above, then build() again.")
        return "\n\n".join(sections)


    # A failed build may be fixed and rebuilt this many times in one run
    # before the agent must stop and ask the user.
    MAX_FIX_ROUNDS = 3

    def _build_report(self, result) -> str:
        from services.build_diagnostics import parse_build_output, summarize_build

        status = "SUCCESS" if result.success else f"FAILED (exit {result.returncode})"
        fw = f"\nFirmware: {result.firmware_path}" if result.firmware_path else ""
        report = summarize_build(success=result.success, output=result.output or "", files=self.files)
        text = f"Build {status} in {result.duration_s}s.{fw}\n\n{report}".rstrip()
        if result.success:
            self._failed_builds = 0
            self._last_failure_signature = None
            return text
        signature = parse_build_output(result.output or "").signature
        repeated = bool(signature) and signature == self._last_failure_signature
        self._failed_builds += 1
        self._last_failure_signature = signature
        if repeated or self._failed_builds >= self.MAX_FIX_ROUNDS:
            reason = (
                "the same errors came back after your last fix"
                if repeated else f"the build has now failed {self._failed_builds} times in a row"
            )
            text += (
                f"\n\nSTOP: {reason}. Do not build again in this run. Explain the remaining error(s) "
                "to the user in plain words, say what you tried, and ask how they want to proceed."
            )
        return text

    @tool
    def read_serial(self, seconds: int = 5, expect: str = "") -> str:
        """Read the board's live serial output for a few seconds (after flashing, to check it runs).

        Uses the port open in the Serial tab, or the only connected serial port.
        Opening a port usually resets Arduino/ESP boards, so startup messages
        appear. Read-only; it never sends anything to the board.

        expect: optional checks on the output, one per line: text that must
        appear, /regex/, "!text" that must not appear, "text x3" for at least
        3 times. The result says which were met."""
        import time as _time

        from services.serial_monitor import SerialError, list_ports, manager

        seconds = max(1, min(int(seconds or 5), 20))
        open_ports = manager.open_ports()
        opened_here = False
        if open_ports:
            port = next(iter(open_ports))
        else:
            ports = [p["port"] for p in list_ports()]
            if not ports:
                return "No serial port found. The board is not connected over USB serial (an ST-Link alone has no serial output unless the board exposes its virtual COM port)."
            if len(ports) > 1:
                return "Several serial ports are connected (" + ", ".join(ports) + "). Ask the user to pick one in the Serial tab and connect, then call read_serial again."
            port = ports[0]
            ini = (self.files.get("platformio.ini") or {}).get("content", "")
            match = _re.search(r"^\s*monitor_speed\s*=\s*(\d+)", ini, flags=_re.MULTILINE)
            try:
                manager.open(port, int(match.group(1)) if match else 115200)
            except SerialError as exc:
                return f"ERROR: {exc}"
            opened_here = True
        start = manager.status(port)["lines"]
        _time.sleep(seconds)
        lines = manager.recent(port, limit=120, after_seq=start)
        if opened_here:
            manager.close(port)
        baud = manager.status(port)["baud"]
        if not lines:
            return (f"No serial output on {port} at {baud} baud in {seconds} s. Check the baud rate matches "
                    "Serial.begin / the UART init, that the firmware prints, and that TX/RX are wired to this port.")
        text = "\n".join(line["text"] for line in lines)
        verdict = ""
        if expect.strip():
            from services.serial_expect import check_output, render_check

            try:
                verdict_data = check_output(text, expect)
            except ValueError as exc:
                return f"ERROR: {exc}"
            verdict = "\n\n" + render_check(verdict_data)
        if self._flashed_signature and self._flashed_signature == self.source_signature():
            if expect.strip():
                self.ledger.record(
                    "serial_observed", "passed" if verdict_data["passed"] else "failed",
                    f"{len(lines)} line(s) from {port} at {baud} baud after flashing this run's firmware; "
                    f"{len(verdict_data['met'])} of {len(verdict_data['met']) + len(verdict_data['unmet'])} "
                    "expected output check(s) met.",
                    {"expect": verdict_data},
                )
            else:
                self.ledger.record(
                    "serial_observed", "passed",
                    f"{len(lines)} line(s) from {port} at {baud} baud after flashing this run's firmware. "
                    "Check that they show the expected behaviour.",
                )
        if len(text) > 4000:
            text = "...\n" + text[-4000:]
        return f"Serial output from {port} at {baud} baud ({len(lines)} lines in {seconds} s):\n{text}{verdict}"

    @tool
    def simulate(self, seconds: float = 1.0, expect: str = "") -> str:
        """Run this run's built firmware in the Renode simulator (no board
        needed) and return its UART output and where the CPU ended.

        seconds: simulated time to run, up to 10. expect: optional output
        checks, as for read_serial (one per line: text, /regex/, "!text",
        "text x3"). Builds first if the code changed. Use it after a build when
        the firmware prints on a UART, to check it starts and runs."""
        from services import simulation

        mcu = self._target_mcu()
        reason = simulation.availability(mcu)
        if reason:
            self.ledger.record("simulated", "skipped", reason)
            return f"Simulation not available: {reason}"
        if self.needs_build() or not getattr(self, "_firmware_path", ""):
            report = self._run_build_and_checks()
            if self.ledger.status("compiled") != "passed" and self.ledger.status("compiled") != "warnings":
                return "The build failed, so there is nothing to simulate.\n\n" + report
        result = simulation.run_firmware(self._firmware_path, mcu, seconds, cpu_hz=self._target_cpu_hz())
        text = simulation.render_result(result)
        verdict_data = None
        if expect.strip() and result.status in {"passed", "failed"}:
            from services.serial_expect import check_output, render_check

            try:
                verdict_data = check_output(result.output, expect)
            except ValueError as exc:
                return f"ERROR: {exc}"
            text += "\n\n" + render_check(verdict_data)
        if result.status in {"passed", "failed"}:
            ok = result.status == "passed" and (verdict_data is None or verdict_data["passed"])
            status = "passed" if ok else "failed"
            if ok and ((result.unmodelled and not result.output) or result.limited):
                status = "warnings"
            detail = result.detail
            if verdict_data is not None:
                total = len(verdict_data["met"]) + len(verdict_data["unmet"])
                detail += f" {len(verdict_data['met'])} of {total} expected output check(s) met."
            self.ledger.record("simulated", status, detail, {
                "pc": result.pc_symbol, "uart_lines": len(result.output.splitlines()),
                "unmodelled": result.unmodelled, **({"expect": verdict_data} if verdict_data else {}),
            })
        else:
            self.ledger.record("simulated", "skipped", result.detail)
        return text

    @tool
    def inspect_firmware(self, stop_at: str = "", read: str = "", seconds: float = 0.5, target: str = "simulation") -> str:
        """Debugger snapshot (read-only): where the CPU is, backtrace, registers,
        locals, and values you ask for. Decodes HardFaults to the faulting line.

        stop_at: a function ("HAL_UART_Init") or "file.c:42" to run to; empty =
        stop after `seconds` of running. read: comma-separated values to read:
        variables ("huart1.Init.BaudRate"), peripheral registers
        ("USART1->BRR"), or memory ("0x20000000:4"). target: "simulation"
        (Renode, no board, default) or "board" (the connected board over
        ST-Link; asks the user first, and needs this run's firmware flashed).
        Never writes to the target."""
        from services import debug_probe

        reads = [r.strip() for r in _re.split(r"[,\n]", read or "") if r.strip()]
        # A bare number is not a place to stop: models sometimes pass the
        # seconds here. Treat it as "stop after that long".
        stop_at = str(stop_at or "").strip()
        if _re.fullmatch(r"\d+(\.\d+)?", stop_at):
            seconds = float(stop_at) or seconds
            stop_at = ""
        mcu = self._target_mcu()
        on_board = (target or "").strip().lower() in {"board", "hardware", "device"}
        if on_board:
            if not self._flashed_signature or self._flashed_signature != self.source_signature():
                return ("The board does not run this code yet: flash it first (with the user's approval), "
                        "or use target=\"simulation\".")
            if getattr(self, "user_confirmed_action", "") != "debug":
                raise ConfirmActionException(
                    action="debug",
                    question="The agent wants to halt the board briefly to read its registers and memory "
                             "(read-only). Allow the debugger to connect to the board?",
                )
            self.user_confirmed_action = ""
            result = debug_probe.inspect_hardware(self._firmware_path, self.target_board_id or "", mcu,
                                                  probe=self.probe or "ST-Link V2", stop_at=stop_at, read=reads)
            return debug_probe.render(result, "board")
        if self.needs_build() or not self._firmware_path:
            report = self._run_build_and_checks()
            if self.ledger.status("compiled") not in {"passed", "warnings"}:
                return "The build failed, so there is nothing to debug.\n\n" + report
        result = debug_probe.inspect_simulation(self._firmware_path, mcu, stop_at=stop_at,
                                                after_seconds=seconds, read=reads)
        if result.fault:
            where = result.fault.get("faulting_line") or result.fault.get("faulting_function") or "unknown"
            self.ledger.record("simulated", "failed",
                               f"{result.fault.get('exception', 'Fault')} in simulation at {where}.",
                               {"fault": result.fault})
        return debug_probe.render(result, "simulation")

    def _target_cpu_hz(self) -> int:
        """The board's CPU clock (f_cpu_hz) or 0 when unknown."""
        hz = getattr(self.device, "f_cpu_hz", None)
        if not hz and self.target_board_id:
            from boards.registry import registry

            target = registry.get(self.target_board_id)
            hz = getattr(target, "f_cpu_hz", None) if target else None
        try:
            return int(hz or 0)
        except (TypeError, ValueError):
            return 0

    def _target_mcu(self) -> str:
        mcu = str(getattr(self.device, "mcu", "") or "")
        if not mcu and self.target_board_id:
            from boards.registry import registry

            target = registry.get(self.target_board_id)
            mcu = str(getattr(target, "mcu", "") or "") if target else ""
        return mcu

    @tool
    def flash(self, confirmed: bool = False) -> str:
        """Flash the built firmware to a connected STM32 (Blue Pill) over ST-Link.

        Builds first if needed. If no board is connected this returns a clear
        'no device' message rather than failing.

        Always requires an explicit user approval for this specific flash. The
        session auto-approve toggle intentionally does not cover programming
        physical hardware. The `confirmed` argument is retained for compatibility
        but ignored because the model cannot grant itself permission."""
        if not self.project_id:
            return "ERROR: No project is associated with this run; cannot flash."
        if getattr(self, "user_confirmed_action", "") != "flash":
            raise ConfirmActionException(
                action="flash",
                question="The agent wants to flash firmware to the connected board. Allow the flash to run?",
            )
        # Approval is single-use. A second flash in the same agent run must ask
        # again instead of inheriting permission from the first hardware write.
        self.user_confirmed_action = ""
        from services import hardware

        result = hardware.flash_project(self.project_id, probe=self.probe)
        if result.flashed:
            self._flashed_signature = self.source_signature()
            return f"Flash SUCCESS.\n\n{(result.output or '').strip()[-2000:]}"
        if result.reason == "no_device":
            return f"No device connected — nothing was flashed. {result.output}".strip()
        return f"Flash FAILED ({result.reason}, exit {result.returncode}).\n\n{(result.output or '').strip()[-2000:]}"

    @tool
    def lookup_register(self, query: str) -> str:
        """Look up the project MCU's registers in its CMSIS-SVD file.

        query: a peripheral ("USART1"), a register ("USART1->BRR",
        "RCC_APB2ENR") or a bit ("USART_CR1_UE"). Returns base addresses,
        offsets, reset values and bit fields for THIS part. Use it before
        writing register-level code instead of recalling addresses."""
        mcu = str(getattr(self.device, "mcu", "") or "")
        if not mcu and self.target_board_id:
            from boards.registry import registry

            target = registry.get(self.target_board_id)
            mcu = str(getattr(target, "mcu", "") or "") if target else ""
        if not mcu:
            return "No board is selected for this project, so there is no register file to look in."
        from boards.registers import lookup

        return lookup(mcu, query)

    @tool
    def remember(self, text: str, kind: str = "decision") -> str:
        """Save a short note about this project for future sessions.

        kind: decision (a choice made, e.g. "Debug UART is USART2 on PA2/PA3"),
        issue (a known problem not yet fixed), fact (something learned about
        the hardware), or preference (how the user wants things done).
        Save only things that will matter later; one fact per call."""
        if not self.project_id:
            return "No project is open, so there is nowhere to save this."
        from agent import memory

        try:
            entry = memory.add(str(self.project_id), kind, text, source="agent", run_id=self.ledger.run_id)
        except ValueError as exc:
            return f"ERROR: {exc}"
        return f"Saved to project memory as {entry['kind']} [{entry['id']}]."

    @tool
    def recall(self, query: str = "") -> str:
        """Search this project's memory (decisions, issues, facts, preferences
        saved in earlier sessions). Empty query lists everything active."""
        if not self.project_id:
            return "No project is open."
        from agent import memory

        found = memory.search(str(self.project_id), query, include_resolved=bool(query))
        if not found:
            return "Nothing in project memory" + (f" about '{query}'." if query else " yet.")
        return memory.render(found[:40])

    @tool
    def resolve_memory(self, memory_id: str) -> str:
        """Mark a project-memory entry as resolved (an issue that is now fixed,
        or a decision that no longer applies)."""
        if not self.project_id:
            return "No project is open."
        from agent import memory

        entry = memory.update(str(self.project_id), memory_id.strip(" []"), status="resolved")
        return f"Marked [{entry['id']}] resolved." if entry else f"No memory entry [{memory_id}]."

    @tool
    def find_symbol(self, name: str) -> str:
        """Find where a function, macro, type or global is defined in this
        project's code, with its signature and every place it is used.

        name: an exact name ("app_init") or part of one ("uart_"). Use it
        before editing code that other files depend on."""
        from agent.code_index import index_for

        return index_for(self.files).describe_symbol(name)

    @tool
    def search_code(self, query: str) -> str:
        """Find the project's code by what it does, when you don't know the
        name: "where is the button debounced", "UART receive interrupt".
        Returns the best-matching functions with their lines. For an exact
        name use find_symbol instead."""
        from agent import code_search

        return code_search.render(code_search.search(self.files, query), query)

    @tool
    def file_outline(self, path: str) -> str:
        """List one source file's top-level functions, types, macros and
        globals with line numbers, so you can view_file just the part you need."""
        from agent.code_index import index_for

        return index_for(self.files).describe_outline(path)

    @tool
    def project_map(self) -> str:
        """A compact map of the project's code: each source file with the
        functions, declarations and types it holds."""
        from agent.code_index import index_for

        return index_for(self.files).project_map()

    @tool
    def generate_hal(self, board: str, peripherals: str) -> str:
        """Generate framework-specific firmware scaffolding for the project board.

        STM32 targets receive HAL init files; Arduino targets receive
        src/main.cpp; ESP-IDF targets receive src/main.c. This is the same
        target-aware output as the Embedded Configurator's Generate button.

        Use this for supported peripheral setup rather than inventing register
        initialization. For application behavior, extend the entry file named in
        RULE 1 (src/main.cpp for Arduino; src/main.c for STM32/ESP-IDF).

        Args:
          board:       this project's board REGISTRY ID exactly as given in the
                       board context block (e.g. "esp32dev", "bluepill_f103c8")
                       — NOT a bare family name like "STM32F4" or "F103".
          peripherals: comma-separated peripheral ids to enable. Supported ids:
                       rcc, gpio, usart1, usart2, spi1, i2c1, tim1, adc1, dma, nvic.
                       Example: "rcc, gpio, usart2".
                       (For Arduino/AVR boards rcc/dma/nvic have no framework
                       equivalent and are skipped with a note — the framework
                       configures those itself.)

        The generated files are staged as normal diff proposals for the user to
        Allow/Reject — nothing is written until approved.

        IMPORTANT — board MUST be this project's actual board id, or the generated
        #include / clock / DMA code will be for the wrong MCU family and will not
        compile."""
        from api.routers.hal_codegen import generate_hal_files, SUPPORTED_FAMILIES, UnsupportedFamilyError
        from api.routers.arduino_codegen import generate_arduino_files
        from api.routers.espidf_codegen import generate_espidf_files
        from boards.registry import registry as _registry
        from boards.device import uses_arduino_framework, uses_espidf_framework

        board = (board or "").strip()
        if not board:
            return "ERROR: no board given. Pass this project's board id exactly as shown in the board context block."
        if self.target_board_id and board != self.target_board_id:
            return (
                f"ERROR: refused code generation for '{board}': this project's target "
                f"is '{self.target_board_id}'. Use the exact project board id from RULE 1, "
                "or call select_project_board first when the user explicitly requests a target change."
            )

        ids = [p.strip().lower() for p in peripherals.split(",") if p.strip()]
        if not ids:
            return "ERROR: no peripherals given. Pass a comma-separated list, e.g. \"rcc, gpio, usart2\"."

        peripheral_dicts = [{"id": pid, "label": pid.upper(), "mode": "", "params": {}} for pid in ids]
        device = _registry.get(board)
        try:
            if uses_arduino_framework(device):
                generated = generate_arduino_files(board=board, peripherals=peripheral_dicts)
            elif uses_espidf_framework(device):
                generated = generate_espidf_files(board=board, peripherals=peripheral_dicts)
            else:
                generated = generate_hal_files(
                    board=board, peripherals=peripheral_dicts,
                    pin_assignments=getattr(self, "pin_assignments", None) or [],
                )
        except UnsupportedFamilyError as exc:
            return f"ERROR: {exc}"
        except Exception as exc:  # noqa: BLE001 — surface generation errors to the model
            return f"ERROR: firmware generation failed: {exc}"

        if not generated:
            return (
                f"No files generated for peripherals {ids}. None matched a known "
                "template (rcc, gpio, usart1, usart2, spi1, i2c1, tim1, adc1, dma, nvic)."
            )

        # Stage each file into the working set so it flows through the standard
        # proposal/Allow-Reject diff path, exactly like write_file does.
        for rel_path, content in generated.items():
            language = "cpp" if rel_path.endswith((".cpp", ".ino")) else "c"
            self.files[rel_path] = {"language": language, "content": content}

        paths = ", ".join(sorted(generated))
        message = (
            f"Generated {len(generated)} framework-specific file(s) for {board} "
            f"({', '.join(ids)}): {paths}. Staged as diff proposals for approval."
        )
        bus_ids = [pid for pid in ids if pid.startswith(("usart", "uart", "i2c", "spi"))]
        if bus_ids and not (uses_arduino_framework(device) or uses_espidf_framework(device)):
            if "src/hal/msp_init.c" in generated:
                message += (
                    " src/hal/msp_init.c already turns on the peripheral clocks and sets the "
                    "UART/I2C/SPI pins (HAL_*_MspInit). Do not write those callbacks yourself."
                )
            else:
                message += (
                    " No pin setup was generated for this family: write HAL_*_MspInit for "
                    f"{', '.join(bus_ids)} (peripheral clock + GPIO alternate function)."
                )
        return message


# ---------------------------------------------------------------------------
# Phase 1 — WIRING toolbox
# ---------------------------------------------------------------------------


class WiringToolbox(Toolbox):
    """Place components and wire their pins to satisfy the problem statement."""

    @tool
    def list_catalogue(self) -> str:
        """List every component type available in the catalogue to place."""
        lines = []
        for slug, definition in self.catalogue.items():
            pins = ", ".join(f"{p.name}:{p.role}" for p in definition.pins)
            lines.append(f"  {slug} — {definition.name} ({definition.category}); pins: {pins}")
        return "Catalogue:\n" + "\n".join(lines)

    @tool
    def place_component(self, slug: str, name: str = "", x: int = 480, y: int = 280) -> str:
        """Place a catalogue component on the workbench. slug from list_catalogue."""
        definition = self._definition(slug)
        if not definition:
            return f"Unknown slug '{slug}'. Use list_catalogue for valid slugs."
        # Clamp to the same 1600x1000 canvas the frontend uses.
        cx = max(0, min(int(x), 1600 - definition.width))
        cy = max(0, min(int(y), 1000 - definition.height))
        instance = {
            "id": f"part-{uuid.uuid4()}",
            "definition_id": slug,
            "display_name": name.strip() or definition.name,
            "x": cx,
            "y": cy,
            "rotation": 0,
            "config": {},
        }
        self.workbench["placed_components"].append(instance)
        return f"Placed {instance['display_name']} as [{instance['id']}] at ({cx},{cy})."

    @tool
    def move_component(self, component: str, x: int, y: int) -> str:
        """Move a placed component to a new (x, y) position on the canvas."""
        c = self._find_component(component)
        if not c:
            return f"No placed component matches '{component}'."
        definition = self._definition(c.get("definition_id", ""))
        w = definition.width if definition else 140
        h = definition.height if definition else 100
        c["x"] = max(0, min(int(x), 1600 - w))
        c["y"] = max(0, min(int(y), 1000 - h))
        return f"Moved {c['display_name']} to ({c['x']},{c['y']})."

    @tool
    def rotate_component(self, component: str) -> str:
        """Rotate a placed component 90 degrees clockwise."""
        c = self._find_component(component)
        if not c:
            return f"No placed component matches '{component}'."
        c["rotation"] = (int(c.get("rotation", 0)) + 90) % 360
        return f"Rotated {c['display_name']} to {c['rotation']} degrees."

    @tool
    def rename_component(self, component: str, name: str) -> str:
        """Give a placed component a clearer instance name."""
        c = self._find_component(component)
        if not c:
            return f"No placed component matches '{component}'."
        old = c["display_name"]
        c["display_name"] = name.strip() or old
        return f"Renamed '{old}' to '{c['display_name']}'."

    @tool
    def remove_component(self, component: str) -> str:
        """Remove a placed component and every wire attached to it."""
        c = self._find_component(component)
        if not c:
            return f"No placed component matches '{component}'."
        cid = c["id"]
        self.workbench["placed_components"] = [
            x for x in self.workbench["placed_components"] if x["id"] != cid
        ]
        before = len(self.workbench["wires"])
        self.workbench["wires"] = [
            w for w in self.workbench["wires"]
            if w["from"]["componentId"] != cid and w["to"]["componentId"] != cid
        ]
        dropped = before - len(self.workbench["wires"])
        return f"Removed {c['display_name']} and {dropped} attached wire(s)."

    @tool
    def add_wire(self, from_component: str, from_pin: str, to_component: str, to_pin: str) -> str:
        """Wire one pin to another. Pin names come from describe_component."""
        a = self._find_component(from_component)
        b = self._find_component(to_component)
        if not a:
            return f"No placed component matches '{from_component}'."
        if not b:
            return f"No placed component matches '{to_component}'."
        if not self._pin_exists(a, from_pin):
            return f"{a['display_name']} has no pin '{from_pin}'. Use describe_component."
        if not self._pin_exists(b, to_pin):
            return f"{b['display_name']} has no pin '{to_pin}'. Use describe_component."
        if a["id"] == b["id"] and from_pin == to_pin:
            return "A pin cannot wire to itself."
        # Reject an exact duplicate (either direction).
        for w in self.workbench["wires"]:
            ends = {
                (w["from"]["componentId"], w["from"]["pinName"]),
                (w["to"]["componentId"], w["to"]["pinName"]),
            }
            if ends == {(a["id"], from_pin), (b["id"], to_pin)}:
                return "Those two pins are already wired together."
        wire = {
            "id": f"wire-{uuid.uuid4()}",
            "from": {"componentId": a["id"], "pinName": from_pin},
            "to": {"componentId": b["id"], "pinName": to_pin},
        }
        self.workbench["wires"].append(wire)
        return (
            f"Wired {a['display_name']}.{from_pin} -> {b['display_name']}.{to_pin} "
            f"as [{wire['id']}]."
        )

    @tool
    def remove_wire(self, wire_id: str) -> str:
        """Delete a wire by its id (shown in list_wires)."""
        before = len(self.workbench["wires"])
        self.workbench["wires"] = [w for w in self.workbench["wires"] if w["id"] != str(wire_id)]
        if len(self.workbench["wires"]) == before:
            return f"No wire with id '{wire_id}'."
        return f"Removed wire {wire_id}."


# ---------------------------------------------------------------------------
# Phase 2 — CODING toolbox
# ---------------------------------------------------------------------------


class CodingToolbox(Toolbox):
    """Inspect the finished netlist and write target-specific firmware files."""

    @tool(wants_body=True)
    def write_file(self, path: str) -> str:
        """Replace a code file's content entirely. Use only for a new file or a full rewrite."""
        # Normalize bare filenames: "main.c" -> "src/main.c", "stm32f4xx.h" -> "src/stm32f4xx.h"
        # Only applies to C/H files that have no directory component at all.
        if "/" not in path and "\\" not in path and (path.endswith(".c") or path.endswith(".h")):
            path = "src/" + path
        is_code = path.endswith((".c", ".h", ".cpp", ".hpp", ".cc", ".cxx"))
        # Markdown bodies routinely contain nested ``` code fences (e.g. example
        # C inside the README). The non-greedy fence extractor would truncate at
        # the first inner closing fence, so only unwrap a markdown body when it is
        # a single clean outer fence; otherwise keep the raw body.
        if path.endswith(".md"):
            content = _extract_markdown_body(self.call_body)
        else:
            content = _extract_fenced_code(self.call_body)
        existing = self.files.get(path)

        # Deterministic framework safety: prompt instructions alone are not
        # enough to stop an ESP project from accepting hallucinated STM32 HAL.
        if self.target_board_id and path.startswith("src/"):
            from boards.device import uses_arduino_framework, uses_espidf_framework
            from boards.registry import registry

            target = registry.get(self.target_board_id)
            stm32_markers = (
                "HAL_Init(", "__HAL_RCC_", "STM32Cube", "stm32f", "stm32g",
                "stm32h", "stm32l", "stm32u", "stm32w", "stm32c", "stm32n",
            )
            lowered = content.casefold()
            if target and target.arch != "arm-stm32" and any(
                marker.casefold() in lowered for marker in stm32_markers
            ):
                return (
                    f"ERROR: refused STM32 HAL code for project board {target.label} "
                    f"({target.id}, {target.family}). Write firmware for the project's "
                    "authoritative framework instead."
                )
            if target and uses_arduino_framework(target) and path == "src/main.c":
                return (
                    f"ERROR: {target.label} uses the Arduino framework, whose entry point "
                    "must be src/main.cpp (setup()/loop()), not src/main.c."
                )
            if target and uses_espidf_framework(target) and (
                "void setup(" in lowered
                or "void loop(" in lowered
                or "#include <arduino.h>" in lowered
            ):
                return (
                    f"ERROR: {target.label} uses ESP-IDF. Write src/main.c with app_main() "
                    "and ESP-IDF APIs, not an Arduino sketch."
                )

        # Guard 1: never write an empty body — that would silently blank a file.
        if not content:
            return (
                f"ERROR: refused to write empty content to {path}. "
                "Put the full file body in a ``` fenced block after the CALL line."
            )

        # Guard 2: a C/H write must actually look like C, not explanatory prose.
        # This is the core fix for 'random agent text overwrote main.c'.
        if is_code and not _looks_like_c(content, is_header=path.endswith(".h")):
            return (
                f"ERROR: that body does not look like C source, so I did not write {path}. "
                "If you meant to explain something, just say it in plain text (no tool call). "
                "To save code, put real C inside a ```c fence after CALL write_file."
            )

        # Guard 3: don't let a full rewrite quietly shrink an existing file to a
        # stub. A 95%+ size drop on a non-trivial file is almost always the model
        # truncating; force it through file_edit instead.
        if is_code and existing:
            old = existing.get("content", "")
            if len(old) > 400 and len(content) < len(old) * 0.5:
                return (
                    f"ERROR: refused to shrink {path} from {len(old)} to {len(content)} bytes via write_file. "
                    "A full rewrite must contain the COMPLETE file. To change part of it, use file_edit, "
                    "or re-send the entire file (every function, every include) with write_file."
                )

        if path.endswith(".md"):
            language = "markdown"
        elif path.endswith((".cpp", ".hpp", ".cc", ".cxx")):
            language = "cpp"
        else:
            language = "c"
        if existing is not None:
            language = existing.get("language", language)
            
        # Auto-inject SysTick_Handler only when code uses the STM32 HAL
        # (HAL_Init present). Avoids duplicate symbol errors with custom RTOS.
        if path.endswith(".c") and "SysTick_Handler" not in content and "HAL_Init" in content:
            content = content.rstrip() + "\n\nvoid SysTick_Handler(void) {\n    HAL_IncTick();\n}\n"
            
        self.files[path] = {"language": language, "content": content}
        return f"Successfully wrote {len(content)} bytes to {path}."

    @tool
    def list_files(self) -> str:
        """List all files in the current project workspace."""
        if not self.files:
            return "The project workspace is empty."
        lines = []
        for path in sorted(self.files.keys()):
            size = len(self.files[path].get("content", ""))
            lang = self.files[path].get("language", "c")
            lines.append(f"  - {path} ({size} bytes, language: {lang})")
        return "Files in workspace:\n" + "\n".join(lines)

    @tool
    def search_libraries(self, query: str = "", category: str = "") -> str:
        """Search the embedded library registry by name, description, author, or category."""
        from services.library_service import search_registry
        matches = search_registry(query=query, category=category)[:20]
        if not matches:
            return "No matching libraries were found."
        return "Available libraries:\n" + "\n".join(
            f"- {item['id']}: {item['name']} ({item.get('category', 'Other')}) — {item.get('description', '')}"
            for item in matches
        )

    @tool
    def list_installed_libraries(self) -> str:
        """List libraries currently declared in this project's platformio.ini."""
        from services.library_service import _get_lib_deps
        ini = self.files.get("platformio.ini", {}).get("content", "")
        deps = _get_lib_deps(ini)
        return "Installed library dependencies:\n" + "\n".join(f"- {dep}" for dep in deps) if deps else "No external libraries are installed."

    @tool
    def install_library(self, library_id: str = "", git_url: str = "") -> str:
        """Install a registry library or Git library URL by adding it to platformio.ini lib_deps."""
        from services.library_service import get_library, _get_lib_deps, _set_lib_deps
        dep_name = git_url.strip()
        if library_id.strip():
            library = get_library(library_id.strip())
            if not library:
                return f"ERROR: Library '{library_id}' was not found. Use search_libraries first."
            dep_name = library.get("pio_name") or ""
            if not dep_name:
                return library.get("note", f"{library['name']} is bundled with the selected framework; no installation is needed.")
        if not dep_name:
            return "ERROR: Provide a library_id or git_url."
        meta = self.files.setdefault("platformio.ini", {"language": "ini", "content": ""})
        deps = _get_lib_deps(meta.get("content", ""))
        if dep_name in deps:
            return f"'{dep_name}' is already installed."
        meta["content"] = _set_lib_deps(meta.get("content", ""), deps + [dep_name])
        return f"Installed '{dep_name}' in platformio.ini. PlatformIO will download it during the next build."

    @tool
    def uninstall_library(self, library_id: str) -> str:
        """Uninstall a library by removing its registry package from platformio.ini lib_deps."""
        from services.library_service import get_library, _get_lib_deps, _set_lib_deps
        library = get_library(library_id.strip())
        dep_name = library.get("pio_name") if library else library_id.strip()
        meta = self.files.get("platformio.ini")
        if not meta:
            return "ERROR: platformio.ini does not exist."
        deps = _get_lib_deps(meta.get("content", ""))
        if dep_name not in deps:
            return f"'{dep_name}' is not installed."
        meta["content"] = _set_lib_deps(meta.get("content", ""), [dep for dep in deps if dep != dep_name])
        return f"Uninstalled '{dep_name}' from platformio.ini."

    @tool
    def read_project_config(self) -> str:
        """Read the complete PlatformIO project configuration used for build, upload, debug, and libraries."""
        content = self.files.get("platformio.ini", {}).get("content", "")
        return f"platformio.ini:\n{content}" if content else "platformio.ini is missing."

    @tool
    def set_project_config(self, section: str, key: str, value: str) -> str:
        """Set any PlatformIO configuration option, such as board, framework, upload_protocol, debug_tool, monitor_speed, or build_flags."""
        import configparser
        import io
        meta = self.files.setdefault("platformio.ini", {"language": "ini", "content": ""})
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            parser.read_string(meta.get("content", "") or "[platformio]\n")
        except configparser.Error as exc:
            return f"ERROR: platformio.ini could not be parsed: {exc}"
        target = section.strip().strip("[]") or "platformio"
        if not parser.has_section(target):
            parser.add_section(target)
        parser.set(target, key.strip(), value.strip())
        output = io.StringIO()
        parser.write(output, space_around_delimiters=True)
        meta["content"] = output.getvalue()
        return f"Set [{target}] {key.strip()} = {value.strip()}."

    @tool
    def remove_project_config(self, section: str, key: str) -> str:
        """Remove a PlatformIO configuration option from a section."""
        import configparser
        import io
        meta = self.files.get("platformio.ini")
        if not meta:
            return "ERROR: platformio.ini is missing."
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            parser.read_string(meta.get("content", ""))
        except configparser.Error as exc:
            return f"ERROR: platformio.ini could not be parsed: {exc}"
        target = section.strip().strip("[]")
        if not parser.has_section(target) or not parser.remove_option(target, key.strip()):
            return f"No option '{key}' exists in [{target}]."
        output = io.StringIO()
        parser.write(output, space_around_delimiters=True)
        meta["content"] = output.getvalue()
        return f"Removed '{key}' from [{target}]."

    @tool
    def get_board_details(self, board_id: str) -> str:
        """Get complete target metadata and available pin data for one board registry id."""
        import json
        from boards.registry import registry
        device = registry.get(board_id.strip())
        if not device:
            return f"ERROR: Unknown board '{board_id}'. Use list_supported_boards first."
        return json.dumps(device.model_dump(), indent=2)

    @tool
    def select_project_board(self, board_id: str) -> str:
        """Select and persist the project's target board, then stage its matching PlatformIO configuration."""
        if not self.project_id or not self.user_id:
            return "ERROR: This agent run is not associated with an authenticated project."
        from boards.registry import registry
        from db.session import db_session
        from services.hardware import configure_project_environment
        from services.library_service import _get_lib_deps
        device = registry.get(board_id.strip())
        if not device:
            return f"ERROR: Unknown board '{board_id}'. Use list_supported_boards first."
        # Respect run-level auto-approve: when the agent is running in an
        # interactive IDE session (auto_approve=False) we should not persist
        # project-level configuration changes automatically. Instead return
        # a suggestion and stage the platformio.ini in-memory so the user can
        # review and accept it explicitly. When auto_approve is True the
        # selection is applied immediately (for automated flows or research).
        staged_generated = None
        try:
            with db_session(str(self.user_id)) as session:
                # Generate the platformio.ini content but don't commit unless
                # auto_approve is enabled.
                configured, generated, _path = configure_project_environment(
                    str(self.project_id),
                    device.id,
                    session=session,
                )
                staged_generated = generated
                if getattr(self, "auto_approve", False):
                    session.commit()
        except Exception:
            # If environment generation fails, still allow the agent to
            # propose the board id as a suggestion.
            configured = device

        self.target_board_id = device.id
        # Stage the generated platformio.ini in the agent's in-memory file set
        # so the UI can show the exact changes proposed by the agent.
        if staged_generated is not None:
            self.files["platformio.ini"] = {"language": "ini", "content": staged_generated}

        if getattr(self, "auto_approve", False):
            deps = _get_lib_deps(staged_generated or "")
            return f"Selected {configured.label} ({configured.id}) and updated the root platformio.ini while preserving {len(deps)} library dependency/dependencies."
        # Interactive suggestion path — do not persist or commit.
        return f"Suggested {device.label} ({device.id}) as the project target. Run the 'select_project_board' tool with auto-approve enabled or apply from the UI to persist this choice."

    @tool
    def detect_connected_board(self) -> str:
        """Detect connected hardware and return target candidates for this project."""
        import json
        from services.hardware import auto_detect_board
        result = auto_detect_board(str(self.project_id) if self.project_id else None)
        return json.dumps(result.model_dump(), indent=2)

    @tool
    def view_file(self, path: str, start_line: int = 1, end_line: int = -1) -> str:
        """View the content of a file in the workspace. Optionally specify start_line and end_line (1-indexed, inclusive) to read specific parts."""
        if "/" not in path and "\\" not in path and (path.endswith(".c") or path.endswith(".h")):
            path = "src/" + path
            
        file_meta = self.files.get(path)
        if file_meta is None:
            return f"ERROR: File '{path}' not found. Use list_files to see available files."
            
        content = file_meta.get("content", "")
        lines = content.splitlines()
        total_lines = len(lines)
        
        if end_line == -1 or end_line > total_lines:
            end_line = total_lines
            
        if start_line < 1:
            start_line = 1
            
        if start_line > total_lines:
            return f"File '{path}' only has {total_lines} lines. Cannot read starting from line {start_line}."
            
        selected_lines = lines[start_line - 1 : end_line]
        formatted = []
        for idx, line in enumerate(selected_lines, start=start_line):
            formatted.append(f"{idx:4d}: {line}")
            
        header = f"File: {path} (Showing lines {start_line} to {end_line} of {total_lines} total lines):\n"
        return header + "\n".join(formatted)

    @tool
    def create_file(self, path: str, content: str = "") -> str:
        """Create a new file in the workspace with optional initial content."""
        if "/" not in path and "\\" not in path and (path.endswith(".c") or path.endswith(".h")):
            path = "src/" + path
            
        if path in self.files:
            return f"ERROR: File '{path}' already exists. Use write_file or file_edit to modify it."
            
        language = "markdown" if path.endswith(".md") else ("c" if (path.endswith(".c") or path.endswith(".h")) else "text")
        self.files[path] = {"language": language, "content": content}
        return f"Successfully created file '{path}' ({len(content)} bytes)."

    @tool
    def delete_file(self, path: str, confirmed: bool = False) -> str:
        """Stage a file deletion. Auto-approve may accept it; otherwise ask first.

        The `confirmed` argument is ignored. Model-supplied arguments cannot
        grant permission; explicit user confirmation or session auto-approve can.
        """
        if "/" not in path and "\\" not in path and (path.endswith(".c") or path.endswith(".h")):
            path = "src/" + path
            
        if path not in self.files:
            return f"ERROR: File '{path}' not found."
            
        is_confirmed = self.auto_approve or getattr(self, "user_confirmed", False)
        if not is_confirmed:
            raise AskUserException(
                question=f"Are you sure you want to delete the file '{path}'? This action cannot be undone.",
                options=["Yes", "No"]
            )
            
        del self.files[path]
        return f"Successfully deleted file '{path}'."

    @tool
    def copy_file(self, src: str, dest: str) -> str:
        """Copy a file from src to dest in the workspace."""
        if "/" not in src and "\\" not in src and (src.endswith(".c") or src.endswith(".h")):
            src = "src/" + src
        if "/" not in dest and "\\" not in dest and (dest.endswith(".c") or dest.endswith(".h")):
            dest = "src/" + dest
            
        if src not in self.files:
            return f"ERROR: Source file '{src}' not found."
            
        self.files[dest] = {
            "language": self.files[src].get("language", "c"),
            "content": self.files[src].get("content", "")
        }
        return f"Successfully copied '{src}' to '{dest}'."

    @tool
    def move_file(self, src: str, dest: str) -> str:
        """Move or rename a file from src to dest in the workspace."""
        if "/" not in src and "\\" not in src and (src.endswith(".c") or src.endswith(".h")):
            src = "src/" + src
        if "/" not in dest and "\\" not in dest and (dest.endswith(".c") or dest.endswith(".h")):
            dest = "src/" + dest
            
        if src not in self.files:
            return f"ERROR: Source file '{src}' not found."
            
        self.files[dest] = {
            "language": self.files[src].get("language", "c"),
            "content": self.files[src].get("content", "")
        }
        del self.files[src]
        return f"Successfully moved/renamed '{src}' to '{dest}'."

    @tool(wants_body=True)
    def file_edit(self, path: str, old: str = "", new: str = "") -> str:
        """Edit part of a file: keep one unchanged context line above and below the change.

        Two ways to call it. Inline, for a short single-line fix:
            CALL file_edit("src/main.c", "old context+line", "new context+line")
        Or paired, best for multi-line edits — put TWO ``` blocks after the CALL,
        first the before block, then the after block (repeat for more sites):
            CALL file_edit("src/main.c")
            ```c
            <context line>
            <original lines>
            <context line>
            ```
            ```c
            <context line>
            <changed lines>
            <context line>
            ```
        The before block must match the file exactly and uniquely — include
        enough surrounding lines that it appears only once.
        """
        meta = self.files.get(path)
        if meta is None:
            return f"No file '{path}'. Use list_files."

        # Inline form takes priority when old/new were given as args; otherwise
        # parse the ``` fence pairs the agent captured after the CALL line.
        if old or new:
            edits = [editmatch.Edit(old=old, new=new)]
        else:
            edits, parse_err = editmatch.parse_edits(self.call_body or "")
            if parse_err is not None:
                return f"ERROR: {parse_err}"

        original_content = meta["content"]
        content, results = editmatch.apply_all(original_content, edits)
        applied = [r for r in results if r.applied]
        failed = next((r for r in results if r.error is not None), None)

        if failed is not None:
            if applied:
                meta["content"] = content
            done = f"{len(applied)} edit(s) applied; " if applied else ""
            return f"ERROR: {done}edit #{len(applied) + 1} failed: {failed.error}"

        meta["content"] = content
        
        # Calculate unified diff
        import difflib
        diff_lines = list(difflib.unified_diff(
            original_content.splitlines(),
            content.splitlines(),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            lineterm=""
        ))
        diff_text = "\n".join(diff_lines)
        
        spans = ", ".join(f"L{r.start_line}-{r.end_line}" for r in applied)
        return (
            f"Applied {len(applied)} edit(s) to {path} ({spans}).\n\n"
            f"=== Unified Diff ===\n"
            f"{diff_text}\n"
            f"===================="
        )

    @tool
    def grep_search(self, query: str) -> str:
        """Search for a regular expression or plain-text query across all files in the workspace. Returns matching lines with line numbers."""
        import re
        try:
            pattern = re.compile(query, re.IGNORECASE)
        except re.error as exc:
            return f"ERROR: Invalid regex pattern: {exc}"
            
        matches = []
        for path, file_meta in self.files.items():
            content = file_meta.get("content", "")
            lines = content.splitlines()
            for line_idx, line in enumerate(lines, start=1):
                if pattern.search(line):
                    matches.append(f"  - {path}:{line_idx}: {line.strip()}")
                    
        if not matches:
            return f"No matches found for query: '{query}'"
            
        return f"Found {len(matches)} match(es) for query '{query}':\n" + "\n".join(matches[:50])

    @tool
    def sed_replace(self, path: str, pattern: str, replacement: str) -> str:
        """Perform a regex-based search and replace inside a specific file. Returns a unified diff of the change."""
        import re
        import difflib
        
        if "/" not in path and "\\" not in path and (path.endswith(".c") or path.endswith(".h")):
            path = "src/" + path
            
        file_meta = self.files.get(path)
        if file_meta is None:
            return f"ERROR: File '{path}' not found."
            
        original_content = file_meta.get("content", "")
        
        try:
            compiled_pattern = re.compile(pattern)
        except re.error as exc:
            return f"ERROR: Invalid regex pattern: {exc}"
            
        new_content, count = compiled_pattern.subn(replacement, original_content)
        
        if count == 0:
            return f"No replacements made in '{path}' using pattern '{pattern}'."
            
        diff_lines = list(difflib.unified_diff(
            original_content.splitlines(),
            new_content.splitlines(),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            lineterm=""
        ))
        
        file_meta["content"] = new_content
        diff_text = "\n".join(diff_lines)
        return (
            f"Successfully made {count} replacement(s) in '{path}'.\n\n"
            f"=== Unified Diff ===\n"
            f"{diff_text}\n"
            f"===================="
        )

    @tool
    def git_log(self) -> str:
        """Show the Git commit history of the workspace repository."""
        if not self.project_id:
            return "ERROR: Project ID is not set. Cannot access git repository."
        from .git_manager import GitManager
        git_mgr = GitManager(self.project_id)
        return git_mgr.get_log()

    @tool
    def git_diff(self, commit_a: str, commit_b: str) -> str:
        """Show the Git diff between two commits or revisions (e.g. HEAD~1, HEAD)."""
        if not self.project_id:
            return "ERROR: Project ID is not set. Cannot access git repository."
        from .git_manager import GitManager
        git_mgr = GitManager(self.project_id)
        return git_mgr.get_diff(commit_a, commit_b)

    @tool
    def git_show(self, commit: str) -> str:
        """Show the changes made in a specific Git commit."""
        if not self.project_id:
            return "ERROR: Project ID is not set. Cannot access git repository."
        from .git_manager import GitManager
        git_mgr = GitManager(self.project_id)
        return git_mgr.get_show(commit)

    @tool
    def list_supported_boards(self) -> str:
        """List STM32 families known to the registry — one representative board
        per family — and whether HAL code generation (generate_hal) is available
        for that family yet. Use get_board_details for a specific board's info."""
        from boards.registry import registry
        from api.routers.hal_codegen import is_supported_family

        devices = registry.list()
        if not devices:
            return "No boards found in the registry."

        # Registry.list() can return hundreds of PlatformIO-imported boards —
        # group by family and show one representative per family rather than
        # dumping every board into the model's context.
        by_family: dict[str, list] = {}
        for d in devices:
            by_family.setdefault(d.family, []).append(d)

        lines = [f"Known STM32 families ({len(by_family)}, {len(devices)} total boards):", ""]
        for family in sorted(by_family):
            group = by_family[family]
            rep = min(group, key=lambda d: len(d.id))  # shortest id = usually the well-known one
            codegen = "yes" if is_supported_family(family) else "NOT YET"
            lines.append(
                f"{family} — {len(group)} board(s) — codegen: {codegen}\n"
                f"  e.g. {rep.label} (id: {rep.id}) — {rep.core}, up to {rep.f_cpu_hz // 1_000_000} MHz, "
                f"#include \\\"{rep.hal_header}\\\""
            )
        lines.append(
            "\nTo get one specific board's exact id/details, ask the user which "
            "board (or check the project's board_id) rather than guessing from this list. "
            "When calling generate_hal(board, peripherals), pass the board's exact "
            "registry id, not the family name."
        )
        return "\n\n".join(lines)

    @tool
    def netlist(self) -> str:
        """Show the full netlist: every wire with both endpoints' component + pin role."""
        wires = self.workbench["wires"]
        if not wires:
            return "Netlist is empty — no wires."
        by_id = {c["id"]: c for c in self.workbench["placed_components"]}

        def endpoint(e: dict[str, Any]) -> str:
            c = by_id.get(e["componentId"])
            if not c:
                return f"?.{e['pinName']}"
            definition = self._definition(c.get("definition_id", ""))
            pin = next((p for p in definition.pins if p.name == e["pinName"]), None) if definition else None
            label = pin.label if pin else e["pinName"]
            role = pin.role if pin else "?"
            return f"{c['display_name']}.{label}({role})"

        lines = [f"  {endpoint(w['from'])} <-> {endpoint(w['to'])}" for w in wires]
        return f"Netlist ({len(wires)} connections):\n" + "\n".join(lines)
