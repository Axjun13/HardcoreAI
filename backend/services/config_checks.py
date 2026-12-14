"""Configuration checks on generated firmware against the selected part.

Deterministic checks, no LLM:

* Pin map: conflicts, reserved pins, unresolved pins and I2C address clashes
  in the approved pin map (reuses ``pin_design.check_design``).
* Pins in code: GPIO pins the code drives that are reserved on the board
  (SWD, crystal, USB) or that the package does not have.
* Clocks, against the board's family profile (``boards.families``): the STM32
  HAL clock tree (F0/F1/F3 PLLMUL, F2/F4/F7 PLL M/N/P, G0/G4/L4/L5 PLL M/N/R)
  against SYSCLK and APB limits, F1 flash wait states, ``F_CPU`` against the
  board's crystal, ESP32 ``setCpuFrequencyMhz`` values, RP2040 overclocking.
* Arduino-style pins (``pinMode``/``digitalWrite``...): ESP32 flash, input-only
  and strapping pins; AVR pin ranges, PWM pins and the serial pins.
* Serial ports: ``Serial2`` on a part that has only ``Serial`` and ``Serial1``.
* Peripheral instances: ``USART3``, ``SPI2``... used in code but absent from
  the part, from ST's open pin data or the part's SVD file.

Each finding is ``{severity: error|warning|info, code, message}``.
"""

from __future__ import annotations

import re
from typing import Any

# -- pins ---------------------------------------------------------------------

_GPIO_INIT = re.compile(r"HAL_GPIO_Init\(\s*GPIO([A-K])\s*,")
_PIN_FIELD = re.compile(r"\.Pin\s*=\s*([^;]+);")
_PIN_CALL = re.compile(
    r"HAL_GPIO_(?:WritePin|TogglePin|ReadPin)\(\s*GPIO([A-K])\s*,\s*([A-Z0-9_|\s]+?)\s*[,)]"
)
_PIN_NUMBER = re.compile(r"GPIO_PIN_(\d{1,2})\b")


def pins_in_code(code: str) -> set[str]:
    """Port pins such as ``PC13`` that the code initialises or drives."""
    pins: set[str] = set()
    for init in _GPIO_INIT.finditer(code):
        # The .Pin assignment closest before this HAL_GPIO_Init call.
        before = code[max(0, init.start() - 800):init.start()]
        fields = list(_PIN_FIELD.finditer(before))
        if fields:
            for number in _PIN_NUMBER.findall(fields[-1].group(1)):
                pins.add(f"P{init.group(1)}{int(number)}")
    for call in _PIN_CALL.finditer(code):
        for number in _PIN_NUMBER.findall(call.group(2)):
            pins.add(f"P{call.group(1)}{int(number)}")
    return pins


# -- clocks (STM32F1) -----------------------------------------------------------

F1_LIMITS = {"sysclk": 72_000_000, "apb1": 36_000_000, "apb2": 72_000_000}
HSI_HZ = 8_000_000


def _define_int(code: str, name: str) -> int | None:
    match = re.search(rf"#\s*define\s+{name}\s+\(?\s*(\d+)\s*U?L?\s*\)?", code)
    return int(match.group(1)) if match else None


