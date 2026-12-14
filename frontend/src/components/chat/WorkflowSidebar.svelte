<script lang="ts">
  // Contextual right column for the chat workspace. Shows only the gate the
  // project is currently in, computed from real state by the parent.
  import { Check, CircleAlert, Circle, LoaderCircle, Upload, Plus, Trash2 } from "lucide-svelte";
  import type { DocKind } from "../../lib/workflow";
  import type { GateStep, WorkflowPhase, ComponentRow, GeneratedFile } from "../../lib/workflow";
  import { parseBuildMetrics } from "../../lib/workflow";
  import type { BuildOutcome, FlashOutcome } from "../../store";

  export let phase: WorkflowPhase = "inputs";
  export let inputSteps: GateStep[] = [];
  export let inputProgress = 0;
  export let rows: ComponentRow[] = [];
  export let pinAssignments = 0;
  export let missingDatasheets = 0;
  export let researchStageLabel = "";
  export let todos: any[] = [];
  export let files: GeneratedFile[] = [];
  export let streaming = false;
  export let currentActivity = "";
  export let compiling = false;
  export let flashing = false;
  export let lastBuild: BuildOutcome | null = null;
  export let lastFlash: FlashOutcome | null = null;
  export let device: { connected: boolean; probe: string | null; target: string | null; detail: string };
  export let boardLabel: string | null = null;
  export let busy = false;
  export let onUpload: (kind: DocKind) => void = () => {};
  export let missingParts: string[] = [];
  export let researching = false;
  export let onOpenDocuments: () => void = () => {};
  /** True while anything is actually running — spinners only turn then. */
  export let working = false;
  export let researchTodos: any[] = [];
  export let threads: any[] = [];
  export let activeThreadId = "";
  export let promptEfficiency: { used_prompts: number; allowance: number; percent: number } | null = null;
  export let onNewThread: () => void = () => {};
  export let onSwitchThread: (id: string) => void = () => {};
  export let onDeleteThread: (id: string) => void = () => {};

  function confirmDeleteThread(t: any) {
    if (window.confirm(`Delete the research thread “${t.title || "Idea"}” and its messages?`)) onDeleteThread(t.id);
  }
  const todoIcon = (st: string, i: number) => (st === "completed" ? "✓" : st === "in_progress" ? "●" : st === "warning" ? "!" : String(i + 1));
  export let onBuild: () => void;
  export let onBuildCheck: () => void;
  export let onFlash: () => void;
  export let onMonitor: () => void;

  $: verified = rows.filter((r) => r.verified).length;
  $: warnings = rows.filter((r) => r.warnings.length || r.needsUpload).length;
  $: pins = pinAssignments || rows.reduce((n, r) => n + r.pinCount, 0);
  $: metrics = lastBuild ? parseBuildMetrics(lastBuild.log) : null;

  type S = { label: string; detail: string; state: "done" | "active" | "warn" | "todo"; upload?: DocKind };
  $: genSteps = ((): S[] => {
    const out: S[] = [];
    for (const t of todos.slice(0, 8)) {
      out.push({
        label: t.label,
        detail: t.detail || "",
        state: t.status === "completed" ? "done" : t.status === "in_progress" ? "active" : t.status === "warning" ? "warn" : "todo",
      });
    }
    if (files.length || streaming) {
      const applied = files.filter((f) => f.state === "applied" || f.state === "written").length;
      const pendingCount = files.filter((f) => f.state === "pending").length;
      out.push({
        label: streaming ? currentActivity || "Writing firmware" : "Files generated",
        detail: `${applied} of ${files.length} written${pendingCount ? ` · ${pendingCount} ${pendingCount === 1 ? "change awaits" : "changes await"} your approval` : ""}`,
        state: streaming ? "active" : files.length ? "done" : "todo",
      });
    }
    out.push({
      label: "Compile",
      detail: compiling ? "running PlatformIO" : lastBuild ? (lastBuild.success ? `0 errors${lastBuild.durationS != null ? ` · ${lastBuild.durationS}s` : ""}` : `failed${lastBuild.returncode != null ? ` · exit ${lastBuild.returncode}` : ""}`) : "PlatformIO build",
      state: compiling ? "active" : lastBuild ? (lastBuild.success ? "done" : "warn") : "todo",
    });
    out.push({ label: "Flash", detail: "waits for your confirmation", state: "todo" });
    return out;
  })();

  $: flashSteps = ((): S[] => [
    { label: "Firmware written", detail: files.length ? `${files.length} files` : "project sources", state: "done" },
    {
      label: "Compiled",
      detail: lastBuild ? `${metrics?.errors ?? 0} errors${lastBuild.durationS != null ? ` · ${lastBuild.durationS}s` : ""}` : "",
      state: lastBuild?.success ? "done" : "warn",
    },
    {
      label: flashing ? "Flashing" : lastFlash?.flashed ? "Flashed" : lastFlash ? "Flash did not complete" : "Waiting for you",
      detail: flashing ? "writing to target" : lastFlash?.flashed ? "upload tool reported success" : lastFlash ? lastFlash.reason || "see build output" : "nothing written to flash yet",
      state: flashing ? "active" : lastFlash?.flashed ? "done" : lastFlash ? "warn" : "active",
    },
    { label: "Serial monitor", detail: lastFlash?.flashed ? "ready" : "opens after flash", state: lastFlash?.flashed ? "done" : "todo" },
  ])();
