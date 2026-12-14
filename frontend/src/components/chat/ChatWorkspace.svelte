<script lang="ts">
  import BrandLogo from "../shell/BrandLogo.svelte";
  import AttachmentTile from "./AttachmentTile.svelte";
  import { withAttachments, splitAttachments, type Attachment } from "../../lib/attachments";
  // The primary, chat-first workspace — one conversation per project:
  //  • Research (idea → parts → datasheet verification → final review) runs
  //    through the Research endpoints until the plan is approved;
  //  • then the same thread continues with the firmware agent (agent stream),
  //    builds and the flash gate.
  // Workflow cards and the right column are derived from real state only.
  import { tick } from "svelte";
  import { workspaceStore, actions, ragDocPending } from "../../store";
  import { ArrowUp, ArrowDown, Plus, FileText, X } from "lucide-svelte";
  import MessageView from "./MessageView.svelte";
  import ComponentsCard from "./ComponentsCard.svelte";
  import FilesCard from "./FilesCard.svelte";
  import BuildCard from "./BuildCard.svelte";
  import FlashCard from "./FlashCard.svelte";
  import ResearchStageCard from "./ResearchStageCard.svelte";
  import WorkflowSidebar from "./WorkflowSidebar.svelte";
  import DocPanel from "./DocPanel.svelte";
  import { docPanel, openDoc, closeDoc, setDocWidth, DOC_MIN_WIDTH } from "../../lib/docPanel";
  import { renderMarkdown } from "../../lib/markdown";
  import {
    research,
    sendResearch,
    advanceResearch,
    loadResearch,
    researchMessages,
    dismissNotice,
    cancelResearch,
    clearQueuedResearch,
    newResearchThread,
    switchResearchThread,
    deleteResearchThread,
  } from "../../lib/research";
  import {
    classifyDocuments,
    componentRows,
    latestGeneratedFiles,
    inputsGate,
    currentPhase,
    parseBuildMetrics,
    formatBytes,
    RESEARCH_STAGE_LABEL,
    type DocKind,
    type GeneratedFile,
    type WorkflowPhase,
  } from "../../lib/workflow";

  export let projectName = "";
  export let boardLabel: string | null = null;
  export let boardMcu: string | null = null;
  export let workingPhrase = "Working";
  /** Creates a project for a first message sent with no project open. */
  export let ensureProject: (firstMessage: string) => Promise<boolean>;
  export let onOpenEditor: () => void;
  export let onOpenKnowledge: () => void;
  export let onOpenMonitor: () => void;
  export let onGenerate: () => void;

  let input = "";
  let textarea: HTMLTextAreaElement;
  let scroller: HTMLDivElement;
  let fileInput: HTMLInputElement;
  let pendingKind: DocKind = "datasheet";
  let showJump = false;
  let flashRequested = false;
  let sending = false;
  let skipFlashConfirm =
    typeof sessionStorage !== "undefined" && sessionStorage.getItem("hardcoreai_flash_confirmed") === "1";

  // @file tagging
  let tagOpen = false;
  let tagFilter = "";
  let tagIndex = 0;
  let tagAt = -1;

  $: s = $workspaceStore;
  $: r = $research;
  $: projectId = s.activeProjectId;
  $: rstate = r.projectId === projectId ? r.state : null;
  $: stage = rstate?.stage || "ideation";
  $: rMsgs = researchMessages(rstate);
  $: agentMsgs = s.aiMessages.filter((m) => m.id !== "default-greeting");
  $: agentHasUser = agentMsgs.some((m) => m.sender === "user");
  // Projects that predate the unified chat (agent history, no research) keep
  // talking to the agent; everything else researches until Act mode.
  $: researchMode = !!projectId && stage !== "act" && !(agentHasUser && rMsgs.length === 0);
  // Any research thread with messages keeps the workspace (and the thread
  // switcher in the right column) visible, even when the active thread is new.
  $: anyResearch = (rstate?.contexts || []).some((c: any) => c.messages?.length);
  $: hasConversation = rMsgs.length > 0 || agentHasUser || !!r.pendingUser || anyResearch;
  $: streaming = s.aiMessages.some((m) => m.sender === "ai" && m.streaming);
  $: busy = researchMode ? r.loading : streaming;
  $: docs = classifyDocuments(s.ragDocuments);
  $: uploading = s.ragDocuments.some(ragDocPending);
  $: rows = componentRows(rstate);
  $: missing = rows.filter((x) => x.needsUpload).map((x) => x.name);
  $: gen = latestGeneratedFiles(s.aiMessages);
  $: gate1 = inputsGate({ docs, missingDatasheets: missing, boardLabel, uploading });
  $: understanding = Number(rstate?.idea_understanding?.understanding || 0);
  $: inputSteps = researchMode
    ? [
        {
          label: "Requirements",
          detail: stage === "idea_confirmation" ? `${understanding}% understood — confirm to continue` : `${understanding}% understood`,
          state: (stage === "idea_confirmation" ? "warn" : understanding >= 100 ? "done" : rMsgs.length ? "active" : "todo") as any,
        },
        ...gate1.steps,
      ]
    : gate1.steps;
  $: inputProgress = inputSteps.filter((x) => x.state === "done").length / inputSteps.length;
  $: phase = (
    researchMode
      ? ["component_selection", "verification", "final_review"].includes(stage)
        ? "retrieval"
        : "inputs"
      : currentPhase({
          inputsComplete: gate1.complete,
          researchStage: stage,
          hasComponents: rows.length > 0 && stage !== "act",
          generating: streaming && gen.files.length > 0,
          generatedCount: gen.files.length,
          lastBuild: s.lastBuild,
          lastFlash: s.lastFlash,
          compiling: s.isCompiling,
        })
  ) as WorkflowPhase;
  $: projectFiles = Object.keys(s.fileContents);
  $: projectLines = Object.values(s.fileContents).reduce((n, c) => n + (c ? c.split("\n").length : 0), 0);
  $: flashMetric = s.lastBuild ? parseBuildMetrics(s.lastBuild.log).flash : null;
  $: lastCall = (() => {
    for (let i = s.aiMessages.length - 1; i >= 0; i--) {
      const m = s.aiMessages[i];
      if (m.sender === "ai" && m.streaming) {
        const call = [...(m.steps || [])].reverse().find((st) => st.kind === "call");
        if (call) return `${call.name}${call.args?.path ? ` ${call.args.path}` : ""}`;
      }
    }
    return "";
  })();
  $: showFlash = !!projectId && (flashRequested || !!s.lastBuild?.success || !!s.lastFlash || s.isFlashing);
  $: composerStatus = !projectId
    ? boardLabel || "no board"
    : researchMode
      ? r.loading
        ? "researching…"
        : `research · ${(RESEARCH_STAGE_LABEL[stage] || stage).toLowerCase()}`
      : streaming
        ? "agent running"
        : missing.length
          ? `blocked · ${missing.length} missing`
          : boardLabel || "no board";
  $: placeholder = busy
    ? researchMode
      ? "HardcoreAI is researching — you can type your next message"
      : "Ask something, or wait — HardcoreAI is working"
    : !hasConversation
      ? "Describe the board and what it should do…"
      : researchMode
        ? stage === "final_review"
          ? "Ask about the plan, or describe a change…"
          : stage === "component_selection"
            ? "Ask for alternatives, or confirm the selected parts…"
            : "Reply, or drop the remaining datasheets here"
        : "Reply, ask about a register, or request a change…";
  $: tagMatches = projectFiles.map((p) => p.replace(/^\//, "")).filter((f) => f.toLowerCase().includes(tagFilter)).slice(0, 12);

  // Keep the thread pinned to the bottom while the user is near it.
  $: if ((s.aiMessages || r.state || r.streamingText || r.activity) && scroller) {
    tick().then(() => {
      const el = scroller;
      if (!el) return;
      const gap = el.scrollHeight - el.scrollTop - el.clientHeight;
      if (gap < 320) el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
    });
  }
  function onScroll() {
    const el = scroller;
    if (!el) return;
    showJump = el.scrollHeight - el.scrollTop - el.clientHeight > 200;
  }

  function autosize() {
    // Mutate through a local so Svelte doesn't treat it as a change to `textarea`.
    const el = textarea;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = Math.min(180, el.scrollHeight) + "px";
  }

  // Files added in the message box, shown as tiles until the message is sent.
  let attachments: Attachment[] = [];

  $: docsByName = new Map(s.ragDocuments.map((d) => [d.name, d]));
  const docFor = (name: string) => docsByName.get(name);

  function removeAttachment(file: Attachment) {
    attachments = attachments.filter((a) => a.name !== file.name);
    // Taking a file off the message also takes it out of the project's documents.
    const doc = docFor(file.name);
    if (doc) void actions.deleteRagDocument(doc.name);
  }

  async function send() {
    const typed = input.trim();
    const files = attachments;
    if ((!typed && !files.length) || sending) return;
    const text = withAttachments(typed || "I've attached these documents.", files);
    sending = true;
    try {
      let routeToResearch = researchMode;
      if (!projectId) {
        const ok = await ensureProject(text);
        if (!ok) return;
        await loadResearch($workspaceStore.activeProjectId);
        routeToResearch = true;
      }
      input = "";
      attachments = [];
      tagOpen = false;
      await tick();
      autosize();
      // Fire and forget: the reply streams into the store. Awaiting it here
      // would hold the send lock for the whole reply and block queuing.
      if (routeToResearch) void sendResearch(text);
      else actions.sendAiMessage(text);
    } finally {
      sending = false;
    }
  }

  function onKey(e: KeyboardEvent) {
    if (tagOpen && tagMatches.length) {
      if (e.key === "ArrowDown") { e.preventDefault(); tagIndex = (tagIndex + 1) % tagMatches.length; return; }
      if (e.key === "ArrowUp") { e.preventDefault(); tagIndex = (tagIndex - 1 + tagMatches.length) % tagMatches.length; return; }
      if (e.key === "Enter" || e.key === "Tab") { e.preventDefault(); insertTag(tagMatches[tagIndex]); return; }
      if (e.key === "Escape") { tagOpen = false; return; }
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      void send();
    }
  }

  function onInput() {
    autosize();
    const cursor = textarea.selectionStart || 0;
    const at = input.lastIndexOf("@", cursor - 1);
    if (at !== -1 && projectId && !researchMode) {
      const frag = input.substring(at + 1, cursor);
      if (!/\s/.test(frag)) {
        tagOpen = true;
        tagFilter = frag.toLowerCase();
        tagAt = at;
        tagIndex = 0;
        return;
      }
    }
    tagOpen = false;
  }

  function insertTag(path: string) {
    if (tagAt < 0) return;
    const cursor = textarea.selectionStart || 0;
    input = input.substring(0, tagAt) + "@" + path + " " + input.substring(cursor);
    tagOpen = false;
    tick().then(() => textarea?.focus());
  }

  function pickFiles(kind: DocKind) {
    pendingKind = kind;
    fileInput?.click();
  }

  async function onFiles(e: Event) {
    const el = e.currentTarget as HTMLInputElement;
    const files = Array.from(el.files ?? []);
    el.value = "";
    if (!files.length) return;
    if (!projectId) {
      const ok = await ensureProject(files.map((f) => f.name.replace(/\.[^.]+$/, "")).join(", "));
      if (!ok) return;
      await loadResearch($workspaceStore.activeProjectId);
    }
    const kind: Attachment["kind"] = pendingKind === "schematic" ? "schematic" : "datasheet";
    attachments = [...attachments.filter((a) => !files.some((f) => f.name === a.name)), ...files.map((f) => ({ name: f.name, kind }))];
    for (const f of files) void actions.uploadDocument(f);
    tick().then(() => textarea?.focus());
  }

  // Files open beside the chat (the Editor stays one click away in the panel).
  function openFile(file: GeneratedFile) {
    if (file.state === "pending") openDoc({ kind: "proposal", msgId: file.msgId, path: file.path });
    else openDoc({ kind: "file", path: file.path, msgId: file.state === "writing" ? file.msgId : undefined });
  }

  // A different project closes whatever document was open.
  let docProject: string | null = null;
  $: if (projectId !== docProject) { docProject = projectId; closeDoc(); }

  let chatEl: HTMLDivElement;
  let dragging = false;
  function startResize(e: PointerEvent) {
    e.preventDefault();
    dragging = true;
    const target = e.currentTarget as HTMLElement;
    target.setPointerCapture(e.pointerId);
    const move = (ev: PointerEvent) => {
      const rect = chatEl.getBoundingClientRect();
      // Keep at least 360px of chat on the left.
      setDocWidth(Math.min(rect.right - ev.clientX, rect.width - 360));
    };
    const up = () => {
      dragging = false;
      target.removeEventListener("pointermove", move);
      target.removeEventListener("pointerup", up);
      target.removeEventListener("pointercancel", up);
    };
    target.addEventListener("pointermove", move);
    target.addEventListener("pointerup", up);
    target.addEventListener("pointercancel", up);
  }
  function resizeByKey(e: KeyboardEvent) {
    if (e.key === "ArrowLeft") setDocWidth($docPanel.width + 40);
    else if (e.key === "ArrowRight") setDocWidth(Math.max(DOC_MIN_WIDTH, $docPanel.width - 40));
  }

  function applyAllGenerated() {
    const ids = new Set(gen.files.filter((f) => f.state === "pending").map((f) => f.msgId));
    ids.forEach((id) => actions.approveAllProposals(id));
  }

  function flash(remember: boolean) {
    if (remember && typeof sessionStorage !== "undefined") {
      sessionStorage.setItem("hardcoreai_flash_confirmed", "1");
      skipFlashConfirm = true;
    }
    void actions.runFlash();
  }

  // The description typed when the project was created starts the chat.
  $: if (s.pendingChatDraft) {
    const text = s.pendingChatDraft;
    workspaceStore.update((st) => ({ ...st, pendingChatDraft: null }));
    if (!input.trim()) draft(text);
  }

  function draft(text: string) {
    input = text;
    tick().then(() => {
      textarea?.focus();
      autosize();
    });
  }

  function sidebarFlash() {
    if (skipFlashConfirm) {
      void actions.runFlash();
      return;
    }
    flashRequested = true;
    tick().then(() => scroller?.scrollTo({ top: scroller.scrollHeight, behavior: "smooth" }));
  }
</script>

{#snippet researchBubble(m: { role: string; content: string })}
  {#if m.role === "user"}
    {@const parts = splitAttachments(m.content)}
    <div class="hc-msg-user">
      {#if parts.files.length}
        <div class="hc-tiles">
          {#each parts.files as file (file.name)}
            <AttachmentTile name={file.name} kind={file.kind} status={docsByName.get(file.name)?.status} error={docsByName.get(file.name)?.error || ""} />
          {/each}
        </div>
      {/if}
      {#if parts.text}<div class="hc-bubble">{parts.text}</div>{/if}
    </div>
  {:else}
    <div class="hc-msg-ai"><div class="hc-ai-mark" aria-hidden="true"><BrandLogo size={14} label="" /></div><div class="hc-ai-body"><div class="chat-markdown">{@html renderMarkdown(m.content)}</div></div></div>
  {/if}
{/snippet}

<div class="hc-chat" class:with-doc={!!$docPanel.doc} class:resizing={dragging} bind:this={chatEl} style="--hc-doc-w:{$docPanel.width}px">
  <section class="hc-convo">
    <div class="hc-scroll" bind:this={scroller} onscroll={onScroll}>
      {#if !projectId || !hasConversation}
        <div class="hc-landing">
          <div>
            <div class="hc-landing-mark" aria-hidden="true"><BrandLogo size={44} label="" /></div>
            <h1>What are we bringing up today?</h1>
            <p>Describe the board. HardcoreAI reads your datasheets and schematic, writes the firmware, and proves it on the hardware in front of you.</p>
          </div>
        </div>
      {:else}
        <div class="hc-thread">
          {#if s.agentContextStatus?.low && !researchMode}
            <div class="hc-banner"><span class="hc-warn">!</span><span>{Math.round(s.agentContextStatus.context_remaining_percent)}% of the model context is left. Start a new project conversation soon.</span></div>
          {/if}

          <!-- One conversation: research first, then the firmware agent -->
          {#each rMsgs as m, i (i)}
            {@render researchBubble(m)}
          {/each}
          {#if researchMode && !rMsgs.length && !r.pendingUser}
            <div class="hc-msg-ai"><div class="hc-ai-mark" aria-hidden="true"><BrandLogo size={14} label="" /></div><div class="hc-ai-body hc-muted">New research thread. Describe the next idea or variant — your other threads stay in the panel on the right.</div></div>
          {/if}
          {#if researchMode && r.pendingUser}
            {@render researchBubble({ role: "user", content: r.pendingUser })}
            <div class="hc-msg-ai">
              <div class="hc-ai-mark" aria-hidden="true"><BrandLogo size={14} label="" /></div>
              <div class="hc-ai-body">
                {#if r.streamingText}
                  <div class="chat-markdown">{@html renderMarkdown(r.streamingText)}</div>
                {:else}
                  <div class="hc-working"><i></i>{r.thinkingLabel || "Thinking"}…</div>
                {/if}
              </div>
            </div>
          {/if}

          {#if researchMode}
            <ResearchStageCard onEdit={draft} />
          {/if}

          {#if rows.length && (stage === "final_review" || (phase === "retrieval" && !researchMode))}
            <ComponentsCard
              {rows}
              {stage}
              busy={r.loading || streaming}
              onConfirm={() => advanceResearch()}
              {onGenerate}
              onEdit={() => draft("Change ")}
              onAsk={(t) => (researchMode ? sendResearch(t, { question: true }) : actions.sendAiMessage(t))}
            />
          {/if}

          {#if researchMode && r.warning}
            <div class="hc-banner" role="alert">
              <span class="hc-warn">!</span>
              <span style="flex:1">{r.warning}</span>
              <button type="button" class="hc-icon-btn" title="Dismiss" onclick={dismissNotice}><X size={12} /></button>
            </div>
          {/if}
          {#if researchMode && r.notice && !r.loading}
            <div class="hc-banner" style="border-color:var(--hc-border-strong);background:var(--hc-surface)">
              <span style="flex:1">{r.notice}</span>
              <button type="button" class="hc-icon-btn" title="Dismiss" onclick={dismissNotice}><X size={12} /></button>
            </div>
          {/if}

          <!-- Firmware agent part of the conversation (also shown during
               Research when e.g. Build & Check asked the agent to review) -->
          {#if !researchMode || agentHasUser}
            {#if rMsgs.length && stage === "act"}
              <div class="hc-thread-divider"><span>Plan approved · firmware agent</span></div>
            {/if}
            {#each s.aiMessages as msg (msg.id)}
              {#if msg.id !== "default-greeting"}
                <MessageView {msg} variant="chat" {workingPhrase} onDraft={draft} {onOpenEditor} />
              {/if}
            {/each}
            {#if s.aiWaiting && !streaming}
              <div class="hc-msg-ai"><div class="hc-ai-mark" aria-hidden="true"><BrandLogo size={14} label="" /></div><div class="hc-ai-body"><div class="hc-working"><i></i>Thinking…</div></div></div>
            {/if}
            {#if stage === "act" && !agentHasUser && !streaming}
              <div class="hc-actions">
                <button type="button" class="hc-btn primary" onclick={onGenerate}>Generate the firmware</button>
                <span class="hc-dim" style="font-size:12px">The approved plan, parts and pin map are handed to the firmware agent.</span>
              </div>
            {/if}
          {/if}

          {#if gen.files.length}
            <FilesCard
              projectName={projectName || "project"}
              files={gen.files}
              streaming={gen.streaming}
              onOpen={openFile}
              onApplyAll={gen.files.some((f) => f.state === "pending") ? applyAllGenerated : null}
            />
          {/if}

          {#if s.isCompiling || s.lastBuild}
            <BuildCard
              outcome={s.isCompiling ? null : s.lastBuild}
              compiling={s.isCompiling}
              liveLog={s.buildLogs}
              fileCount={projectFiles.length}
              lineCount={projectLines}
              onOpenLog={() => { actions.setBottomTab("memory"); actions.setTerminalOpen(true); onOpenEditor(); }}
              onFix={() => actions.sendAiMessage("The firmware build just failed. Diagnose the error from the build output and propose a fix.")}
            />
          {/if}

          {#if showFlash && !s.isCompiling}
            <FlashCard
              {boardLabel}
              mcu={boardMcu}
              probe={s.deviceStatus.probe}
              deviceConnected={s.deviceStatus.connected}
              deviceDetail={s.deviceStatus.target || ""}
              build={s.lastBuild}
              flashSize={flashMetric ? formatBytes(flashMetric.used) : null}
              flashing={s.isFlashing}
              result={s.lastFlash}
              skipConfirm={skipFlashConfirm}
              onFlash={flash}
              onReview={onOpenEditor}
              onMonitor={onOpenMonitor}
            />
          {/if}
        </div>
      {/if}
    </div>

    <div class="hc-composer-wrap" class:center={!projectId || !hasConversation}>
      {#if showJump}
        <button type="button" class="hc-btn sm" style="position:absolute;right:48px;bottom:118px;z-index:5" onclick={() => scroller.scrollTo({ top: scroller.scrollHeight, behavior: "smooth" })}><ArrowDown size={13} /> Latest</button>
      {/if}
      {#if researchMode && r.queued}
        <div class="hc-queued">
          <span class="hc-dot warn"></span><span>Sends next:</span><span class="t">{r.queued}</span>
          <button type="button" class="hc-icon-btn" title="Clear queued message" onclick={clearQueuedResearch}><X size={12} /></button>
        </div>
      {/if}
      {#if s.queuedAiFollowup && !researchMode}
        <div class="hc-queued">
          <span class="hc-dot warn"></span><span>Queued:</span><span class="t">{s.queuedAiFollowup}</span>
          <button type="button" class="hc-icon-btn" title="Clear queued follow-up" onclick={() => actions.clearQueuedAiFollowup()}><X size={12} /></button>
        </div>
      {/if}
      <form class="hc-composer" class:center={!projectId || !hasConversation} onsubmit={(e) => { e.preventDefault(); void send(); }}>
        {#if tagOpen && tagMatches.length}
          <div class="hc-tagbox">
            {#each tagMatches as f, i}
              <button type="button" class:sel={i === tagIndex} onclick={() => insertTag(f)}>{f}</button>
            {/each}
          </div>
        {/if}
        {#if attachments.length}
          <div class="hc-tiles">
            {#each attachments as file (file.name)}
              <AttachmentTile name={file.name} kind={file.kind} status={docsByName.get(file.name)?.status ?? "Uploading..."} error={docsByName.get(file.name)?.error || ""} onRemove={() => removeAttachment(file)} />
            {/each}
          </div>
        {/if}
        <textarea bind:this={textarea} bind:value={input} rows="1" {placeholder} oninput={onInput} onkeydown={onKey}></textarea>
        <div class="hc-composer-row">
          <button type="button" class="hc-attach" onclick={() => pickFiles("datasheet")} title="Add datasheets or reference manuals (PDF/TXT)"><Plus size={13} /> Datasheets</button>
          <button type="button" class="hc-attach" onclick={() => pickFiles("schematic")} title="Add a schematic (PDF/TXT)"><FileText size={13} /> Schematic</button>
          {#if projectId && !researchMode}
            <button
              type="button"
              class="hc-attach"
              class:on={s.autoApproveAgent}
              onclick={() => actions.toggleAutoApproveAgent()}
              title="When on, the agent applies its own plans and file changes and may build. Flashing hardware always asks."
            >Auto-apply {s.autoApproveAgent ? "on" : "off"}</button>
          {/if}
          <span class="hc-composer-status">{composerStatus}</span>
          {#if streaming && !researchMode}
            <button type="button" class="hc-btn sm" onclick={() => actions.cancelAiMessage()}>Stop</button>
          {:else if researchMode && r.loading}
            <button type="button" class="hc-btn sm" onclick={cancelResearch}>Stop</button>
          {/if}
          <button type="submit" class="hc-send" disabled={(!input.trim() && !attachments.length) || sending} title={busy ? "Send when the current reply finishes" : "Send"}><ArrowUp size={15} /></button>
        </div>
      </form>
      <input bind:this={fileInput} class="hc-hidden-input" type="file" multiple accept=".pdf,.txt" onchange={onFiles} aria-label="Upload {pendingKind} documents" />
    </div>
  </section>

  {#if $docPanel.doc}
    <!-- A focusable separator is the ARIA pattern for a resizable splitter. -->
    <!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions -->
    <div
      class="hc-docpanel-divider"
      role="separator"
      aria-orientation="vertical"
      aria-valuenow={$docPanel.width}
      aria-valuemin={DOC_MIN_WIDTH}
      aria-label="Resize document panel (arrow keys)"
      tabindex="0"
      onpointerdown={startResize}
      onkeydown={resizeByKey}
    ></div>
    <DocPanel doc={$docPanel.doc} {onOpenEditor} />
  {:else if projectId && hasConversation}
    <WorkflowSidebar
      {phase}
      {inputSteps}
      {inputProgress}
      {rows}
      pinAssignments={Array.isArray(rstate?.pin_assignments) ? rstate.pin_assignments.length : 0}
      missingDatasheets={missing.length}
      researchStageLabel={RESEARCH_STAGE_LABEL[stage] || ""}
      todos={stage === "act" ? rstate?.todos || [] : []}
      researchTodos={researchMode ? rstate?.todos || [] : []}
      threads={researchMode
        ? (rstate?.contexts || []).map((t: any) => t.id === (rstate?.active_context_id || rstate?.contexts?.[0]?.id)
            ? { ...t, messages: [...(t.messages || []), ...(r.pendingUser ? [{ role: "user", content: r.pendingUser }] : [])] }
            : t)
        : []}
      activeThreadId={rstate?.active_context_id || ""}
      promptEfficiency={researchMode && !s.isPremium && !rstate?.free_research_checkpoint_completed ? rstate?.prompt_efficiency || null : null}
      onNewThread={newResearchThread}
      onSwitchThread={switchResearchThread}
      onDeleteThread={deleteResearchThread}
      files={gen.files}
      streaming={gen.streaming}
      currentActivity={lastCall}
      compiling={s.isCompiling}
      flashing={s.isFlashing}
      lastBuild={s.lastBuild}
      lastFlash={s.lastFlash}
      device={s.deviceStatus}
      {boardLabel}
      busy={s.isCompiling || s.isFlashing}
      working={(researchMode && r.loading) || streaming || s.isCompiling || s.isFlashing}
      onUpload={pickFiles}
      missingParts={missing}
      researching={researchMode && r.loading}
      onOpenDocuments={onOpenKnowledge}
      onBuild={() => actions.runBuild(false)}
      onBuildCheck={() => actions.runBuild(true)}
      onFlash={sidebarFlash}
      onMonitor={onOpenMonitor}
    />
  {/if}
</div>