def f1_clock_tree(code: str, hse_hz: int = 8_000_000) -> dict[str, Any] | None:
    """SYSCLK/HCLK/APB clocks from STM32F1 HAL clock code, or None if absent."""
    if "HAL_RCC_ClockConfig" not in code and "HAL_RCC_OscConfig" not in code:
        return None
    hse = _define_int(code, "HSE_VALUE") or hse_hz
    source_match = re.search(r"SYSCLKSource\s*=\s*RCC_SYSCLKSOURCE_(PLLCLK|HSE|HSI)", code)
    source = source_match.group(1) if source_match else "HSI"
    pll_on = re.search(r"PLL\.PLLState\s*=\s*RCC_PLL_ON", code) is not None
    if source == "PLLCLK":
        if not pll_on:
            return {"error": "SYSCLK uses the PLL, but the PLL is not switched on (PLL.PLLState = RCC_PLL_ON)."}
        mul = re.search(r"PLLMUL\s*=\s*RCC_PLL_MUL(\d+)", code)
        pll_src = re.search(r"PLLSource\s*=\s*RCC_PLLSOURCE_(HSE|HSI_DIV2)", code)
        if not mul:
            return None
        if pll_src and pll_src.group(1) == "HSE":
            prediv = re.search(r"HSEPredivValue\s*=\s*RCC_HSE_PREDIV_DIV(\d)", code)
            input_hz = hse // (int(prediv.group(1)) if prediv else 1)
        else:
            input_hz = HSI_HZ // 2
        sysclk = input_hz * int(mul.group(1))
    elif source == "HSE":
        sysclk = hse
    else:
        sysclk = HSI_HZ

    def divider(field: str, prefix: str) -> int:
        match = re.search(rf"{field}\s*=\s*{prefix}(\d+)", code)
        return int(match.group(1)) if match else 1

    hclk = sysclk // divider("AHBCLKDivider", "RCC_SYSCLK_DIV")
    latency = re.search(r"FLASH_LATENCY_(\d)", code)
    return {
        "sysclk": sysclk,
        "hclk": hclk,
        "apb1": hclk // divider("APB1CLKDivider", "RCC_HCLK_DIV"),
        "apb2": hclk // divider("APB2CLKDivider", "RCC_HCLK_DIV"),
        "flash_latency": int(latency.group(1)) if latency else None,
    }


def f1_flash_latency_needed(sysclk: int) -> int:
    if sysclk <= 24_000_000:
        return 0
    if sysclk <= 48_000_000:
        return 1
    return 2


# -- clocks (STM32 PLL M/N/P and M/N/R families) -----------------------------------


def _pll_factor(code: str, name: str) -> int | None:
    """``PLLM = 8`` or ``PLLP = RCC_PLLP_DIV2`` or ``PLLM = RCC_PLLM_DIV1`` -> the number."""
    match = re.search(rf"\.{name}\s*=\s*(?:RCC_{name}_DIV)?(\d+)\s*U?\s*;", code)
    return int(match.group(1)) if match else None


_MSI_RANGES = [100_000, 200_000, 400_000, 800_000, 1_000_000, 2_000_000, 4_000_000, 8_000_000,
               16_000_000, 24_000_000, 32_000_000, 48_000_000]


def pll_clock_tree(code: str, style: str, hsi_hz: int) -> dict[str, Any] | None:
    """SYSCLK and APB clocks from HAL code for PLL M/N/P (F2/F4/F7) or M/N/R
    (G0/G4/L4/L5) parts. None when the code has no clock setup or the HSE
    frequency is unknown (HSE_VALUE not defined in the project)."""
    if "HAL_RCC_ClockConfig" not in code:
        return None
    source_match = re.search(r"SYSCLKSource\s*=\s*RCC_SYSCLKSOURCE_(PLLCLK|PLLRCLK|HSE|HSI|MSI)", code)
    source = source_match.group(1) if source_match else "HSI"
    hse = _define_int(code, "HSE_VALUE")

    def oscillator(name: str) -> int | None:
        if name == "HSE":
            return hse
        if name == "MSI":
            rng = re.search(r"MSIClockRange\s*=\s*RCC_MSIRANGE_(\d+)", code)
            index = int(rng.group(1)) if rng else 6
            return _MSI_RANGES[index] if index < len(_MSI_RANGES) else None
        return hsi_hz

    if source in {"PLLCLK", "PLLRCLK"}:
        if not re.search(r"PLL\.PLLState\s*=\s*RCC_PLL_ON", code):
            return {"error": "SYSCLK uses the PLL, but the PLL is not switched on (PLL.PLLState = RCC_PLL_ON)."}
        src = re.search(r"PLLSource\s*=\s*RCC_PLLSOURCE_(HSE|HSI|MSI)", code)
        input_hz = oscillator(src.group(1) if src else "HSI")
        m, n = _pll_factor(code, "PLLM"), _pll_factor(code, "PLLN")
        out = _pll_factor(code, "PLLP" if style == "pllmnp" else "PLLR")
        if not input_hz or not m or not n or not out:
            return None
        sysclk = input_hz * n // (m * out)
    else:
        sysclk = oscillator(source)
        if not sysclk:
            return None

    def divider(field: str, prefix: str) -> int:
        match = re.search(rf"{field}\s*=\s*{prefix}(\d+)", code)
        return int(match.group(1)) if match else 1

    hclk = sysclk // divider("AHBCLKDivider", "RCC_SYSCLK_DIV")
    return {
        "sysclk": sysclk,
        "hclk": hclk,
        "apb1": hclk // divider("APB1CLKDivider", "RCC_HCLK_DIV"),
        "apb2": hclk // divider("APB2CLKDivider", "RCC_HCLK_DIV"),
        "flash_latency": None,
    }


