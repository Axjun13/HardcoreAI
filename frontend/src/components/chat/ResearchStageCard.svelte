<script lang="ts">
  // Stage-specific Research controls rendered inside the chat thread.
  // Everything calls the research controller (same endpoints as before).
  import { Check, ExternalLink, ChevronRight, FileText, LoaderCircle } from "lucide-svelte";
  import { renderMarkdown } from "../../lib/markdown";
  import { openDoc, type ResearchDoc } from "../../lib/docPanel";
  import {
    research,
    advanceResearch,
    toggleComponent,
    setNotes,
    answerWillingness,
    applySuggestedBoard,
    dismissBoardSuggestion,
    researchRecommendations,
  } from "../../lib/research";

  export let onEdit: (text: string) => void;

  let showArtifact = false;
  $: r = $research;
  $: state = r.state;
  $: stage = state?.stage || "ideation";
  $: understanding = state?.idea_understanding;
  $: recs = researchRecommendations(state);
  $: artifact = stage === "component_selection" ? state?.plan_markdown : stage === "verification" ? (r.loading ? "" : state?.verification_markdown) : stage === "final_review" ? state?.final_markdown : "";
  $: artifactName = stage === "component_selection" ? "plan.md" : stage === "verification" ? "verification.md" : "final-review.md";
  $: artifactDoc = (stage === "component_selection" ? "plan" : stage === "verification" ? "verification" : "final") as ResearchDoc;
  $: progress = Math.max(0, Math.min(100, Number(r.activity?.progress_percent || 0)));
  $: hasMessages = (state?.contexts || []).some((c: any) => c.messages?.length);
  $: boardCandidates = ((state?.board_selection?.candidates || []) as any[]).filter((c) => c?.board?.id);
  $: designIssues =(state?.design_issues || []) as { severity: string; code: string; message: string }[];
  $: designErrors = designIssues.filter((i) => i.severity === "error").length;
  $: designWarnings = designIssues.filter((i) => i.severity === "warning").length;
  const fmt = (s: number) => (Math.floor(s / 60) ? `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s` : `${s}s`);
</script>

