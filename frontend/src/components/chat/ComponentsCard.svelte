<script lang="ts">
  // Gate 2 card: the parts Research Mode selected and verified, with the
  // datasheet each claim was checked against. Rows with verifier warnings or
  // a missing datasheet are flagged: missing/unverified ones block, verifier
  // notes on a verified part are only warnings.
  import { CircleAlert } from "lucide-svelte";
  import type { ComponentRow } from "../../lib/workflow";

  export let rows: ComponentRow[] = [];
  export let stage = "ideation";
  export let busy = false;
  export let onConfirm: () => void;
  export let onGenerate: () => void;
  export let onEdit: () => void;
  export let onAsk: (text: string) => void;

  $: verificationRan = rows.some((r) => r.verified || r.warnings.length || r.needsUpload);
  // Blocking: no datasheet, or the part could not be verified at all.
  // A verified part with notes is a warning to read, not a conflict.
  const isBlocking = (r: ComponentRow) => r.needsUpload || (verificationRan && !r.verified);
  $: conflicts = rows.filter((r) => isBlocking(r) || r.warnings.length > 0);
  $: blocking = conflicts.filter(isBlocking);
  $: warningOnly = conflicts.length - blocking.length;
  $: firstConflict = blocking[0] || conflicts[0];
  const label = (r: ComponentRow) => r.needsUpload ? "datasheet missing" : !r.verified ? "not verified" : "warning";
</script>

<div class="hc-card" style="max-width: 940px">
  <table class="hc-table">
    <thead><tr><th>Ref</th><th>Part</th><th>What it drives</th><th>Source</th></tr></thead>
    <tbody>
      {#each rows as row}
        {@const isConflict = conflicts.includes(row)}
        <tr class:conflict={isConflict}>
          <td class="ref">{row.ref}</td>
          <td class="part">{row.name}{#if isConflict}&nbsp;?{/if}</td>
          <td>{isConflict && row.warnings[0] ? row.warnings[0] : row.drives}</td>
          <td class="src">
            {#if isConflict && (isBlocking(row) || !row.source?.url)}
              <span>{label(row)}</span>
            {:else if row.source?.url}
              <a href={row.source.url} target="_blank" rel="noopener noreferrer" title={row.source.url}>{row.source.label}</a>
            {:else}
              <span class="hc-dim">{verificationRan ? "no source" : "not verified yet"}</span>
            {/if}
          </td>
        </tr>
      {/each}
    </tbody>
  </table>
</div>

{#if firstConflict}
  <div class="hc-resolve">
    <span class="hc-warn"><CircleAlert size={15} /></span>
    <span class="txt"><b>{firstConflict.ref} · {firstConflict.name}</b>{isBlocking(firstConflict) ? "" : " (warning)"} — {firstConflict.needsUpload ? "no datasheet behind this part yet — upload it from the panel on the right." : firstConflict.warnings[0] || "could not be verified against a source."}</span>
    <button type="button" class="hc-btn xs" onclick={() => onAsk(`Which option is correct for ${firstConflict.ref} (${firstConflict.name})? ${firstConflict.warnings[0] || "It could not be verified against a datasheet"}. Please check the datasheet and explain which is right.`)}>Ask HardcoreAI</button>
  </div>
{/if}

<div class="hc-actions">
  {#if stage === "final_review"}
    <button type="button" class="hc-btn primary" disabled={busy} onclick={onConfirm}>Confirm all {rows.length} parts</button>
  {:else if stage === "act"}
    <button type="button" class="hc-btn primary" disabled={busy} onclick={onGenerate}>Generate firmware</button>
  {/if}
  {#if stage !== "act"}
    <button type="button" class="hc-btn" onclick={onEdit}>Edit a part</button>
  {/if}
  {#if conflicts.length}
    <span class="hc-dim" style="font-size:12px">
      {#if blocking.length}{blocking.length} {blocking.length === 1 ? "part needs" : "parts need"} a datasheet or verification{#if warningOnly}, {/if}{/if}{#if warningOnly}{warningOnly} {warningOnly === 1 ? "warning" : "warnings"} to read (not blocking){/if}
    </span>
  {/if}
</div>
