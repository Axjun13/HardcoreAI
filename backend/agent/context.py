"""Engineering context: the facts about one agent run, gathered once.

Built at the start of a run from the project's board, its approved pin map
and research decisions, then handed to the router, retrieval, tools and
checks so each of them reads the same facts instead of re-deriving them.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class EngineeringContext:
    project_id: str
    project_name: str = ""
    user_id: str = ""
    # Target, empty when the project has no board yet.
    board_id: str = ""
    board_label: str = ""
    mcu: str = ""
    family: str = ""
    core: str = ""
    arch: str = ""
    framework: str = ""
    hal_header: str = ""
    max_sysclk_hz: int = 0
    flash_bytes: int = 0
    ram_bytes: int = 0
    # Approved pin map and the peripherals it uses (e.g. ["I2C1", "USART2"]).
    pin_assignments: list[dict[str, Any]] = field(default_factory=list)
    peripherals: list[str] = field(default_factory=list)
    components: list[str] = field(default_factory=list)
    component_verifications: list[dict[str, Any]] = field(default_factory=list)
    # Run setup.
    provider: str = ""
    local_model: bool = False
    has_documents: bool = False
    build_log_present: bool = False

    @property
    def has_board(self) -> bool:
        return bool(self.board_id)

    @property
    def is_stm32_hal(self) -> bool:
        return self.arch == "arm-stm32" and self.framework in {"stm32cube", "hal"}

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("component_verifications", None)
        data.pop("user_id", None)
        return data

    def summary(self) -> str:
        """Short fact block for prompts and logs."""
        if not self.has_board:
            return "Target: no board selected yet."
        parts = [
            f"Target: {self.board_label} ({self.board_id}), MCU {self.mcu}, family {self.family}, core {self.core}",
            f"Framework: {self.framework or 'unknown'}",
        ]
        if self.max_sysclk_hz:
            parts.append(f"Max system clock: {self.max_sysclk_hz / 1e6:g} MHz")
        if self.peripherals:
            parts.append("Peripherals in the approved pin map: " + ", ".join(self.peripherals))
        return "\n".join(parts)


def _framework(device) -> str:
    frameworks = list(getattr(device, "frameworks", None) or [])
    return frameworks[0] if frameworks else ""


def peripherals_from_assignments(assignments: list[dict[str, Any]]) -> list[str]:
    """Bus instances named by the pin map, e.g. "I2C1", "USART2", in order."""
    found: list[str] = []
    for item in assignments or []:
        bus = str(item.get("bus") or "").strip()
        if bus and bus.lower() != "softwareserial" and bus not in found:
            found.append(bus)
    return found


def build_engineering_context(
    *,
    project_id: str,
    project_name: str = "",
    device=None,
    research_state: dict[str, Any] | None = None,
    provider: str = "",
    local_model: bool = False,
    user_id: str | None = None,
    build_output: str = "",
) -> EngineeringContext:
    research_state = research_state or {}
    assignments = list(research_state.get("pin_assignments") or [])
    verifications = list(research_state.get("component_verifications") or [])
    components = list(dict.fromkeys(
        str(item.get("component")) for item in assignments if item.get("component")
    ))
    has_documents = False
    if user_id:
        try:
            from rag import RAGService

            has_documents = RAGService(user_id=str(user_id), project_id=str(project_id)).config.db_path.exists()
        except Exception:
            has_documents = False

    ctx = EngineeringContext(
        project_id=str(project_id),
        project_name=project_name,
        user_id=str(user_id or ""),
        pin_assignments=assignments,
        peripherals=peripherals_from_assignments(assignments),
        components=components,
        component_verifications=verifications,
        provider=provider,
        local_model=local_model,
        has_documents=has_documents,
        build_log_present=bool((build_output or "").strip()),
    )
    if device is not None:
        ctx.board_id = str(device.id)
        ctx.board_label = str(getattr(device, "label", "") or device.id)
        ctx.mcu = str(getattr(device, "mcu", "") or "")
        family = str(getattr(device, "family", "") or "")
        ctx.family = "" if family.startswith("unknown") else family
        ctx.core = str(getattr(device, "core", "") or "")
        ctx.arch = str(getattr(device, "arch", "") or "")
        ctx.framework = _framework(device)
        ctx.hal_header = str(getattr(device, "hal_header", "") or "")
        ctx.max_sysclk_hz = int(getattr(device, "f_cpu_hz", 0) or 0)
        ctx.flash_bytes = int(getattr(device, "flash_bytes", 0) or 0)
        ctx.ram_bytes = int(getattr(device, "ram_bytes", 0) or 0)
    return ctx
