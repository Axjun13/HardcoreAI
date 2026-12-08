<script lang="ts">
  // Build summary parsed from the real PlatformIO output captured by the
  // build stream. Memory figures appear only when the compiler printed them.
  import { Check, X } from "lucide-svelte";
  import type { BuildOutcome } from "../../store";
  import { parseBuildMetrics, formatBytes } from "../../lib/workflow";

  export let outcome: BuildOutcome | null = null;
  export let compiling = false;
  export let liveLog: string[] = [];
  export let fileCount = 0;
  export let lineCount = 0;
  export let onOpenLog: () => void;
  export let onFix: () => void;

  let showLog = false;
  $: metrics = parseBuildMetrics(outcome?.log ?? liveLog);
  $: tail = (compiling ? liveLog : outcome?.log ?? []).slice(-40).join("\n");
</script>

<div class="hc-card hc-build">
  <div class="hc-card-head">
    {#if compiling}
      <strong><span class="hc-working"><i></i></span>Building…</strong>
      <span class="hc-mono">{liveLog.length} lines</span>
    {:else if outcome}
      <strong>
        {#if outcome.success}<span class="hc-ok"><Check size={15} /></span>Build succeeded{:else}<span class="hc-err"><X size={15} /></span>Build failed{/if}
      </strong>
      <span class="hc-mono">{metrics.errors} errors · {metrics.warnings} warnings{outcome.durationS != null ? ` · ${outcome.durationS}s` : ""}{!outcome.success && outcome.returncode != null ? ` · exit ${outcome.returncode}` : ""}</span>
    {/if}
  </div>
  {#if !compiling && outcome}
    <div class="hc-build-stats">
      <div>
        <b>{metrics.flash ? formatBytes(metrics.flash.used) : "—"}</b>
        <small>{metrics.flash ? `Flash · ${metrics.flash.percent}% of ${formatBytes(metrics.flash.total)}` : "Flash · not reported"}</small>
      </div>
      <div>
        <b>{metrics.ram ? formatBytes(metrics.ram.used) : "—"}</b>
        <small>{metrics.ram ? `RAM · ${metrics.ram.percent}% of ${formatBytes(metrics.ram.total)}` : "RAM · not reported"}</small>
      </div>
      <div>
        <b>{fileCount || "—"}</b>
        <small>{fileCount ? `files · ${lineCount.toLocaleString()} lines` : "project files"}</small>
      </div>
    </div>
  {/if}
  {#if showLog || compiling}
    <pre class="hc-build-log">{tail || "Waiting for compiler output…"}</pre>
  {/if}
  {#if !compiling && outcome}
    <div class="hc-files-foot">
      <button type="button" class="hc-btn ghost xs" onclick={() => (showLog = !showLog)}>{showLog ? "Hide output" : "Show output"}</button>
      <button type="button" class="hc-btn ghost xs" onclick={onOpenLog}>Open in editor</button>
      {#if !outcome.success}
        <button type="button" class="hc-btn primary xs" style="margin-left:auto" onclick={onFix}>Diagnose and fix</button>
      {/if}
    </div>
  {/if}
</div>