def _mhz(hz: float) -> str:
    return f"{hz / 1e6:g} MHz"


def clock_issues(code: str, profile, board: dict[str, Any]) -> list[dict[str, str]]:
    """Clock findings for any family. Entries with severity 'checked' name a
    check that ran (for the report), the rest are findings."""
    out: list[dict[str, str]] = []

    def add(severity: str, code_: str, message: str) -> None:
        out.append({"severity": severity, "code": code_, "message": message})

    # STM32 HAL clock tree.
    tree = None
    if profile.hal_clock == "f1":
        tree = f1_clock_tree(code)
    elif profile.hal_clock in {"pllmnp", "pllmnr"}:
        tree = pll_clock_tree(code, profile.hal_clock, profile.hsi_hz or 16_000_000)
    if tree and tree.get("error"):
        add("error", "clock_config", tree["error"])
    elif tree:
        if profile.max_cpu_hz and tree["sysclk"] > profile.max_cpu_hz:
            add("error", "sysclk_too_high",
                f"SYSCLK is {_mhz(tree['sysclk'])}; {board.get('mcu') or profile.key} allows at most {_mhz(profile.max_cpu_hz)}.")
        for bus in ("apb1", "apb2"):
            limit = profile.bus_limits.get(bus)
            if limit and tree[bus] > limit:
                add("error", f"{bus}_too_high",
                    f"{bus.upper()} runs at {_mhz(tree[bus])}; {board.get('mcu') or profile.key} allows at most {_mhz(limit)} "
                    f"(raise {bus.upper()}CLKDivider).")
        if profile.key == "STM32F1":
            needed = f1_flash_latency_needed(tree["sysclk"])
            if tree["flash_latency"] is not None and tree["flash_latency"] < needed:
                add("error", "flash_latency",
                    f"SYSCLK {_mhz(tree['sysclk'])} needs FLASH_LATENCY_{needed}, but the code sets FLASH_LATENCY_{tree['flash_latency']}.")
        add("checked", "", f"clock tree (SYSCLK {_mhz(tree['sysclk'])}, APB1 {_mhz(tree['apb1'])})")

    # F_CPU (AVR and other bare-metal/Arduino builds).
    f_cpu = _define_int(code, "F_CPU")
    if f_cpu:
        board_hz = int(board.get("f_cpu_hz") or 0)
        if board_hz and f_cpu != board_hz:
            add("error", "f_cpu_mismatch",
                f"The code defines F_CPU as {_mhz(f_cpu)}, but this board runs at {_mhz(board_hz)}: "
                "delays and baud rates will be wrong. Remove the #define (the build sets it).")
        if profile.max_cpu_hz and f_cpu > profile.max_cpu_hz:
            add("error", "cpu_too_fast", f"F_CPU {_mhz(f_cpu)} is above the {profile.key} maximum of {_mhz(profile.max_cpu_hz)}.")
        add("checked", "", f"F_CPU ({_mhz(f_cpu)})")

    # ESP32 / ESP8266 CPU frequency.
    for match in re.finditer(r"setCpuFrequencyMhz\s*\(\s*(\d+)\s*\)", code):
        mhz = int(match.group(1))
        if profile.cpu_mhz_choices and mhz not in profile.cpu_mhz_choices:
            add("error", "cpu_frequency",
                f"setCpuFrequencyMhz({mhz}): {profile.key} supports only "
                + ", ".join(str(c) for c in profile.cpu_mhz_choices) + " MHz.")
        add("checked", "", f"CPU frequency ({mhz} MHz)")
    # RP2040 overclocking.
    for match in re.finditer(r"set_sys_clock_khz\s*\(\s*(\d+)", code):
        hz = int(match.group(1)) * 1000
        if profile.max_cpu_hz and hz > profile.max_cpu_hz:
            add("warning", "overclock",
                f"set_sys_clock_khz({hz // 1000}) runs the CPU at {_mhz(hz)}, above the rated {_mhz(profile.max_cpu_hz)}: "
                "it may be unstable on some chips.")
        add("checked", "", f"system clock ({_mhz(hz)})")
    return out


