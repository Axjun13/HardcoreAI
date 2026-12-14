<script lang="ts">
  // A square file card, as in the message box and above sent messages.
  import { X, LoaderCircle, AlertCircle } from "lucide-svelte";
  import type { RagDocStatus } from "../../store";
  import { fileExtension, type AttachmentKind } from "../../lib/attachments";

  export let name: string;
  export let kind: AttachmentKind | "" = "";
  /** Indexing state from the document library; undefined = not tracked. */
  export let status: RagDocStatus | undefined = undefined;
  export let error = "";
  export let onRemove: (() => void) | null = null;

  $: pending = status === "Uploading..." || status === "Indexing...";
  $: failed = status === "Failed" || status === "No text";
  $: caption = pending
    ? (status === "Uploading..." ? "Uploading…" : "Indexing…")
    : failed
      ? (status === "No text" ? "No text" : "Failed")
      : kind === "schematic" ? "Schematic" : kind === "datasheet" ? "Datasheet" : "Document";
</script>

<div class="hc-tile" class:failed title={failed && error ? `${name}\n${error}` : name}>
  <div class="hc-tile-name">{name}</div>
  <div class="hc-tile-foot">
    <span class="hc-tile-ext">{fileExtension(name)}</span>
    <span class="hc-tile-cap">
      {#if pending}<LoaderCircle size={11} class="hc-spin" />{:else if failed}<AlertCircle size={11} />{/if}
      {caption}
    </span>
  </div>
  {#if onRemove}
    <button type="button" class="hc-tile-x" title="Remove {name}" aria-label="Remove {name}" onclick={onRemove}><X size={11} /></button>
  {/if}
</div>
