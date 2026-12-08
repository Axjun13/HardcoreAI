"""STM32 HAL pin + clock setup (the HAL_*_MspInit callbacks).

HAL_UART_Init / HAL_I2C_Init / HAL_SPI_Init call a weak HAL_*_MspInit hook
that must turn on the peripheral clock and put the pins in alternate-function
mode. The peripheral templates never did this, so generated UART/I2C/SPI code
compiled but the pins were never connected.  This module writes those hooks
from the approved pin map (or the board's usual pins when there is no map).
"""

from __future__ import annotations

import re
from typing import Any

MSP_PATH = "src/hal/msp_init.c"

# Families whose AF numbers for these instances match (RM0090 / RM0410 / RM0351).
_AF_FAMILIES = {"STM32F2", "STM32F4", "STM32F7", "STM32L4"}
_AF = {
    "USART1": 7, "USART2": 7, "USART3": 7, "UART4": 8, "UART5": 8, "USART6": 8,
    "I2C1": 4, "I2C2": 4, "I2C3": 4,
    "SPI1": 5, "SPI2": 5, "SPI3": 6,
}
# The usual default pins when neither the pin map nor the board map names them.
_DEFAULT_PINS = {
    "USART1": {"TX": "PA9", "RX": "PA10"},
    "USART2": {"TX": "PA2", "RX": "PA3"},
    "USART3": {"TX": "PB10", "RX": "PB11"},
    "UART4": {"TX": "PA0", "RX": "PA1"},
    "USART6": {"TX": "PC6", "RX": "PC7"},
    "I2C1": {"SCL": "PB6", "SDA": "PB7"},
    "I2C2": {"SCL": "PB10", "SDA": "PB11"},
    "SPI1": {"SCK": "PA5", "MISO": "PA6", "MOSI": "PA7"},
    "SPI2": {"SCK": "PB13", "MISO": "PB14", "MOSI": "PB15"},
}
# F1 has no AF numbers: alternate pins are chosen with AFIO remaps.
_F1_REMAPS = {
    ("I2C1", frozenset({"PB8", "PB9"})): "__HAL_AFIO_REMAP_I2C1_ENABLE();",
    ("USART1", frozenset({"PB6", "PB7"})): "__HAL_AFIO_REMAP_USART1_ENABLE();",
    ("SPI1", frozenset({"PB3", "PB4", "PB5"})): "__HAL_AFIO_REMAP_SPI1_ENABLE();",
}
_KIND = {"USART": "uart", "UART": "uart", "I2C": "i2c", "SPI": "spi"}


def instance_for_peripheral(pid: str) -> str:
    """generate_hal id -> HAL instance name: usart2 -> USART2, i2c1 -> I2C1."""
    return pid.strip().upper()


def _kind(instance: str) -> str | None:
    match = re.fullmatch(r"(USART|UART|I2C|SPI)\d", instance)
    return _KIND[match.group(1)] if match else None


def _pins_from_assignments(instance: str, assignments: list[dict[str, Any]]) -> dict[str, str]:
    pins: dict[str, str] = {}
    for row in assignments or []:
        if str(row.get("bus") or "").upper() != instance or row.get("board_pin") in (None, "", "UNRESOLVED"):
            continue
        signal = str(row.get("signal") or "")
        role = signal.split("_", 1)[1] if "_" in signal else ""
        if role in {"TX", "RX", "SDA", "SCL", "SCK", "MISO", "MOSI"}:
            pins.setdefault(role, str(row["board_pin"]).upper())
    return pins


def _pins_from_board_map(instance: str, board: dict[str, Any] | None) -> dict[str, str]:
    if not board:
        return {}
    from services.pin_design import board_map

    mapping = board_map(board) or {}
    for group in ("uart", "i2c", "spi"):
        for bus in mapping.get(group) or []:
            if str(bus.get("name") or "").upper() == instance:
                return {k: str(v).upper() for k, v in bus.items() if k in {"TX", "RX", "SDA", "SCL", "SCK", "MISO", "MOSI"}}
    return {}


def resolve_pins(instance: str, board: dict[str, Any] | None, assignments: list[dict[str, Any]] | None) -> tuple[dict[str, str], str]:
    """Pins for one instance and where they came from."""
    for source, pins in (
        ("pin map", _pins_from_assignments(instance, assignments or [])),
        ("board map", _pins_from_board_map(instance, board)),
        ("default pins", dict(_DEFAULT_PINS.get(instance, {}))),
    ):
        needed = {"uart": {"TX", "RX"}, "i2c": {"SDA", "SCL"}, "spi": {"SCK", "MISO", "MOSI"}}[_kind(instance) or "uart"]
        if needed <= set(pins):
            return pins, source
    return {}, "none"


def _port_pin(pin: str) -> tuple[str, int] | None:
    match = re.fullmatch(r"P([A-K])(\d{1,2})", pin)
    return (match.group(1), int(match.group(2))) if match else None


