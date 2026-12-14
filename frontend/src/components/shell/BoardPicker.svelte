<script lang="ts">
  // Top-bar target picker. Uses the existing board catalogue, filters and
  // hardware detection; selecting a board persists it to the active project
  // exactly as the old Target Config panel did.
  import { workspaceStore, actions } from "../../store";
  import { ChevronDown, Search, Plug } from "lucide-svelte";

  export let projectBoardId: string | null = null;
  export let hasProject = false;
  export let onAdvanced: () => void;

  let open = false;
  let query = "";
  let manufacturer = "";
  let family = "";
  let support = "";
  const SUPPORT: Record<string, { short: string; help: string }> = {
    full: { short: "Full", help: "Compiled and checked in this release; upload, serial and engineering checks available." },
    partial: { short: "Partial", help: "Builds through PlatformIO (toolchain downloads on first build); not every check or toolchain was tested in this release." },
    experimental: { short: "Experimental", help: "Community or niche PlatformIO platform, or an unusual upload method. Expect rough edges." },
    unsupported: { short: "Unsupported", help: "Catalogue entry only: HardcoreAI cannot generate or build firmware for this board." },
  };
  let detecting = false;
  let detectNote = "";
  let detected: { board: any; confidence: number; reason: string } | null = null;

  $: catalog = $workspaceStore.boardCatalog;
  $: device = $workspaceStore.deviceStatus;
  $: current = projectBoardId ? catalog.find((b: any) => b.id === projectBoardId) : null;
  $: label = current?.mcu?.toUpperCase?.() || current?.label || projectBoardId || "";
  $: probeShort = device.connected ? (/swd|st-?link|j-?link|cmsis/i.test(device.probe || "") ? "SWD" : device.probe || "") : "";
  $: manufacturers = [...new Set(catalog.map((b: any) => b.manufacturer ?? b.vendor).filter(Boolean))].sort() as string[];
  $: families = [...new Set(catalog.map((b: any) => b.family).filter(Boolean))].sort() as string[];
  $: groups = (() => {
    const q = query.trim().toLowerCase();
    const filtered = catalog.filter(
      (b: any) =>
        (!manufacturer || (b.manufacturer ?? b.vendor ?? "").toLowerCase() === manufacturer.toLowerCase()) &&
        (!family || (b.family ?? "") === family) &&
        (!support || b.support_status === support) &&
        (!q || b.label.toLowerCase().includes(q) || b.id.toLowerCase().includes(q) || (b.mcu ?? "").toLowerCase().includes(q) || (b.family ?? "").toLowerCase().includes(q)),
    );
    const byFamily = new Map<string, any[]>();
    for (const b of filtered) {
      const k = b.family || "Other";
      if (!byFamily.has(k)) byFamily.set(k, []);
      byFamily.get(k)!.push(b);
    }
    return [...byFamily.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([f, list]) => [f, list.sort((a, b) => a.label.localeCompare(b.label)).slice(0, 60)] as [string, any[]]);
  })();

  function choose(id: string) {
    open = false;
    void actions.setSelectedBoard(id, true);
  }

  async function detect() {
    detecting = true;
    detectNote = "";
    detected = null;
    try {
      const res = await actions.detectBoard();
      const exact = res.candidates.find(
        (c: any) => ["avrdude", "esptool", "openocd", "usb_vid_pid"].includes(c.source) && c.confidence >= 0.85,
      );
      if (exact) detected = exact as any;
      else detectNote = res.candidates.length ? "Connected hardware could not identify one exact board. Choose it from the list." : res.detail || "No board detected.";
    } catch (e) {
      detectNote = e instanceof Error ? e.message : "Detection failed.";
    } finally {
      detecting = false;
    }
  }
</script>

<svelte:window onclick={(e) => { if (open && !(e.target as HTMLElement).closest(".hc-board-picker")) open = false; }} />