# -- Arduino-style pins (AVR, ESP32, other Arduino cores) ---------------------------

_PIN_OPS = re.compile(
    r"\b(pinMode|digitalWrite|digitalRead|analogWrite|analogRead|ledcAttachPin|ledcAttach|attachInterrupt)"
    r"\s*\(\s*(?:digitalPinToInterrupt\s*\(\s*)?([A-Za-z_][A-Za-z0-9_]*|\d+)\s*\)?\s*([,)])\s*([A-Z_]*)"
)
_INT_CONST = re.compile(
    r"(?:#\s*define\s+([A-Za-z_]\w*)\s+\(?\s*(\d+)\s*\)?\s*$|"
    r"(?:const(?:expr)?\s+)?(?:static\s+)?(?:const\s+)?(?:int|uint8_t|byte|uint16_t|unsigned|gpio_num_t|int8_t)\s+"
    r"(?:const\s+)?([A-Za-z_]\w*)\s*=\s*(?:GPIO_NUM_)?(\d+)\s*;)",
    re.M,
)
_GPIO_NUM = re.compile(r"\bGPIO_NUM_(\d+)\b")
_OUTPUT_OPS = {"digitalWrite", "analogWrite", "ledcAttachPin", "ledcAttach"}

# Arduino pin numbering per AVR part: (highest pin number, PWM-capable pins).
_AVR_ARDUINO = {
    "ATMEGA328": (21, {3, 5, 6, 9, 10, 11}),   # Uno/Nano: D0-D13, A0-A7 = 14-21 (A6/A7 Nano only)
    "ATMEGA168": (21, {3, 5, 6, 9, 10, 11}),
    "ATMEGA2560": (69, set(range(2, 14)) | {44, 45, 46}),
    "ATMEGA1280": (69, set(range(2, 14)) | {44, 45, 46}),
    "ATMEGA32U4": (30, {3, 5, 6, 9, 10, 11, 13}),
}
# ESP32-family GPIO rules: (highest GPIO, flash/PSRAM pins, input-only pins, boot-strapping pins to warn on).
_ESP_PINS = {
    "ESP32": (39, set(range(6, 12)), set(range(34, 40)), {12}),
    "ESP32-S2": (46, set(range(26, 33)), {46}, set()),
    "ESP32-S3": (48, set(range(26, 33)), set(), {45, 46}),
    "ESP32-C3": (21, set(range(12, 18)), set(), set()),
    "ESP32-C6": (30, set(range(24, 31)), set(), set()),
    "ESP32-C2": (20, set(range(12, 18)), set(), set()),
    "ESP32-H2": (27, set(range(15, 22)), set(), set()),
}


