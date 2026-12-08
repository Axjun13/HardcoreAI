<script lang="ts">
  // Files the agent wrote or proposed in its latest run, read from the live
  // agent stream (code + proposal steps). Clicking a file opens it in the Editor.
  import { Folder } from "lucide-svelte";
  import type { GeneratedFile } from "../../lib/workflow";

  export let projectName = "project";
  export let files: GeneratedFile[] = [];
  export let streaming = false;
  export let onOpen: (file: GeneratedFile) => void;
  export let onApplyAll: (() => void) | null = null;

  $: totalLines = files.reduce((n, f) => n + (f.lines || 0), 0);
  $: pendingCount = files.filter((f) => f.state === "pending").length;
  const sym = (s: GeneratedFile["state"]) => (s === "writing" || s === "pending" ? "~" : s === "deleted" ? "−" : s === "rejected" ? "×" : "+");
  const right = (f: GeneratedFile) =>
    f.state === "writing" ? "writing…" : f.state === "pending" ? "awaiting apply" : f.state === "rejected" ? "dismissed" : f.state === "deleted" ? "deleted" : f.lines ?? "";
</script>

<div class="hc-card hc-files">
  <div class="hc-card-head">
    <strong><Folder size={13} style="vertical-align:-2px;margin-right:6px" />{projectName}/</strong>
    <span>{files.length} {files.length === 1 ? "file" : "files"} · {totalLines.toLocaleString()} lines{streaming ? " · in progress" : ""}</span>
  </div>
  <div style="padding:6px 0">
    {#each files as file}
      <button type="button" class="hc-file-row {file.state}" onclick={() => onOpen(file)} title="Open in editor">
        <span class="sym">{sym(file.state)}</span>
        <span class="name" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{file.path.replace(/^\/+/, "")}</span>
        <span class="n">{right(file)}</span>
      </button>
    {/each}
  </div>
  {#if pendingCount && onApplyAll}
    <div class="hc-files-foot">
      <span class="hc-muted" style="font-size:12px;align-self:center">{pendingCount} {pendingCount === 1 ? "change waits" : "changes wait"} for your approval</span>
      <button type="button" class="hc-btn primary xs" style="margin-left:auto" onclick={onApplyAll}>Apply all</button>
    </div>
  {/if}
</div>
