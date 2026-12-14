<script lang="ts">
  import BrandLogo from "../shell/BrandLogo.svelte";
  import AttachmentTile from "./AttachmentTile.svelte";
  import { splitAttachments } from "../../lib/attachments";
  // Renders one agent conversation message. Shared by the Chat workspace
  // (compact proposal rows) and the Editor Copilot (inline diffs). All
  // actions route to the existing store actions — no local simulation.
  import { actions, workspaceStore, type ChatMessage } from "../../store";
  import { renderMarkdown, computeProposalDiff, parseDiff, diffStats } from "../../lib/markdown";
  import { ChevronRight } from "lucide-svelte";
  import { openDoc } from "../../lib/docPanel";

  export let msg: ChatMessage;
  /** Chat view keeps proposals compact; Copilot shows full diffs inline. */
  export let variant: "chat" | "copilot" = "chat";
  export let workingPhrase = "Working";
  export let onDraft: (text: string) => void = () => {};
  export let onOpenEditor: () => void = () => {};

  let radio = "";
  let checks: string[] = [];
  let dropdown = "";
  let otherOpen = false;
  let otherText = "";
  let expanded: Record<string, boolean> = {};

  // The agent may edit one file several times in a run: show it once, as the
  // change from the file before the run to its final proposed content.
  $: proposals = (() => {
    const byPath = new Map<string, any>();
    for (const step of (msg.steps || []).filter((s) => s.kind === "proposal")) {
      const key = step.path || "";
      const first = byPath.get(key);
      byPath.set(key, first ? { ...step, old: first.old } : step);
    }
    return [...byPath.values()];
  })();
  $: applying = $workspaceStore.applyingProposals?.msgId === msg.id ? $workspaceStore.applyingProposals : null;
  $: pending = proposals.filter((p) => (p.decision || "pending") === "pending");
  $: traceSteps = (msg.steps || []).filter((s) => s.kind !== "proposal" && s.kind !== "code");
  $: codeSteps = (msg.steps || []).filter((s) => s.kind === "code");
  // In chat, the generated-files card summarises code; keep only the last few
  // trace lines visible so the conversation stays readable.
  $: visibleTrace = variant === "chat" && !showAllTrace ? traceSteps.slice(-4) : traceSteps;
  let showAllTrace = false;

  function submit(value: string | string[]) {
    msg.selectedValue = value;
    actions.sendAiMessage(Array.isArray(value) ? value.join(", ") : value);
  }

  function argsSummary(args: Record<string, any> | undefined) {
    if (!args) return "";
    const first = args.path ?? args.file ?? args.query ?? args.name ?? Object.values(args)[0];
    if (first === undefined) return "";
    const s = typeof first === "string" ? first : JSON.stringify(first);
    return s.length > 80 ? s.slice(0, 80) + "…" : s;
  }

  function internalLabel(text: string): string {
    if (text.startsWith("The final research plan is approved. Enter Act mode now.")) return "Plan approved — writing the firmware";
    if (text.startsWith("The firmware just built successfully.")) return "Build succeeded — sent to HardcoreAI for review";
    if (/^The firmware build just (FAILED|failed)/.test(text)) return "Build failed — sent to HardcoreAI to diagnose";
    return "";
  }

  // Review a proposed change beside the chat.
  function openDiff(path: string) {
    openDoc({ kind: "proposal", msgId: msg.id, path });
  }
</script>

