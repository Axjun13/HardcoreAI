<script lang="ts">
  import BrandLogo from "../shell/BrandLogo.svelte";
  // Editor-side Copilot: the same agent conversation as the Chat workspace,
  // scoped to the open file. Messages go through actions.sendAiMessage.
  import { tick } from "svelte";
  import { workspaceStore, actions, DIFF_PREFIX } from "../../store";
  import { ArrowUp, X } from "lucide-svelte";
  import MessageView from "../chat/MessageView.svelte";

  export let workingPhrase = "Working";
  export let onClose: () => void;

  let input = "";
  let scroller: HTMLDivElement;

  $: s = $workspaceStore;
  $: file = s.activeFile && !s.activeFile.startsWith(DIFF_PREFIX) ? s.activeFile.replace(/^\//, "") : "";
  $: streaming = s.aiMessages.some((m) => m.sender === "ai" && m.streaming);
  // Show the most recent part of the shared conversation.
  $: recent = s.aiMessages.filter((m) => m.id !== "default-greeting").slice(-24);
  $: if (recent && scroller) tick().then(() => scroller?.scrollTo({ top: scroller.scrollHeight }));

  function send() {
    const text = input.trim();
    if (!text) return;
    // Give the agent the file in view unless the user already tagged one.
    const scoped = file && !/@\S/.test(text) ? `In @${file}: ${text}` : text;
    actions.sendAiMessage(scoped);
    input = "";
  }
</script>

<aside class="hc-copilot" aria-label="Copilot">
  <div class="hc-copilot-head">
    <BrandLogo size={16} label="" /> Copilot
    <span class="f" title={file}>{file.split("/").pop() || ""}</span>
    <button type="button" class="hc-icon-btn" title="Hide Copilot" onclick={onClose}><X size={13} /></button>
  </div>
  <div class="hc-copilot-scroll" bind:this={scroller}>
    {#each recent as msg (msg.id)}
      <MessageView {msg} variant="copilot" {workingPhrase} onDraft={(t) => (input = t)} />
    {:else}
      <div class="hc-empty" style="padding:6px 2px">Ask about the open file — why a delay is there, what a register does, or for a change. Suggested edits appear here with Apply and Dismiss.</div>
    {/each}
  </div>
  <div class="hc-copilot-input">
    {#if streaming}
      <div class="hc-actions" style="margin-bottom:8px;justify-content:space-between">
        <span class="hc-working"><i></i>{workingPhrase}…</span>
        <button type="button" class="hc-btn xs" onclick={() => actions.cancelAiMessage()}>Stop</button>
      </div>
    {/if}
    <form onsubmit={(e) => { e.preventDefault(); send(); }}>
      <input placeholder={file ? "Ask about this file" : "Ask HardcoreAI"} bind:value={input} />
      <button type="submit" class="hc-send" style="width:26px;height:26px" disabled={!input.trim()} title={streaming ? "Queue follow-up" : "Send"}><ArrowUp size={13} /></button>
    </form>
  </div>
</aside>
