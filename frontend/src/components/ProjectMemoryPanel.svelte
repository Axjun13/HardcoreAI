<script lang="ts">
  // What the agent remembers about this project across sessions: decisions,
  // known issues, hardware facts and preferences. The user can add entries,
  // mark them resolved, or delete them.
  import { workspaceStore } from "../store";
  import { api } from "../api";
  import { Brain, Trash2, Check, RotateCcw } from "lucide-svelte";

  type Entry = { id: string; kind: string; text: string; source: string; status: string; updated: number };

  let entries: Entry[] = [];
  let kinds: string[] = ["decision", "issue", "fact", "preference"];
  let loadedFor: string | null = null;
  let error = "";
  let newKind = "decision";
  let newText = "";
  let showResolved = false;

  $: projectId = $workspaceStore.activeProjectId as string | null;
  $: if (projectId && projectId !== loadedFor) load(projectId);
  $: visible = entries.filter((e) => showResolved || e.status === "active");
  $: resolvedCount = entries.filter((e) => e.status !== "active").length;

  async function load(pid: string) {
    loadedFor = pid;
    error = "";
    try {
      const data = await api.getProjectMemory(pid);
      entries = data.entries || [];
      if (Array.isArray(data.kinds) && data.kinds.length) kinds = data.kinds;
    } catch (e) {
      entries = [];
      error = "Could not load project memory.";
    }
  }

  async function add() {
    if (!projectId || !newText.trim()) return;
    try {
      await api.addProjectMemory(projectId, newKind, newText.trim());
      newText = "";
      await load(projectId);
    } catch (e) {
      error = "Could not save the note.";
    }
  }

  async function setStatus(entry: Entry, status: string) {
    if (!projectId) return;
    await api.updateProjectMemory(projectId, entry.id, { status }).catch(() => (error = "Could not update the note."));
    await load(projectId);
  }

  async function remove(entry: Entry) {
    if (!projectId) return;
    await api.deleteProjectMemory(projectId, entry.id).catch(() => (error = "Could not delete the note."));
    await load(projectId);
  }
</script>

{#if projectId}
  <div class="rag-section-title" style="margin-top: 14px;">
    <Brain size={13} style="color: var(--accent-violet);" />
    <span>AGENT MEMORY ({entries.filter((e) => e.status === "active").length})</span>
  </div>
  <p class="memory-note">
    Notes the agent keeps about this project between sessions. It sees the active ones at the start of each
    request. Delete anything that is wrong.
  </p>
  {#if visible.length}
    <ul class="memory-list">
      {#each visible as entry (entry.id)}
        <li class:resolved={entry.status !== "active"}>
          <span class="kind {entry.kind}">{entry.kind}</span>
          <span class="text">{entry.text}{#if entry.source === "user"}<em> · you</em>{/if}</span>
          {#if entry.status === "active"}
            <button type="button" title="Mark resolved" onclick={() => setStatus(entry, "resolved")}><Check size={12} /></button>
          {:else}
            <button type="button" title="Make active again" onclick={() => setStatus(entry, "active")}><RotateCcw size={12} /></button>
          {/if}
          <button type="button" title="Delete" onclick={() => remove(entry)}><Trash2 size={12} /></button>
        </li>
      {/each}
    </ul>
  {:else}
    <p class="memory-note">Nothing saved yet.</p>
  {/if}
  {#if resolvedCount}
    <button type="button" class="memory-link" onclick={() => (showResolved = !showResolved)}>
      {showResolved ? "Hide" : "Show"} {resolvedCount} resolved
    </button>
  {/if}
  <form class="memory-add" onsubmit={(e) => { e.preventDefault(); add(); }}>
    <select bind:value={newKind}>
      {#each kinds as kind}<option value={kind}>{kind}</option>{/each}
    </select>
    <input placeholder="e.g. Keep PA13/PA14 free for SWD" maxlength="300" bind:value={newText} />
    <button type="submit" disabled={!newText.trim()}>Add</button>
  </form>
  {#if error}<p class="memory-note" style="color: var(--accent-danger, #e5534b);">{error}</p>{/if}
{/if}

<style>
  .memory-note { font-size: 11.5px; opacity: 0.7; margin: 4px 0 8px; line-height: 1.4; }
  .memory-list { list-style: none; margin: 0 0 6px; padding: 0; display: flex; flex-direction: column; gap: 4px; }
  .memory-list li { display: flex; align-items: flex-start; gap: 6px; font-size: 12px; padding: 5px 6px;
    border: 1px solid var(--border-subtle, rgba(127,127,127,0.25)); border-radius: 6px; }
  .memory-list li.resolved { opacity: 0.55; }
  .memory-list li.resolved .text { text-decoration: line-through; }
  .memory-list .text { flex: 1; line-height: 1.4; word-break: break-word; }
  .memory-list em { opacity: 0.6; font-style: normal; }
  .memory-list button { background: none; border: none; color: inherit; opacity: 0.6; cursor: pointer; padding: 2px; }
  .memory-list button:hover { opacity: 1; }
  .kind { font-size: 10px; text-transform: uppercase; letter-spacing: 0.04em; padding: 1px 5px; border-radius: 4px;
    background: rgba(127,127,127,0.15); white-space: nowrap; }
  .kind.issue { background: rgba(229, 83, 75, 0.18); }
  .kind.decision { background: rgba(124, 92, 255, 0.18); }
  .kind.preference { background: rgba(46, 160, 67, 0.18); }
  .memory-link { background: none; border: none; color: var(--accent-violet, #7c5cff); font-size: 11.5px; cursor: pointer; padding: 0; margin-bottom: 6px; }
  .memory-add { display: flex; gap: 4px; margin-top: 4px; }
  .memory-add select, .memory-add input { font-size: 12px; padding: 4px 6px; border-radius: 5px;
    border: 1px solid var(--border-subtle, rgba(127,127,127,0.3)); background: transparent; color: inherit; }
  .memory-add input { flex: 1; min-width: 0; }
  .memory-add button { font-size: 12px; padding: 4px 10px; border-radius: 5px; cursor: pointer;
    border: 1px solid var(--border-subtle, rgba(127,127,127,0.3)); background: transparent; color: inherit; }
  .memory-add button:disabled { opacity: 0.4; cursor: default; }
</style>