</script>

{#snippet stepList(steps: S[], mono: boolean)}
  <div class="hc-steps">
    {#each steps as step, i}
      <div class="hc-step {step.state}" class:mono class:line={i < steps.length - 1}>
        <span class="ico">
          {#if step.state === "done"}<Check size={15} />{:else if step.state === "warn"}<CircleAlert size={15} />{:else if step.state === "active"}<LoaderCircle size={15} />{:else}<Circle size={14} />{/if}
        </span>
        <div>
          <b>{step.label}</b>{#if step.detail}<small>{step.detail}</small>{/if}
          {#if step.upload && step.state !== "done"}
            <button type="button" class="hc-btn {step.state === 'warn' ? 'amber' : ''} xs hc-step-upload" onclick={() => onUpload(step.upload!)}><Upload size={11} /> Upload {step.upload === "schematic" ? "schematic" : "datasheets"}</button>
          {:else if step.upload}
            <button type="button" class="hc-btn ghost xs hc-step-upload" onclick={() => onUpload(step.upload!)}><Upload size={11} /> Add more</button>
          {/if}
        </div>
      </div>
    {/each}
  </div>
{/snippet}

{#snippet researchExtras()}
  {#if researchTodos.length}
    <div class="hc-side-block">
      <div class="hc-eyebrow">Mandatory TODO</div>
      {#each researchTodos as t, i}
        <div class="hc-todo {t.status || 'pending'}" title={t.detail || t.label}><span>{todoIcon(t.status, i)}</span><p>{t.label}</p></div>
      {/each}
    </div>
  {/if}
  {#if threads.length}
    <div class="hc-side-block">
      <div class="hc-side-block-head">
        <div class="hc-eyebrow">Research threads</div>
        <button type="button" class="hc-btn ghost xs" disabled={researching} onclick={onNewThread}><Plus size={11} /> New</button>
      </div>
      {#each threads as t (t.id)}
        <div class="hc-thread-row" class:on={t.id === activeThreadId}>
          <button type="button" class="nm" disabled={researching} onclick={() => onSwitchThread(t.id)} title={t.title}>{t.title || "Idea"}<small>{(t.messages || []).length} {(t.messages || []).length === 1 ? "msg" : "msgs"}</small></button>
          {#if threads.length > 1}
            <button type="button" class="hc-icon-btn" style="width:22px;height:22px" title="Delete thread" disabled={researching} onclick={() => confirmDeleteThread(t)}><Trash2 size={11} /></button>
          {/if}
        </div>
      {/each}
    </div>
  {/if}
  {#if promptEfficiency}
    {@const usedUp = promptEfficiency.used_prompts >= promptEfficiency.allowance}
    <div class="hc-side-block">
      <div class="hc-metric"><span>Free research prompts</span><b>{Math.min(promptEfficiency.used_prompts, promptEfficiency.allowance)} / {promptEfficiency.allowance}</b></div>
      <div class="hc-progress" style="margin:6px 0 0"><span style="width:{Math.min(100, promptEfficiency.percent)}%"></span></div>
      {#if usedUp}<div class="hc-muted" style="font-size:11.5px;margin-top:6px">All free research prompts are used.</div>{/if}
    </div>
  {/if}
{/snippet}

<aside class="hc-side" class:working aria-label="Workflow status">
  {#if phase === "inputs"}
    <div class="hc-eyebrow">Gate 1 of 3</div>
    <h2>Inputs</h2>
    <div class="hc-progress" class:done={inputProgress >= 1} class:live={researching}><span style="width:{Math.max(4, Math.round(inputProgress * 100))}%"></span></div>
    {@render stepList(inputSteps, false)}
    <p class="hc-hint" style="margin:4px 0 0">PDF or TXT. Or paste part numbers in the chat. <button type="button" class="hc-btn ghost xs" onclick={onOpenDocuments}>Document library</button></p>
    {@render researchExtras()}
    <div class="hc-side-spacer"></div>
    <div class="hc-side-note">
      <h4>Nothing runs yet</h4>
      <p>Documents only go into this project's library. No board is touched until you confirm a flash.</p>
    </div>
  {:else if phase === "retrieval"}
    <div class="hc-eyebrow">Gate 2 of 3</div>
    <h2>Retrieval</h2>
    <div class="hc-metrics">
      <div class="hc-metric"><span>Parts selected</span><b>{rows.length}</b></div>
      <div class="hc-metric"><span>Verified against a source</span><b>{verified} / {rows.length}</b></div>
      <div class="hc-metric"><span>Pins mapped</span><b>{pins}</b></div>
      <div class="hc-metric"><span>Datasheets missing</span><b class:warn={missingDatasheets > 0}>{missingDatasheets}</b></div>
      <div class="hc-metric"><span>Warnings</span><b class:warn={warnings > 0}>{warnings}</b></div>
    </div>
    {#if missingParts.length}
      <div class="hc-side-missing">
        <h4 class="hc-warn">Datasheets needed</h4>
        <p>{missingParts.join(", ")}</p>
        <button type="button" class="hc-btn amber xs" onclick={() => onUpload("datasheet")}><Upload size={11} /> Upload datasheets</button>
      </div>
    {/if}
    <div class="hc-side-note-inline">
      <h4>Every claim is cited</h4>
      <p>Each part links to the datasheet or source it was verified against. {researchStageLabel ? `Research stage: ${researchStageLabel}.` : ""}</p>
    </div>
    {@render researchExtras()}
    <div class="hc-side-spacer"></div>
    <div class="hc-side-note">
      <h4>Why you confirm this</h4>
      <p>A wrong part here propagates into every driver. Thirty seconds now saves a day of debugging a fault that was never in your code.</p>
    </div>
  {:else if phase === "generation"}
    <div class="hc-side-board">
      <div class="hc-eyebrow">On the board</div>
      <div class="name"><span class="hc-dot" class:on={device.connected}></span>{device.connected ? device.probe || "Debugger" : "No debugger detected"}{device.connected && device.target ? ` · ${device.target}` : ""}</div>
      <small>{boardLabel || "no board selected"}{device.detail ? ` · ${device.detail}` : ""}</small>
    </div>
    {@render stepList(genSteps, true)}
    <div class="hc-side-spacer"></div>
  {:else}
    <div class="hc-eyebrow">Gate 3 of 3</div>
    <h2>Flash</h2>
    {@render stepList(flashSteps, true)}
    <div class="hc-side-spacer"></div>
    <div class="hc-side-note">
      <h4>The only irreversible step</h4>
      <p>Everything before this was text on your disk. This writes to silicon, so it asks.</p>
    </div>
  {/if}

  <div class="hc-side-actions">
    <button type="button" class="hc-btn sm" disabled={busy} onclick={onBuild}>Build</button>
    <button type="button" class="hc-btn sm" disabled={busy} onclick={onBuildCheck} title="Build, then let HardcoreAI review the output">Build &amp; Check</button>
    <button type="button" class="hc-btn sm" disabled={busy} onclick={onFlash}>Flash…</button>
    <button type="button" class="hc-btn sm" onclick={onMonitor}>Monitor</button>
  </div>
</aside>
