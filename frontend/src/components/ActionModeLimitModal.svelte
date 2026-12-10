<script lang="ts">
  import { Check, X, Zap } from "lucide-svelte";
  import { api } from "../api";

  export let onClose: () => void;
  /** "code": asked once after the agent generated code; "limit": daily cap hit. */
  export let reason: "code" | "limit" = "limit";
  export let limitTokens = 500_000;
  let saving = false;
  let saved = false;
  let error = "";

  $: limitLabel = limitTokens >= 1_000_000 ? `${+(limitTokens / 1_000_000).toFixed(1)}M` : `${Math.round(limitTokens / 1000)}k`;

  async function respond(willingToPay: boolean) {
    if (saving || saved) return;
    saving = true;
    error = "";
    try {
      await api.saveWillingnessResponse(willingToPay, reason === "code" ? "code_generated" : "action_limit");
      saved = true;
      window.setTimeout(onClose, 800);
    } catch (cause) {
      error = cause instanceof Error ? cause.message : "Unable to save your response.";
    } finally {
      saving = false;
    }
  }
</script>

<div class="action-limit-backdrop" role="presentation">
  <div class="action-limit-modal" role="dialog" aria-modal="true" aria-labelledby="action-limit-title">
    <button class="close" type="button" aria-label="Close" onclick={onClose}><X size={17} /></button>
    <div class="icon"><Zap size={20} /></div>
    {#if reason === "code"}
      <p class="eyebrow">YOUR FIRMWARE IS READY</p>
      <h2 id="action-limit-title">HardcoreAI just wrote your code</h2>
      <p>Review the generated files in the chat, then build and flash when you're ready.</p>
    {:else}
      <p class="eyebrow">FREE ACTION MODE</p>
      <h2 id="action-limit-title">Daily Free Limit Reached</h2>
      <p>You’ve used your {limitLabel} free Action Mode tokens for today. Your allowance resets at 00:00 UTC (05:30 IST).</p>
    {/if}
    <p class="question">Would you be willing to pay for Hardcore AI to continue using the full platform?</p>
    <div class="choices">
      <button type="button" disabled={saving || saved} onclick={() => respond(true)}>YES</button>
      <button type="button" disabled={saving || saved} onclick={() => respond(false)}>NO</button>
    </div>
    {#if saved}<p class="saved"><Check size={16} /> Thanks — your response was saved.</p>{/if}
    {#if error}<p class="error">{error}</p>{/if}
  </div>
</div>

<style>
  .action-limit-backdrop{position:fixed;inset:0;z-index:1300;display:grid;place-items:center;padding:20px;background:rgba(3,4,10,.76);backdrop-filter:blur(5px)}
  .action-limit-modal{position:relative;width:min(470px,100%);padding:30px;border:1px solid rgba(139,92,246,.5);border-radius:14px;background:var(--bg-secondary,#11111a);box-shadow:0 25px 80px #000b;color:var(--text-active,#f8fafc)}
  .close{position:absolute;top:14px;right:14px;padding:6px;border:1px solid var(--border-color,#292938);border-radius:6px;background:transparent;color:var(--text-muted,#94a3b8);cursor:pointer}.icon{display:grid;place-items:center;width:38px;height:38px;margin-bottom:15px;border-radius:10px;background:rgba(139,92,246,.14);color:var(--accent-violet-hover,#a78bfa)}.eyebrow{margin:0 0 5px;color:var(--accent-violet-hover,#a78bfa);font-size:10px;font-weight:700;letter-spacing:.12em}.action-limit-modal h2{margin:0 0 10px;font-size:21px}.action-limit-modal p{color:var(--text-muted,#a1a1aa);line-height:1.5}.question{margin-top:20px;color:var(--text-active,#fff)!important;font-weight:650}.choices{display:flex;gap:10px;margin-top:18px}.choices button{flex:1;padding:12px;border:0;border-radius:7px;background:var(--accent-violet,#7c3aed);color:#fff;font-weight:800;cursor:pointer}.choices button:last-child{background:var(--bg-tertiary,#191923);border:1px solid var(--border-color,#292938)}.choices button:disabled{opacity:.6;cursor:default}.saved{display:flex;gap:7px;align-items:center;color:#86efac!important}.error{color:#fca5a5!important}
</style>