<div class="hc-board-picker" style="position:relative">
  <button type="button" class="hc-chip" disabled={!hasProject} aria-haspopup="listbox" aria-expanded={open} onclick={() => (open = !open)} title={device.connected ? `${device.probe || "Debugger"} connected${device.target ? ` · ${device.target}` : ""}` : "No debugger detected"}>
    <span class="hc-dot" class:on={device.connected && !!projectBoardId}></span>
    {#if projectBoardId}
      <span class="hc-board-name">{label}</span>
      {#if current?.support_status && current.support_status !== "full"}<span class="hc-support {current.support_status}" title={SUPPORT[current.support_status]?.help}>{SUPPORT[current.support_status]?.short}</span>{/if}
      {#if probeShort}<span class="hc-sub">{probeShort}</span>{/if}
    {:else}
      <span>Board</span><span class="hc-board-muted">not selected</span>
    {/if}
    <ChevronDown size={13} />
  </button>
  {#if open}
    <div class="hc-popover" role="listbox">
      <div class="hc-popover-head">
        <div style="position:relative">
          <Search size={13} style="position:absolute;left:9px;top:10px;color:var(--hc-dim)" />
          <!-- svelte-ignore a11y_autofocus -->
          <input class="hc-input" style="padding-left:28px" placeholder={`Search ${catalog.length} boards by name, MCU or family`} bind:value={query} autofocus />
        </div>
        <div class="hc-row">
          <select class="hc-select" bind:value={manufacturer}><option value="">All manufacturers</option>{#each manufacturers as m}<option value={m}>{m}</option>{/each}</select>
          <select class="hc-select" bind:value={family}><option value="">All families</option>{#each families as f}<option value={f}>{f}</option>{/each}</select>
          <select class="hc-select" bind:value={support} aria-label="Support level"><option value="">Any support</option>{#each Object.entries(SUPPORT) as [k, v]}<option value={k}>{v.short}</option>{/each}</select>
        </div>
      </div>
      <div class="hc-popover-body">
        {#if detected}
          <div class="hc-group-label">Detected on USB</div>
          <button type="button" class="hc-option selected" title={detected.reason} onclick={() => { choose(detected!.board.id); detected = null; }}>
            <span>{detected.board.label}</span><small>{Math.round(detected.confidence * 100)}%</small>
          </button>
        {/if}
        {#if detectNote}<div class="hc-note">{detectNote}</div>{/if}
        {#if catalog.length === 0}
          <div class="hc-note">The board catalogue is empty. Open target settings to refresh it.</div>
        {/if}
        {#each groups as [fam, boards]}
          <div class="hc-group-label">{fam}</div>
          {#each boards as board}
            {@const s = SUPPORT[board.support_status] }
            <button type="button" class="hc-option" class:selected={board.id === projectBoardId}
              disabled={board.support_status === "unsupported"}
              title={s ? `${board.support_label}: ${s.help}` : ""}
              onclick={() => choose(board.id)}>
              <span>{board.label}</span>
              <small>{#if s}<span class="hc-support {board.support_status}">{s.short}</span> {/if}{board.mcu || board.id}</small>
            </button>
          {/each}
        {/each}
      </div>
      <div class="hc-popover-foot">
        <button type="button" class="hc-btn sm" disabled={detecting} onclick={detect}><Plug size={13} /> {detecting ? "Detecting…" : "Detect connected board"}</button>
        <button type="button" class="hc-btn ghost sm" onclick={() => { open = false; onAdvanced(); }}>Target settings</button>
      </div>
    </div>
  {/if}
</div>

<style>
  .hc-support { font-size: 10px; padding: 0 5px; border-radius: 4px; border: 1px solid currentColor; opacity: 0.85; }
  .hc-support.full { color: var(--hc-ok, #7bd88f); }
  .hc-support.partial { color: var(--hc-dim, #9aa0a6); }
  .hc-support.experimental { color: var(--hc-warn, #e5c07b); }
  .hc-support.unsupported { color: var(--hc-err, #e06c75); }
  .hc-option:disabled { opacity: 0.45; cursor: not-allowed; }
</style>
