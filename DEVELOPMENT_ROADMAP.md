# Development roadmap after 1.0.0

Ordered by what most limits users today. Each item points at its evidence.

## Next release (1.0.x)

1. **Finish the release checklist items that need people**: sign-in redirect, proxy check, code signing, the graphical setup wizard, and a first build on a clean PC (`RELEASE_CHECKLIST.md`).
2. **Hardware validation:** one board per family (AVR, STM32F1/F4/L4, ESP32, RP2040, nRF52). Record results in `board_hardware_validation.json`; today 0 boards are hardware-verified (OPEN-07).
3. **Compile verification for the 10 skipped toolchain variants.** Install the toolchains on a build machine and run `validate_boards.py --compile`; this moves boards from "partial" to "full" with evidence (OPEN-06).
4. **Re-check the UI fixes made without a UI pass:** stale squiggles, the backend-unreachable message, notifications and Pause (BUG-016/018/019/021).
5. **Clean-PC git:** decide whether to bundle a portable git or hide the Git panel when git is missing (OPEN-05).

## Soon

- **Installer size (243 MB):** audit runtime imports and drop test tools and unused transitive packages (OPEN-15).
- **Simulator debugging:** a "run until breakpoint" mode without the 2-second budget; faster AVR simulation (OPEN-04).
- **Free tier:** enforce limits server-side once the product decides (OPEN-02).
- **Knowledge packs:** build and host the remaining 29 family packs (`AI_UPGRADE_STATUS.md`, Phase 1).

## Later

- **Phase 3 (trained model):** the eval sets exist, but no training dataset, pipeline or trained model does yet (`AI_UPGRADE_STATUS.md`).
- **ESP32 debugging** in Espressif QEMU, which needs QEMU and GDB downloads.
- Auto-update for the desktop app.