{#if state?.free_research_checkpoint_pending}
  <div class="hc-card hc-card-pad" style="max-width:520px">
    <div class="hc-eyebrow">Free plan</div>
    <h3 class="hc-card-title" style="margin-top:6px">Would you pay for this software?</h3>
    <p class="hc-card-text">Research pauses until you answer once.</p>
    <div class="hc-actions" style="margin-top:12px">
      <button type="button" class="hc-btn primary sm" disabled={r.willingnessSaving} onclick={() => answerWillingness(true)}>Yes</button>
      <button type="button" class="hc-btn sm" disabled={r.willingnessSaving} onclick={() => answerWillingness(false)}>No</button>
    </div>
  </div>
{/if}

{#if (stage === "ideation" || stage === "idea_confirmation") && understanding && hasMessages}
  <div class="hc-card" style="max-width:620px">
    <div class="hc-card-head">
      <strong>{stage === "idea_confirmation" ? "Confirm what I understood" : "Understanding your board"}</strong>
      <span class="hc-mono">{understanding.understanding || 0}%{#if understanding.degraded}<span class="hc-estimate" title={understanding.error || "The model could not assess the idea"}>estimate</span>{/if}</span>
    </div>
    <div class="hc-card-pad" style="display:grid;gap:8px">
      <div class="hc-progress" class:done={(understanding.understanding || 0) >= 100} class:live={r.loading} style="margin:0"><span style="width:{understanding.understanding || 0}%"></span></div>
      {#if understanding.reason}<p class="hc-card-text">{understanding.reason}</p>{/if}
      {#if understanding.covered?.length}<small class="hc-muted">Covered: {understanding.covered.join(" · ")}</small>{/if}
      {#if understanding.missing?.length}<small class="hc-warn">Still needed: {understanding.missing.join(" · ")}</small>{/if}
    </div>
    <div class="hc-files-foot">
      {#if stage === "idea_confirmation"}
        <button type="button" class="hc-btn primary sm" disabled={r.loading} onclick={() => advanceResearch()}>Confirm and choose parts <ChevronRight size={13} /></button>
        <button type="button" class="hc-btn sm" disabled={r.loading} onclick={() => advanceResearch("edit")}>Edit</button>
      {:else}
        <button type="button" class="hc-btn primary sm" disabled={r.loading} onclick={() => advanceResearch()}>Confirm idea</button>
        <span class="hc-dim" style="font-size:12px;align-self:center">or keep describing the board below</span>
      {/if}
    </div>
  </div>
{/if}

{#if artifact}
  <div class="hc-card" style="max-width:760px">
    <div class="hc-card-head" style="border-bottom:{showArtifact ? '1px solid var(--hc-border)' : '0'}">
      <button type="button" style="flex:1;text-align:left;background:none;border:0;padding:0;cursor:pointer;color:inherit;font:inherit" onclick={() => (showArtifact = !showArtifact)}>
        <strong><FileText size={13} style="vertical-align:-2px;margin-right:6px" />{artifactName}</strong>
      </button>
      <button type="button" class="hc-btn ghost xs" onclick={() => (showArtifact = !showArtifact)}>{showArtifact ? "Hide" : "Show"}</button>
      <button type="button" class="hc-btn xs" title="Open beside the chat" onclick={() => openDoc({ kind: "research", which: artifactDoc })}>Open</button>
    </div>
    {#if showArtifact}
      <div class="hc-card-pad hc-ai-body" style="max-height:420px;overflow:auto"><div class="chat-markdown">{@html renderMarkdown(artifact)}</div></div>
    {/if}
  </div>
{/if}

{#if stage === "component_selection"}
  {#if recs.length}
    <div class="hc-card" style="max-width:940px">
      <div class="hc-card-head"><strong>Proposed parts</strong><span>{r.selected.length} of {recs.length} selected</span></div>
      <table class="hc-table">
        <thead><tr><th style="width:36px"></th><th style="width:46px"></th><th>Part</th><th>Why</th><th>Links</th></tr></thead>
        <tbody>
          {#each recs as c}
            {@const on = r.selected.includes(String(c.id))}
            <tr style="cursor:pointer" onclick={() => toggleComponent(String(c.id))}>
              <td><span class="hc-choice" class:on style="display:inline-grid;place-items:center;width:20px;height:20px;padding:0">{#if on}<Check size={12} />{/if}</span></td>
              <td>{#if typeof c.thumbnail === "string" && /^https?:\/\//i.test(c.thumbnail)}<img class="hc-part-thumb" src={`/api/components/${encodeURIComponent(c.id)}/image`} alt="" loading="lazy" referrerpolicy="no-referrer" onerror={(e) => ((e.currentTarget as HTMLImageElement).style.visibility = "hidden")} />{/if}</td>
              <td class="part">{c.name}<div class="hc-dim" style="font-family:var(--hc-font);font-weight:400;font-size:11.5px">{c.category}</div></td>
              <td style="color:var(--hc-text-2)">{c.difference || c.description}</td>
              <td class="src">
                <div class="hc-part-links">
                  {#if c.datasheet_url}<a href={c.datasheet_url} target="_blank" rel="noopener noreferrer" onclick={(e) => e.stopPropagation()}>datasheet <ExternalLink size={10} /></a>{/if}
                  {#if c.source_url || c.image_source_url}<a href={c.source_url || c.image_source_url} target="_blank" rel="noopener noreferrer" onclick={(e) => e.stopPropagation()}>source <ExternalLink size={10} /></a>{/if}
                  {#if c.buy_links?.[0]?.url}<a href={c.buy_links[0].url} target="_blank" rel="noopener noreferrer" onclick={(e) => e.stopPropagation()}>buy <ExternalLink size={10} /></a>{/if}
                  {#if !c.datasheet_url && !c.source_url && !c.image_source_url && !c.buy_links?.length}<span class="hc-dim">—</span>{/if}
                </div>
              </td>
            </tr>
          {/each}
        </tbody>
      </table>
      <div class="hc-card-pad" style="border-top:1px solid var(--hc-border)">
        <textarea class="hc-input" style="height:56px;padding:8px 10px;resize:vertical" placeholder="Selection notes, constraints, variants, budget…" value={r.notes} oninput={(e) => setNotes(e.currentTarget.value)}></textarea>
      </div>
    </div>
  {/if}
  <div class="hc-actions">
    <button type="button" class="hc-btn primary" disabled={r.loading || r.selected.length === 0} onclick={() => advanceResearch()}>Verify {r.selected.length || ""} parts against datasheets</button>
    <span class="hc-dim" style="font-size:12px">Ask in the chat for alternatives before confirming.</span>
  </div>
{/if}

{#if stage === "verification"}
  <div class="hc-card" style="max-width:760px">
    <div class="hc-card-head">
      <strong>{#if r.loading}<LoaderCircle size={13} style="vertical-align:-2px;margin-right:6px" />{/if}{r.activity?.title || "Part verification"}</strong>
      <span class="hc-mono">{Math.round(progress)}% · {fmt(r.elapsed)}</span>
    </div>
    <div class="hc-card-pad" style="display:grid;gap:8px">
      <div class="hc-progress" style="margin:0"><span style="width:{progress}%"></span></div>
      <small class="hc-muted">{r.activity?.component ? `Part ${r.activity.index || 1} of ${r.activity.total || r.selected.length}: ${r.activity.component}` : "Integration package"}</small>
      <p class="hc-card-text">{r.activity?.detail || "Waiting to continue the next verification step."}</p>
      {#if r.activityLog.length}
        <div class="hc-trace" style="margin-top:4px">
          {#each r.activityLog.slice(-5).reverse() as item}
            <div class="hc-trace-line"><span class="k">{item.at}</span><span class="v">{item.title}{item.component ? ` · ${item.component}` : ""}</span></div>
          {/each}
        </div>
      {/if}
    </div>
    {#if !r.loading}
      <div class="hc-files-foot"><button type="button" class="hc-btn primary sm" disabled={r.selected.length === 0} onclick={() => advanceResearch()}>Resume verification</button></div>
    {/if}
  </div>
{/if}

{#if r.boardSuggestionVisible && state?.target_board_id}
  <div class="hc-resolve" style="border-color:var(--hc-border-strong);background:var(--hc-surface)">
    <span class="txt">Suggested target board: <b>{state.target_board_label || state.target_board_id}</b>{#if boardCandidates[0]?.tradeoff}<span class="hc-dim"> · {boardCandidates[0].tradeoff}</span>{/if}</span>
    <button type="button" class="hc-btn primary xs" onclick={() => applySuggestedBoard()}>Use this board</button>
    <button type="button" class="hc-btn ghost xs" onclick={dismissBoardSuggestion}>Not now</button>
  </div>
  {#if boardCandidates.length > 1}
    <div class="hc-board-alts">
      <span class="hc-dim">Alternatives:</span>
      {#each boardCandidates.slice(1, 3) as alt}
        <button type="button" class="hc-btn ghost xs" title={alt.tradeoff || ""} onclick={() => applySuggestedBoard(alt.board.id, alt.board.label)}>{alt.board.label}{#if alt.tradeoff}<small>{alt.tradeoff}</small>{/if}</button>
      {/each}
    </div>
  {/if}
{/if}

{#if (stage === "final_review" || stage === "verification") && designIssues.length && !r.loading}
  <div class="hc-card" style="max-width:760px">
    <div class="hc-card-head">
      <strong>Design checks</strong>
      <span class="hc-mono">{designErrors} {designErrors === 1 ? "error" : "errors"} · {designWarnings} {designWarnings === 1 ? "warning" : "warnings"}</span>
    </div>
    <div class="hc-card-pad hc-design-checks">
      {#each designIssues as issue}
        <div class="hc-design-issue {issue.severity}">
          <span class="sev">{issue.severity === "error" ? "✗" : issue.severity === "warning" ? "!" : "i"}</span>
          <p>{issue.message}</p>
          {#if issue.severity !== "info"}
            <button type="button" class="hc-btn ghost xs" onclick={() => onEdit(`Fix this design problem: ${issue.message} `)}>Fix</button>
          {/if}
        </div>
      {/each}
    </div>
  </div>
{/if}

{#if stage === "final_review" && r.loading}
  <div class="hc-working"><i></i>{r.thinkingLabel || r.notice || "Working on the final plan…"}</div>
{/if}

{#if stage === "final_review" && !r.loading && !state?.component_verifications?.length}
  <div class="hc-actions">
    <button type="button" class="hc-btn primary" onclick={() => advanceResearch()}>Approve plan and write firmware</button>
    <button type="button" class="hc-btn" onclick={() => onEdit("Change ")}>Revise the plan</button>
  </div>
{/if}
