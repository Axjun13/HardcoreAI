<script lang="ts">
  // Serial / Build / Problems / Registers. Build and Problems come from the
  // real PlatformIO stream; Serial is the live port monitor (lib/serial.ts).
  import { onMount, tick } from "svelte";
  import { workspaceStore, actions } from "../../store";
  import { parseProblems } from "../../lib/workflow";
  import { serial, DEFAULT_BAUDS, refreshPorts, connect, disconnect, setBaud, setPort, setLineEnding, send } from "../../lib/serial";
  import { CircleAlert, TriangleAlert, Copy, Check, RefreshCw, Send } from "lucide-svelte";

  export let onAsk: (text: string) => void;

  let logEl: HTMLDivElement;
  let copied = false;
  let serialInput = "";
  let followTail = true;

  $: sr = $serial;
  $: live = sr.state === "open" || sr.state === "paused" || sr.state === "connecting";
  onMount(() => {
    if (!$serial.ports.length) void refreshPorts();
  });

  async function submitSerial(e: Event) {
    e.preventDefault();
    if (!serialInput) return;
    if (await send(serialInput)) serialInput = "";
  }

  function onLogScroll() {
    if (!logEl) return;
    followTail = logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight < 40;
  }

  $: s = $workspaceStore;
  // The store keeps 4 tabs: terminal (serial), memory (build output), registers, plotter.
  $: tab = s.activeBottomTab === "terminal" ? "serial" : s.activeBottomTab === "registers" ? "registers" : problemsOpen ? "problems" : "build";
  let problemsOpen = false;
  $: problems = parseProblems(s.buildLogs);
  $: errorCount = problems.filter((p) => p.severity === "error").length;

  // Follow new output unless the user scrolled up to read older lines.
  $: if (logEl && followTail && (s.serialLogs || s.buildLogs)) tick().then(() => logEl?.scrollTo({ top: logEl.scrollHeight }));

  function setTab(t: "serial" | "build" | "problems" | "registers") {
    problemsOpen = t === "problems";
    actions.setBottomTab(t === "serial" ? "terminal" : t === "registers" ? "registers" : "memory");
  }

  function cls(line: string) {
    if (/error|failed|fault/i.test(line)) return "err";
    if (/warning/i.test(line)) return "warn";
    if (/success|succeeded|\bok\b|SUCCESS/i.test(line)) return "ok";
    return "";
  }

  function splitTs(line: string) {
    const m = line.match(/^(\d{1,2}:\d{2}:\d{2}(?:\.\d+)?)\s+(.*)$/);
    return m ? { ts: m[1], text: m[2] } : { ts: "", text: line };
  }

  async function copyBuild() {
    try {
      await navigator.clipboard.writeText(s.buildLogs.join("\n"));
      copied = true;
      setTimeout(() => (copied = false), 1200);
    } catch {}
  }

  function openProblem(file: string) {
    const rel = file.replace(/\\/g, "/");
    const match = Object.keys(s.fileContents).find((p) => rel.endsWith(p.replace(/^\//, "")));
    if (match) actions.setActiveFile(match);
  }

  function clear() {
    if (tab === "serial") workspaceStore.update((x) => ({ ...x, serialLogs: [] }));
    else if (tab === "build") actions.clearBuildLogs();
  }
</script>

<div class="hc-bottom" style="height:var(--hc-bottom-h, 260px)">
  <div class="hc-bottom-tabs" role="tablist">
    <button type="button" role="tab" class="hc-bottom-tab" class:active={tab === "serial"} onclick={() => setTab("serial")}>Serial</button>
    <button type="button" role="tab" class="hc-bottom-tab" class:active={tab === "build"} onclick={() => setTab("build")}>Build</button>
    <button type="button" role="tab" class="hc-bottom-tab" class:active={tab === "problems"} onclick={() => setTab("problems")}>Problems{#if problems.length}<span class="n">{problems.length}</span>{/if}</button>
    {#if s.isDebugging || s.registers.length}
      <button type="button" role="tab" class="hc-bottom-tab" class:active={tab === "registers"} onclick={() => setTab("registers")}>Registers</button>
    {/if}
    <span class="sp"></span>
    {#if tab === "serial"}
      <span class="hc-port hc-serial-bar">
        <span class="hc-dot" class:on={sr.state === "open"} class:warn={sr.state === "paused" || sr.state === "connecting"} class:bad={sr.state === "error"} title={sr.message || sr.state}></span>
        <select value={sr.port} disabled={live} onchange={(e) => setPort(e.currentTarget.value)} aria-label="Serial port">
          {#if !sr.ports.length}<option value="">no ports</option>{:else if !sr.port}<option value="">choose port</option>{/if}
          {#each sr.ports as p}<option value={p.port}>{p.port}{p.description && p.description !== "n/a" ? ` · ${p.description}` : ""}</option>{/each}
        </select>
        <button type="button" class="hc-icon-btn" title="Refresh ports" aria-label="Refresh ports" disabled={sr.loadingPorts || live} onclick={() => refreshPorts()}><RefreshCw size={12} /></button>
        <select value={sr.baud} onchange={(e) => setBaud(Number(e.currentTarget.value))} aria-label="Baud rate">
          {#each DEFAULT_BAUDS as b}<option value={b}>{b} baud</option>{/each}
        </select>
        {#if live}
          <button type="button" class="hc-btn xs" onclick={() => disconnect()}>{sr.state === "paused" ? "Paused · Stop" : sr.state === "connecting" ? "Connecting…" : "Disconnect"}</button>
        {:else}
          <button type="button" class="hc-btn primary xs" disabled={!sr.port} onclick={() => connect()}>Connect</button>
        {/if}
      </span>
    {/if}
    {#if tab === "build"}
      <button type="button" class="hc-btn xs" disabled={!s.buildLogs.length} onclick={copyBuild}>{#if copied}<Check size={12} /> Copied{:else}<Copy size={12} /> Copy{/if}</button>
    {/if}
    {#if tab === "serial" || tab === "build"}
      <button type="button" class="hc-btn xs" onclick={clear}>Clear</button>
    {/if}
  </div>

  <div class="hc-log" bind:this={logEl} onscroll={onLogScroll}>
    {#if tab === "serial"}
      {#each s.serialLogs as raw}
        {@const l = splitTs(raw)}
        <div class="ln">{#if l.ts}<span class="ts">{l.ts}</span>{/if}<span class={cls(l.text)}>{l.text}</span></div>
      {:else}
        <div class="hc-log-empty">{sr.state === "open" ? `Connected to ${sr.port} at ${sr.baud} baud. Waiting for the board to print…` : sr.message || "Pick the board's port and Connect to see what it prints. The port is released automatically while flashing."}</div>
      {/each}
    {:else if tab === "build"}
      {#each s.buildLogs as line}
        <div class="ln"><span class={cls(line)}>{line}</span></div>
      {:else}
        <div class="hc-log-empty">No build yet. Use Rebuild in the top bar or ask HardcoreAI to build.</div>
      {/each}
    {:else if tab === "problems"}
      {#each problems as p}
        <button type="button" class="hc-problem" onclick={() => openProblem(p.file)}>
          <span class={p.severity === "error" ? "hc-err" : "hc-warn"}>{#if p.severity === "error"}<CircleAlert size={13} />{:else}<TriangleAlert size={13} />{/if}</span>
          <span>{p.message} <small>{p.file.split(/[\\/]/).pop()}:{p.line}:{p.column}</small></span>
        </button>
      {:else}
        <div class="hc-log-empty">{!s.lastBuild ? "Problems appear after a build." : s.lastBuild.success ? "No compiler errors or warnings in the last build." : s.lastBuild.reason || "The last build failed before the compiler reported anything. See Build Output."}</div>
      {/each}
    {:else}
      {#if s.isDebugging}
        {#each s.debugRegisters as reg}
          <div class="ln"><span class="ts">{reg.name.toUpperCase()}</span><span>{reg.value}</span></div>
        {:else}
          <div class="hc-log-empty">Registers are available while the target is halted.</div>
        {/each}
      {:else}
        {#each s.registers as reg}
          <div class="ln"><span class="ts">{reg.name}</span><span>{reg.value}</span><span class="hc-dim">{reg.description}</span></div>
        {/each}
      {/if}
    {/if}
  </div>

  {#if tab === "serial"}
    <form class="hc-bottom-input hc-serial-send" onsubmit={submitSerial}>
      <input class="hc-input" placeholder={sr.state === "open" ? "Send to the board…" : "Connect to send"} disabled={sr.state !== "open"} bind:value={serialInput} aria-label="Text to send" />
      <select value={sr.lineEnding} onchange={(e) => setLineEnding(e.currentTarget.value as any)} aria-label="Line ending">
        <option value="lf">LF</option><option value="crlf">CR+LF</option><option value="cr">CR</option><option value="none">No ending</option>
      </select>
      <button type="submit" class="hc-btn sm" disabled={sr.state !== "open" || !serialInput}><Send size={12} /> Send</button>
      {#if s.serialLogs.length}
        <button type="button" class="hc-btn sm" onclick={() => onAsk(`Here is the latest serial output from the board. What does it tell us, and is anything wrong?\n\n\`\`\`\n${s.serialLogs.slice(-60).join("\n")}\n\`\`\``)}>Ask about this output</button>
      {/if}
    </form>
  {:else if tab === "problems" && errorCount}
    <div class="hc-bottom-input">
      <span class="sp" style="flex:1"></span>
      <button type="button" class="hc-btn sm" onclick={() => onAsk("The firmware build has compiler errors. Diagnose them from the build output and propose a fix.")}>Ask HardcoreAI to fix</button>
    </div>
  {/if}
</div>