def _pin_constants(code: str) -> dict[str, int]:
    found: dict[str, int] = {}
    for match in _INT_CONST.finditer(code):
        name, value = (match.group(1), match.group(2)) if match.group(1) else (match.group(3), match.group(4))
        found[name] = int(value)
    return found


def arduino_pins_in_code(code: str) -> list[tuple[int | str, str, str]]:
    """(pin, operation, mode) for pinMode/digitalWrite/... calls whose pin is a
    number, an analog name (A0) or a constant defined in the code. Unresolved
    names (LED_BUILTIN) are left out."""
    constants = _pin_constants(code)
    # constants that name a pin: #define LED D4, const int SENSOR = A0;
    names = {m.group(1) or m.group(3): m.group(2) or m.group(4) for m in re.finditer(
        r"#\s*define\s+([A-Za-z_]\w*)\s+([AD]\d{1,2})\s*$|"
        r"(?:const(?:expr)?\s+)?(?:int|uint8_t|byte|uint16_t|unsigned|int8_t)\s+(?:const\s+)?([A-Za-z_]\w*)\s*=\s*([AD]\d{1,2})\s*;",
        code, re.M)}
    pins: list[tuple[int | str, str, str]] = []
    for match in _PIN_OPS.finditer(code):
        op, arg, _sep, mode = match.groups()
        if arg.isdigit():
            pin: int | str = int(arg)
        elif re.fullmatch(r"A\d{1,2}|D\d{1,2}", arg):  # D5: NodeMCU/Wemos names (ESP8266)
            pin = arg
        elif arg in constants:
            pin = constants[arg]
        elif arg in names:
            pin = names[arg]
        else:
            gpio = _GPIO_NUM.fullmatch(arg)
            if not gpio:
                continue
            pin = int(gpio.group(1))
        pins.append((pin, op, mode if op == "pinMode" else ""))
    for match in re.finditer(r"gpio_set_direction\s*\(\s*GPIO_NUM_(\d+)\s*,\s*GPIO_MODE_(\w+)", code):
        pins.append((int(match.group(1)), "pinMode", "OUTPUT" if "OUTPUT" in match.group(2) else "INPUT"))
    return pins


def _avr_spec(mcu: str) -> tuple[int, set[int]] | None:
    part = re.sub(r"[^A-Z0-9]", "", mcu.upper())
    for prefix, spec in _AVR_ARDUINO.items():
        if part.startswith(prefix):
            return spec
    return None


def arduino_pin_issues(pins: list[tuple[int | str, str, str]], code: str, profile, mcu: str) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[tuple[str, int | str]] = set()

    def add(severity: str, code_: str, pin: int | str, message: str) -> None:
        if (code_, pin) not in seen:
            seen.add((code_, pin))
            out.append({"severity": severity, "code": code_, "message": message})

    if profile.key in _ESP_PINS:
        highest, flash, input_only, strapping = _ESP_PINS[profile.key]
        for pin, op, mode in pins:
            if not isinstance(pin, int):
                continue
            output = op in _OUTPUT_OPS or (op == "pinMode" and mode.startswith("OUTPUT"))
            if pin > highest:
                add("error", "pin_not_on_chip", pin, f"GPIO{pin} does not exist on {profile.key} (GPIO0-{highest}).")
            elif pin in flash:
                add("error", "flash_pin", pin,
                    f"GPIO{pin} is wired to the module's SPI flash/PSRAM on {profile.key}: using it crashes or bricks the boot.")
            elif output and pin in input_only:
                add("error", "input_only_pin", pin, f"GPIO{pin} is input-only on {profile.key}; it cannot drive an output.")
            elif output and pin in strapping:
                add("warning", "strapping_pin", pin,
                    f"GPIO{pin} is a boot-strapping pin on {profile.key}: a load that pulls it at reset can stop the chip booting.")
        return out

    if profile.pin_style == "arduino-avr":
        spec = _avr_spec(mcu)
        uses_serial = re.search(r"\bSerial\s*\.\s*begin\s*\(", code) is not None
        for pin, op, mode in pins:
            number = pin if isinstance(pin, int) else None
            if spec and number is not None:
                highest, pwm = spec
                if number > highest:
                    add("error", "pin_not_on_board", pin, f"Pin {number} does not exist on {mcu} boards (0-{highest}).")
                    continue
                if op == "analogWrite" and number not in pwm:
                    add("warning", "no_pwm", pin,
                        f"analogWrite({number}, ...): pin {number} has no PWM on {mcu} (PWM pins: "
                        + ", ".join(str(p) for p in sorted(pwm)) + "); it will only switch fully on or off.")
            if uses_serial and number in (0, 1) and op in {"pinMode", "digitalWrite"} and not _avr_spec(mcu) == _AVR_ARDUINO["ATMEGA32U4"]:
                add("warning", "serial_pin", pin,
                    f"Pin {number} is the hardware serial {'RX' if number == 0 else 'TX'} line, which Serial uses: "
                    "driving it breaks serial output and uploads.")
    return out