def _gpio_block(instance: str, kind: str, pins: dict[str, str], family: str, lines: list[str]) -> list[str]:
    """GPIO_Init calls for the instance's pins, grouped by port and mode."""
    groups: dict[tuple[str, str, str, str], list[int]] = {}
    for role, pin in sorted(pins.items()):
        parsed = _port_pin(pin)
        if not parsed:
            continue
        port, number = parsed
        if family == "STM32F1":
            if kind == "i2c":
                mode, pull = "GPIO_MODE_AF_OD", "GPIO_NOPULL"
            elif role in {"RX", "MISO"}:
                mode, pull = "GPIO_MODE_INPUT", "GPIO_PULLUP" if role == "RX" else "GPIO_NOPULL"
            else:
                mode, pull = "GPIO_MODE_AF_PP", "GPIO_NOPULL"
            groups.setdefault((port, mode, pull, ""), []).append(number)
        else:
            mode = "GPIO_MODE_AF_OD" if kind == "i2c" else "GPIO_MODE_AF_PP"
            pull = "GPIO_PULLUP" if kind in {"i2c", "uart"} else "GPIO_NOPULL"
            af = f"GPIO_AF{_AF[instance]}_{instance}"
            groups.setdefault((port, mode, pull, af), []).append(number)
    out = []
    for (port, mode, pull, af), numbers in groups.items():
        pin_mask = " | ".join(f"GPIO_PIN_{n}" for n in sorted(numbers))
        out += [
            f"        gpio.Pin = {pin_mask};",
            f"        gpio.Mode = {mode};",
            f"        gpio.Pull = {pull};",
            "        gpio.Speed = GPIO_SPEED_FREQ_HIGH;",
        ]
        if af:
            out.append(f"        gpio.Alternate = {af};")
        out.append(f"        HAL_GPIO_Init(GPIO{port}, &gpio);")
    return out


def render_msp_init(
    *,
    family: str,
    hal_header: str,
    mcu: str,
    instances: list[str],
    board: dict[str, Any] | None = None,
    assignments: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, str], list[str]]:
    """Return ({path: content}, notes). Empty files when nothing applies."""
    notes: list[str] = []
    wanted = [i for i in dict.fromkeys(instances) if _kind(i)]
    if not wanted:
        return {}, notes
    if family not in _AF_FAMILIES and family != "STM32F1":
        notes.append(f"Pin setup (HAL_*_MspInit) is not generated for {family} yet: write it for {', '.join(wanted)}.")
        return {}, notes

    by_kind: dict[str, list[tuple[str, dict[str, str], str]]] = {}
    for instance in wanted:
        if family != "STM32F1" and instance not in _AF:
            notes.append(f"{instance}: no alternate-function number on record; configure its pins by hand.")
            continue
        pins, source = resolve_pins(instance, board, assignments)
        if not pins:
            notes.append(f"{instance}: no pins known; configure them by hand.")
            continue
        by_kind.setdefault(_kind(instance), []).append((instance, pins, source))
        notes.append(f"{instance} on {', '.join(f'{k} {v}' for k, v in sorted(pins.items()))} ({source}).")
    if not by_kind:
        return {}, notes

    lines = [
        f"/* msp_init.c — generated by HardcoreAI for {mcu} ({family}) */",
        "/* Pin and clock setup that HAL_*_Init calls through HAL_*_MspInit.",
        "   Pins come from the approved pin map when there is one. Do not define",
        "   these callbacks again elsewhere. */",
        f'#include "{hal_header}"',
        "",
    ]
    signatures = {
        "uart": ("HAL_UART_MspInit", "UART_HandleTypeDef"),
        "i2c": ("HAL_I2C_MspInit", "I2C_HandleTypeDef"),
        "spi": ("HAL_SPI_MspInit", "SPI_HandleTypeDef"),
    }
    for kind in ("uart", "i2c", "spi"):
        if kind not in by_kind:
            continue
        name, handle = signatures[kind]
        lines += [f"void {name}({handle} *handle) {{", "    GPIO_InitTypeDef gpio = {0};"]
        for index, (instance, pins, source) in enumerate(by_kind[kind]):
            keyword = "if" if index == 0 else "} else if"
            lines.append(f"    {keyword} (handle->Instance == {instance}) {{")
            lines.append(f"        /* {instance}: {', '.join(f'{k}={v}' for k, v in sorted(pins.items()))} ({source}) */")
            for port in sorted({_port_pin(p)[0] for p in pins.values() if _port_pin(p)}):
                lines.append(f"        __HAL_RCC_GPIO{port}_CLK_ENABLE();")
            lines.append(f"        __HAL_RCC_{instance}_CLK_ENABLE();")
            if family == "STM32F1":
                remap = _F1_REMAPS.get((instance, frozenset(pins.values())))
                if remap:
                    lines += ["        __HAL_RCC_AFIO_CLK_ENABLE();", f"        {remap}"]
            lines += _gpio_block(instance, kind, pins, family, lines)
        lines += ["    }", "}", ""]
    return {MSP_PATH: "\n".join(lines)}, notes
