<script lang="ts">
  // GDB session view (existing debug actions/state).
  import { workspaceStore, actions } from "../../store";
  import { Play, Pause, CornerRightDown, CornerDownRight, CornerRightUp, Square, Bug, X } from "lucide-svelte";

  $: s = $workspaceStore;
</script>

<div class="hc-debug">
  <div class="row" style="font-family:var(--hc-font);font-size:12px;margin-top:4px">
    <span>{s.isDebugging ? (s.debugHalted ? `Halted · ${s.debugCurrentFile?.split(/[\\/]/).pop() ?? "?"}:${s.debugCurrentLine ?? "?"}` : "Running") : "Not debugging"}</span>
  </div>
  <div class="tools">
    {#if !s.isDebugging}
      <button type="button" class="hc-btn xs" disabled={s.isCompiling || s.isFlashing} onclick={() => actions.startDebugging()}><Bug size={12} /> Start debugging</button>
    {:else}
      {#if s.debugHalted}
        <button type="button" class="hc-icon-btn" title="Continue" onclick={actions.continueExecution}><Play size={13} /></button>
      {:else}
        <button type="button" class="hc-icon-btn" title="Pause" onclick={actions.pauseExecution}><Pause size={13} /></button>
      {/if}
      <button type="button" class="hc-icon-btn" title="Step over" disabled={!s.debugHalted} onclick={actions.stepOver}><CornerRightDown size={13} /></button>
      <button type="button" class="hc-icon-btn" title="Step into" disabled={!s.debugHalted} onclick={actions.stepInto}><CornerDownRight size={13} /></button>
      <button type="button" class="hc-icon-btn" title="Step out" disabled={!s.debugHalted} onclick={actions.stepOut}><CornerRightUp size={13} /></button>
      <button type="button" class="hc-icon-btn" title="Stop" onclick={actions.stopDebugging}><Square size={12} /></button>
    {/if}
  </div>

  <h5>Call stack</h5>
  {#each s.debugCallStack as frame}
    <div class="row"><span>{frame.function}</span><span>{frame.file ? `${frame.file.split("/").pop()}:${frame.line}` : ""}</span></div>
  {:else}<div class="hc-dim">Not available</div>{/each}

  <h5>Locals</h5>
  {#each s.debugLocals as local}
    <div class="row"><span>{local.name}</span><span>{local.value}</span></div>
  {:else}<div class="hc-dim">No locals</div>{/each}

  <h5>Breakpoints</h5>
  {#each s.debugBreakpoints as bp}
    <div class="row">
      <span>{bp.file.split("/").pop()}:{bp.line}</span>
      <button type="button" class="hc-icon-btn" style="width:18px;height:18px" title="Remove" onclick={() => actions.toggleBreakpoint(bp.file, bp.line)}><X size={11} /></button>
    </div>
  {:else}<div class="hc-dim">Click the gutter in the editor to add one.</div>{/each}

  {#if s.debugLog.length}
    <h5>Debug log</h5>
    {#each s.debugLog.slice(-60) as l}<div class="row"><span style="white-space:pre-wrap">{l}</span></div>{/each}
  {/if}
</div>