# Hardware serial ports an Arduino core offers: highest SerialN index.
_SERIAL_PORTS = [
    ("ATMEGA328", 0), ("ATMEGA168", 0), ("ATMEGA8", 0), ("ATMEGA32U4", 1), ("ATMEGA2560", 3),
    ("ATMEGA1280", 3), ("ATMEGA1284", 1), ("ATMEGA644", 1), ("ATTINY", 0),
]
_SERIAL_BY_FAMILY = {"ESP32": 2, "ESP32-S3": 2, "ESP32-S2": 1, "ESP32-C3": 1, "ESP32-C6": 1,
                     "ESP32-C2": 1, "ESP32-H2": 1, "ESP8266": 1}


def serial_port_issues(code: str, profile, mcu: str) -> list[dict[str, str]]:
    used = sorted({int(n) for n in re.findall(r"\bSerial([1-9])\s*\.\s*\w+\s*\(", code)})
    if not used:
        return []
    part = re.sub(r"[^A-Z0-9]", "", mcu.upper())
    highest = _SERIAL_BY_FAMILY.get(profile.key)
    if highest is None:
        highest = next((n for prefix, n in _SERIAL_PORTS if part.startswith(prefix)), None)
    if highest is None:
        return []
    return [
        {"severity": "error", "code": "missing_serial_port",
         "message": f"The code uses Serial{n}, but {mcu or profile.key} has "
                    + ("only Serial." if highest == 0 else f"Serial to Serial{highest}.")}
        for n in used if n > highest
    ]


# -- peripheral instances -----------------------------------------------------

_INSTANCE_USE = re.compile(
    r"(?:Instance\s*=\s*|__HAL_RCC_)((?:USART|UART|SPI|I2C|TIM|CAN|ADC|DAC|SDIO|I2S)\d+)\b"
)


def instances_in_code(code: str) -> set[str]:
    return {match.group(1) for match in _INSTANCE_USE.finditer(code)}


def part_instances(mcu: str) -> tuple[set[str], str]:
    """Peripheral instances the part has, and where that list came from."""
    try:
        from boards.stm32_metadata import get_mcu_metadata

        meta = get_mcu_metadata(mcu)
        if meta and meta.get("peripherals"):
            return {str(p["instance"]).upper() for p in meta["peripherals"]}, "ST open pin data"
    except Exception:
        pass
    try:
        from boards.svd import peripheral_instances

        found = peripheral_instances(mcu)
        if found:
            return found, "SVD"
    except Exception:
        pass
    return set(), ""


# -- entry point ----------------------------------------------------------------


def _device_dict(device) -> dict[str, Any]:
    if device is None:
        return {}
    return device.model_dump() if hasattr(device, "model_dump") else dict(device)