{#if msg.sender === "user" && internalLabel(msg.text)}
  <!-- Automatic instructions the app sends on the user's behalf. -->
  <div class="hc-trace-line" title={msg.text}><span class="k">✓</span><span class="v" style="font-family:var(--hc-font);font-size:12.5px">{internalLabel(msg.text)}</span></div>
{:else if msg.sender === "user"}
  {@const parts = splitAttachments(msg.text)}
  <div class="hc-msg-user">
    {#if parts.files.length}
      <div class="hc-tiles">
        {#each parts.files as file (file.name)}
          {@const doc = $workspaceStore.ragDocuments.find((d) => d.name === file.name)}
          <AttachmentTile name={file.name} kind={file.kind} status={doc?.status} error={doc?.error || ""} />
        {/each}
      </div>
    {/if}
    {#if parts.text}<div class="hc-bubble">{parts.text}</div>{/if}
  </div>
{:else}
  <div class="hc-msg-ai">
    <div class="hc-ai-mark" aria-hidden="true"><BrandLogo size={14} label="" /></div>
    <div class="hc-ai-body">
      {#if traceSteps.length}
        <div class="hc-trace">
          {#if variant === "chat" && traceSteps.length > 4}
            <button type="button" class="hc-btn ghost xs" style="align-self:flex-start" onclick={() => (showAllTrace = !showAllTrace)}>
              {showAllTrace ? "Hide steps" : `Show all ${traceSteps.length} steps`}
            </button>
          {/if}
          {#each visibleTrace as step}
            {#if step.kind === "call"}
              <div class="hc-trace-line"><span class="k">›</span><span class="v">{step.name}{argsSummary(step.args) ? ` ${argsSummary(step.args)}` : ""}</span></div>
            {:else if step.kind === "think"}
              <div class="hc-trace-line"><span class="k">·</span><span class="v">{step.text}</span></div>
            {:else if step.kind === "result"}
              {#if step.result && step.result.includes("=== Unified Diff ===") && variant === "copilot"}
                <pre class="hc-diff">{#each parseDiff(step.result) as line}<span class={line.type}>{line.text}</span>{/each}</pre>
              {:else}
                <div class="hc-trace-line"><span class="k">↳</span><span class="v">{(step.result || "").split("\n")[0]}</span></div>
              {/if}
            {:else if step.kind === "note"}
              <div class="hc-trace-line"><span class="k">–</span><span class="v">{step.text}</span></div>
            {:else if step.kind === "error"}
              <div class="hc-trace-line err"><span class="k">!</span><span class="v">{step.text}</span></div>
            {/if}
          {/each}
        </div>
      {/if}

      {#if variant === "copilot" && codeSteps.length}
        {#each codeSteps as step}
          <div class="hc-card">
            <div class="hc-card-head"><span class="hc-mono">{step.path}</span><span class="hc-ok">generated</span></div>
            <pre class="hc-diff">{#each (step.code || "").split("\n").slice(0, 60) as line}<span>{line}</span>{/each}</pre>
          </div>
        {/each}
      {/if}

      {#if msg.thinking && msg.thinking.trim()}
        <div class="hc-thinking">
          <button type="button" onclick={() => (msg.thinkingCollapsed = !msg.thinkingCollapsed)}>
            {msg.thinkingCollapsed ? "▸" : "▾"} {msg.thinkingDone ? "Thought" : "Thinking…"}
          </button>
          {#if !msg.thinkingCollapsed}<p>{msg.thinking}</p>{/if}
        </div>
      {/if}

      {#if msg.text && msg.text.trim()}
        <div class="chat-markdown">{@html renderMarkdown(msg.text)}</div>
      {/if}

      {#if proposals.length}
        <div class="hc-proposals">
          {#each proposals as step}
            {@const stats = diffStats(step.old || "", step.deleted ? "" : step.code || "")}
            <div class="hc-proposal {step.decision || 'pending'}">
              <span class="p">
                {step.deleted ? "− " : (step.old ? "~ " : "+ ")}{step.path}
                <span class="delta"><span class="add">+{stats.add}</span> <span class="del">−{stats.del}</span></span>
              </span>
              <span class="hc-actions" style="gap:4px">
                {#if (step.decision || "pending") === "pending"}
                  {#if variant === "copilot"}
                    <button type="button" class="hc-btn ghost xs" onclick={() => (expanded[step.path || ""] = !expanded[step.path || ""])}>{expanded[step.path || ""] ? "Hide" : "Diff"}</button>
                  {:else}
                    <button type="button" class="hc-btn ghost xs" onclick={() => openDiff(step.path || "")}>Review</button>
                  {/if}
                  <button type="button" class="hc-btn ghost xs" onclick={() => actions.rejectProposal(msg.id, step.path || "")}>Dismiss</button>
                  <button type="button" class="hc-btn primary xs" onclick={() => actions.approveProposal(msg.id, step.path || "")}>Apply</button>
                {:else}
                  <span class={step.decision === "allowed" ? "hc-ok" : "hc-dim"} style="font-family:var(--hc-font);font-size:11.5px">{step.decision === "allowed" ? "applied" : "dismissed"}</span>
                  {#if variant === "chat" && !step.deleted}
                    <button type="button" class="hc-btn ghost xs" onclick={() => openDoc({ kind: step.decision === "allowed" ? "file" : "proposal", msgId: msg.id, path: step.path || "" })}>View</button>
                  {/if}
                {/if}
              </span>
            </div>
            {#if variant === "copilot" && expanded[step.path || ""]}
              <pre class="hc-diff">{#each computeProposalDiff(step.old || "", step.deleted ? "" : step.code || "") as line}<span class={line.type}>{line.text}</span>{/each}</pre>
            {/if}
          {/each}
          {#if pending.length > 1}
            <div class="hc-proposal-bar">
              <button type="button" class="hc-btn sm" onclick={() => { actions.openAllDiffProposals(msg.id); onOpenEditor(); }}>Review all in editor</button>
              <button type="button" class="hc-btn primary sm" disabled={!!applying} onclick={() => actions.approveAllProposals(msg.id)}>{applying ? `Applying ${applying.done}/${applying.total}…` : `Apply all ${pending.length}`}</button>
            </div>
          {/if}
        </div>
      {/if}

      {#if msg.verification && msg.verification.files?.length}
        {@const v = msg.verification}
        {@const hw = v.checks.find((c) => c.level === "hardware_confirmed")}
        {@const built = v.checks.find((c) => c.level === "compiled")}
        <div class="hc-verify">
          <div class="hc-eyebrow">Verification</div>
          <p class="hc-verify-summary">{v.summary}</p>
          <ul>
            {#each v.checks.filter((c) => c.level !== "generated") as check}
              <li class={check.status} title={check.detail}>
                <span class="mark">{check.status === "passed" ? "✓" : check.status === "warnings" ? "!" : check.status === "failed" ? "✗" : "–"}</span>
                <span class="name">{check.label}</span>
                <span class="state">{check.status === "not_run" ? "not run" : check.status}</span>
              </li>
              {#if (check.status === "failed" || check.status === "warnings") && check.data?.issues?.length}
                <li class="issues">
                  {#each check.data.issues.slice(0, 4) as item}<div>{item.severity}: {item.message}</div>{/each}
                </li>
              {/if}
            {/each}
          </ul>
          {#if hw && hw.status === "not_run" && built && (built.status === "passed" || built.status === "warnings") && !msg.streaming}
            <div class="hc-actions">
              <span class="hc-dim" style="font-size:11.5px">Flashed it? Tell us how it went:</span>
              <button type="button" class="hc-btn primary xs" onclick={() => actions.confirmRunOnHardware(msg.id, true)}>Works on my board</button>
              <button type="button" class="hc-btn ghost xs" onclick={() => actions.confirmRunOnHardware(msg.id, false)}>Doesn't work</button>
            </div>
          {/if}
        </div>
      {/if}

      {#if msg.streaming}
        <div class="hc-working" aria-live="polite"><i></i>{workingPhrase}…</div>
      {/if}

      {#if msg.status === "waiting_for_user" && msg.options && msg.options.length > 0}
        {#if msg.submitted}
          <div class="hc-submitted">Answered: <b>{Array.isArray(msg.selectedValue) ? msg.selectedValue.join(", ") : msg.selectedValue || "—"}</b></div>
        {:else if msg.inputType === "checkbox"}
          <div class="hc-choices">
            {#each msg.options as option}
              <button type="button" class="hc-choice" class:on={checks.includes(option)} onclick={() => (checks = checks.includes(option) ? checks.filter((o) => o !== option) : [...checks, option])}>{option}</button>
            {/each}
          </div>
          <div class="hc-actions"><button type="button" class="hc-btn primary sm" disabled={!checks.length} onclick={() => submit(checks)}>Confirm {checks.length || ""}</button></div>
        {:else if msg.inputType === "radio" || msg.inputType === "select"}
          <div class="hc-choices">
            {#each msg.options as option}
              <button type="button" class="hc-choice" class:on={(msg.inputType === "radio" ? radio : dropdown) === option} onclick={() => (msg.inputType === "radio" ? (radio = option) : (dropdown = option))}>{option}</button>
            {/each}
          </div>
          <div class="hc-actions"><button type="button" class="hc-btn primary sm" disabled={!(msg.inputType === "radio" ? radio : dropdown)} onclick={() => submit(msg.inputType === "radio" ? radio : dropdown)}>Confirm</button></div>
        {:else}
          <div class="hc-choices">
            {#each msg.options as option}
              {#if option.toLowerCase().startsWith("other")}
                <button type="button" class="hc-choice" class:on={otherOpen} onclick={() => (otherOpen = !otherOpen)}>{option}</button>
              {:else}
                <button type="button" class="hc-choice" onclick={() => submit(option)}>{option}</button>
              {/if}
            {/each}
          </div>
          {#if otherOpen}
            <form class="hc-row" onsubmit={(e) => { e.preventDefault(); if (otherText.trim()) submit(otherText.trim()); }}>
              <input class="hc-input" placeholder="Describe it yourself…" bind:value={otherText} />
              <button type="submit" class="hc-btn primary sm" disabled={!otherText.trim()}>Send</button>
            </form>
          {/if}
        {/if}
      {/if}

      {#if msg.status === "waiting_for_approval"}
        <div class="hc-plan">
          <div class="hc-eyebrow">Plan needs your approval</div>
          {#if msg.plan}
            <ol>{#each msg.plan.split("\n").filter(Boolean) as step}<li>{step.replace(/^\s*\d+[.)]\s*/, "")}</li>{/each}</ol>
          {/if}
          {#if !msg.submitted}
            <div class="hc-actions">
              <button type="button" class="hc-btn primary sm" onclick={() => { msg.selectedValue = "APPROVED"; actions.sendAiMessage("APPROVE"); }}>Approve and write code</button>
              <button type="button" class="hc-btn sm" onclick={() => onDraft("Reject: I would like you to change...")}>Revise <ChevronRight size={13} /></button>
            </div>
          {:else}
            <div class="hc-submitted"><b class="hc-ok">Approved</b></div>
          {/if}
        </div>
      {/if}
    </div>
  </div>
{/if}
