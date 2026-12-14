<script lang="ts">
  import { X } from "lucide-svelte";
  import { toasts, dismissToast } from "../../lib/toast";
</script>

<div class="hc-toasts" aria-live="assertive">
  {#each $toasts as t (t.id)}
    <div class="hc-toast {t.kind}" role={t.kind === "error" ? "alert" : "status"}>
      <span>{t.message}</span>
      <button type="button" class="hc-icon-btn" title="Dismiss" onclick={() => dismissToast(t.id)}><X size={12} /></button>
    </div>
  {/each}
</div>

<style>
  .hc-toasts {
    position: fixed;
    right: 16px;
    bottom: 16px;
    z-index: 1000;
    display: flex;
    flex-direction: column;
    gap: 8px;
    max-width: min(420px, calc(100vw - 32px));
  }
  .hc-toast {
    display: flex;
    align-items: flex-start;
    gap: 10px;
    padding: 10px 12px;
    border-radius: 8px;
    border: 1px solid var(--border, #333);
    background: var(--bg-elevated, #1b1b1b);
    color: var(--text, #eee);
    font-size: 0.8rem;
    line-height: 1.45;
    box-shadow: 0 6px 24px rgba(0, 0, 0, 0.35);
    white-space: pre-wrap;
    word-break: break-word;
  }
  .hc-toast.error {
    border-color: var(--danger, #d9534f);
  }
  .hc-toast span {
    flex: 1;
  }
</style>