def run_config_checks(files: dict[str, dict[str, Any]], device, research_state: dict | None = None) -> dict[str, Any]:
    """Run every check that applies. Returns ``{status, issues, checked}``."""
    if device is None:
        return {"status": "skipped", "issues": [], "checked": [], "detail": "No board selected."}
    research_state = research_state or {}
    board = _device_dict(device)
    issues: list[dict[str, Any]] = []
    checked: list[str] = []

    def issue(severity: str, code: str, message: str) -> None:
        issues.append({"severity": severity, "code": code, "message": message})

    code = "\n".join(
        str((meta or {}).get("content", ""))
        for path, meta in files.items()
        if path.endswith((".c", ".cpp", ".h", ".ino"))
    )

    # Approved pin map.
    assignments = research_state.get("pin_assignments") or []
    if assignments:
        from services.pin_design import check_design

        for found in check_design(board, research_state.get("component_verifications") or [], assignments):
            if found["code"] != "provisional_map":
                issue(found["severity"], found["code"], found["message"])
        checked.append("pin map")

    # Pins in code.
    used = pins_in_code(code)
    if used:
        from services.pin_design import board_map

        mapping = board_map(board) or {}
        reserved = mapping.get("reserved", {})
        for pin in sorted(used):
            if pin in reserved:
                issue("warning", "reserved_pin_in_code", f"The code drives {pin}, which is reserved on this board ({reserved[pin]}).")
        package = {str(p).upper() for p in (board.get("full_pinout") or [])}
        if package:
            for pin in sorted(used):
                if pin not in package:
                    issue("error", "pin_not_on_package", f"The code uses {pin}, but {board.get('mcu')} in this package has no such pin.")
        checked.append("pins in code")

    # Clock tree and CPU frequency, against the family profile.
    from boards.families import profile_for

    profile = profile_for(board)
    for found in clock_issues(code, profile, board):
        if found["severity"] == "checked":
            checked.append(found["message"])
        else:
            issue(found["severity"], found["code"], found["message"])

    # Arduino-style pins and serial ports (AVR, ESP32 and other Arduino cores).
    arduino_pins = arduino_pins_in_code(code)
    if arduino_pins:
        for found in arduino_pin_issues(arduino_pins, code, profile, str(board.get("mcu") or "")):
            issue(found["severity"], found["code"], found["message"])
        checked.append(f"pins in code ({profile.key} rules)")
    from services import pin_rules

    if profile.key in pin_rules.FAMILIES:
        for found in pin_rules.issues(code, profile, str(board.get("mcu") or ""), str(board.get("id") or "")):
            issue(found["severity"], found["code"], found["message"])
        if not arduino_pins:
            checked.append(f"pins in code ({profile.key} rules)")
    for found in serial_port_issues(code, profile, str(board.get("mcu") or "")):
        issue(found["severity"], found["code"], found["message"])

    # Peripheral instances.
    instances = instances_in_code(code)
    if instances:
        available, source = part_instances(str(board.get("mcu") or ""))
        if available:
            for name in sorted(instances - available):
                issue("error", "missing_peripheral", f"The code uses {name}, but {board.get('mcu')} has no {name} ({source}).")
            checked.append(f"peripheral instances ({source})")

    if not checked:
        return {"status": "skipped", "issues": [], "checked": [], "detail": "Nothing to check yet."}
    severities = {item["severity"] for item in issues}
    status = "failed" if "error" in severities else "warnings" if "warning" in severities else "passed"
    order = {"error": 0, "warning": 1, "info": 2}
    issues.sort(key=lambda item: order[item["severity"]])
    return {"status": status, "issues": issues, "checked": checked}


def render_config_report(result: dict[str, Any]) -> str:
    if result["status"] == "skipped":
        return f"Configuration checks skipped: {result.get('detail', '')}"
    lines = [f"Configuration checks {result['status'].upper()} ({'; '.join(result['checked'])})."]
    lines += [f"- {item['severity']}: {item['message']}" for item in result["issues"]]
    return "\n".join(lines)
