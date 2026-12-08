<script lang="ts">
  // Target settings formerly in the IDE "Target Config" sidebar: catalogue
  // maintenance, custom boards, probe, toolchain and detection. Same actions.
  import { workspaceStore, actions } from "../../store";
  import { Plug, RefreshCw, Download, Plus } from "lucide-svelte";

  export let projectBoardId: string | null = null;

  let detecting = false;
  let refreshing = false;
  let importing = false;
  let adding = false;
  let customId = "";
  let customMcu = "";
  let note = "";
  let detected: { board: any; confidence: number; reason: string } | null = null;

  $: s = $workspaceStore;
  $: current = projectBoardId ? s.boardCatalog.find((b: any) => b.id === projectBoardId) : null;

  async function detect() {
    detecting = true;
    note = "";
    detected = null;
    try {
      const res = await actions.detectBoard();
      const exact = res.candidates.find((c: any) => ["avrdude", "esptool", "openocd", "usb_vid_pid"].includes(c.source) && c.confidence >= 0.85);
      if (exact) detected = exact as any;
      else note = res.candidates.length ? "The connected hardware could not identify one exact board. No board was selected; choose it from the board list." : res.detail;
    } catch (e) {
      note = e instanceof Error ? e.message : "Detection failed.";
    } finally {
      detecting = false;
    }
  }

  async function refresh() {
    refreshing = true;
    try {
      const r = await actions.refreshBoardCatalog();
      const by = r.imported_by_platform as Record<string, number> | undefined;
      note = `Imported ${r.imported ?? 0} board definitions from PlatformIO${by ? ` (${Object.entries(by).map(([p, n]) => `${p}: ${n}`).join(", ")})` : ""}.`;
    } catch (e) {
      note = e instanceof Error ? e.message : "Board catalogue refresh failed.";
    } finally {
      refreshing = false;
    }
  }

  async function importMeta() {
    importing = true;
    try {
      const r = await actions.importStm32Metadata();
      note = `Imported ${r.imported ?? 0} STM32 MCU metadata files.`;
    } catch (e) {
      note = e instanceof Error ? e.message : "STM32 metadata import failed.";
    } finally {
      importing = false;
    }
  }

  async function addCustom() {
    const id = customId.trim();
    const mcu = customMcu.trim();
    if (!id || !mcu) {
      note = "Enter both a board id and an MCU part number (STM32, ATmega, ESP32/ESP8266, or SAMD).";
      return;
    }
    adding = true;
    try {
      const b = await actions.addCustomBoard({ id, mcu, label: `${mcu} (${id})` });
      customId = "";
      customMcu = "";
      note = `Added custom board ${b.label}.`;
    } catch (e) {
      note = e instanceof Error ? e.message : "Custom board add failed.";
    } finally {
      adding = false;
    }
  }
</script>

<h3>Target</h3>
<p class="sub">{current ? `${current.label}${current.mcu ? ` · ${current.mcu}` : ""}` : "No board selected — pick one from the board menu in the top bar."}</p>

<div class="hc-field">
  <span>Hardware</span>
  <div class="hc-detect">
    <div style="display:flex;align-items:center;gap:8px"><span class="hc-dot" class:on={s.deviceStatus.connected}></span>{s.deviceStatus.connected ? `${s.deviceStatus.probe || "Debugger"} connected` : "No debugger detected"}</div>
    {#if s.deviceStatus.target}<div class="hc-mono hc-muted" style="font-size:11px;margin-top:4px">{s.deviceStatus.target}</div>{/if}
    {#if s.deviceStatus.detail}<div class="hc-muted" style="font-size:11.5px;margin-top:4px">{s.deviceStatus.detail}</div>{/if}
  </div>
  <button type="button" class="hc-btn sm" disabled={detecting} onclick={detect}><Plug size={13} /> {detecting ? "Detecting…" : "Detect connected board"}</button>
  {#if detected}
    <button type="button" class="hc-btn primary sm" title={detected.reason} onclick={() => { actions.setSelectedBoard(detected!.board.id, true); detected = null; }}>Use {detected.board.label} ({Math.round(detected.confidence * 100)}%)</button>
  {/if}
</div>

<div class="hc-field">
  <span>Debugger probe</span>
  <select class="hc-select" value={s.selectedProbe} onchange={(e) => actions.setSelectedProbe(e.currentTarget.value as any)}>
    <option value="ST-Link V2">ST-Link V2 (SWD)</option>
    <option value="J-Link">J-Link (SWD/JTAG)</option>
    <option value="CMSIS-DAP">CMSIS-DAP (SWD)</option>
  </select>
  <small class="hc-dim">Used for flashing and debugging STM32 boards. USB-serial boards (Arduino, ESP32) ignore it.</small>
</div>

<div class="hc-field">
  <span>Board catalogue · {s.boardCatalog.length} boards</span>
  <button type="button" class="hc-btn sm" disabled={refreshing} onclick={refresh}><RefreshCw size={13} /> {refreshing ? "Refreshing…" : "Refresh from PlatformIO"}</button>
  <button type="button" class="hc-btn sm" disabled={importing} onclick={importMeta}><Download size={13} /> {importing ? "Importing…" : "Import official STM32 pin data"}</button>
</div>

<div class="hc-field">
  <span>Custom board</span>
  <input class="hc-input" placeholder="board id" bind:value={customId} />
  <input class="hc-input" placeholder="MCU · STM32F401RETx / ATMEGA328P / esp32" bind:value={customMcu} />
  <button type="button" class="hc-btn sm" disabled={adding} onclick={addCustom}><Plus size={13} /> {adding ? "Adding…" : "Add custom board"}</button>
</div>

{#if note}<div class="hc-detect">{note}</div>{/if}
