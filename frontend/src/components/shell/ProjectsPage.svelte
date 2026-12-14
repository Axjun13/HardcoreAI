<script lang="ts">
  import BrandLogo from "./BrandLogo.svelte";
  // Shown right after sign-in: create, import, open, rename and delete
  // projects. Opening a project enters the chat workspace.
  import { workspaceStore, actions } from "../../store";
  import { Plus, FolderInput, Pencil, Trash2, Search, ArrowRight, Cpu } from "lucide-svelte";
  import AccountMenu from "./AccountMenu.svelte";

  export let pending = false;
  export let loading = false;
  export let activeProjectId: string | null = null;
  export let userName = "";
  export let userEmail = "";
  export let isLightTheme = false;
  export let onOpen: (id: string) => void;
  export let onCreate: (name: string, description: string) => Promise<boolean>;
  export let onImport: () => void;
  export let onRename: (id: string, name: string) => Promise<void>;
  export let onDelete: (project: any) => void;
  export let onToggleTheme: () => void;
  export let onGettingStarted: () => void;
  export let onAdmin: () => void;
  export let onSwitchUser: () => void;
  export let onSignOut: () => void;

  let name = "";
  let description = "";
  let query = "";
  let renamingId: string | null = null;
  let renameValue = "";
  let creating = false;

  $: boards = $workspaceStore.boardCatalog;
  $: projects = [...($workspaceStore.projectsList || [])]
    .sort((a: any, b: any) => new Date(b.updated_at || b.created_at || 0).getTime() - new Date(a.updated_at || a.created_at || 0).getTime())
    .filter((p: any) => !query.trim() || `${p.name} ${p.description || ""} ${p.board_id || ""}`.toLowerCase().includes(query.trim().toLowerCase()));
  $: total = ($workspaceStore.projectsList || []).length;

  const boardLabel = (id: string | null) => (id ? boards.find((b: any) => b.id === id)?.label || id : "No board yet");
  function when(iso: string) {
    if (!iso) return "";
    const d = new Date(iso);
    const days = Math.floor((Date.now() - d.getTime()) / 86400000);
    if (days <= 0) return "today";
    if (days === 1) return "yesterday";
    if (days < 30) return `${days} days ago`;
    return d.toLocaleDateString();
  }

  async function create(e: SubmitEvent) {
    e.preventDefault();
    const n = name.trim();
    if (!n || creating) return;
    creating = true;
    try {
      const ok = await onCreate(n, description.trim());
      if (ok) {
        name = "";
        description = "";
      }
    } finally {
      creating = false;
    }
  }

  async function commitRename(id: string) {
    const v = renameValue.trim();
    renamingId = null;
    if (v) await onRename(id, v);
  }

  function focus(node: HTMLInputElement) {
    node.focus();
    node.select();
  }
</script>

<div class="hc-projects">
  <header class="hc-projects-top">
    <div class="hc-projects-brand"><BrandLogo variant="horizontal" size={26} /></div>
    <AccountMenu {userName} {userEmail} {isLightTheme} placement="down-left" {onToggleTheme} {onGettingStarted} {onAdmin} {onSwitchUser} {onSignOut} />
  </header>

  <main class="hc-projects-body">
    <section class="hc-projects-intro">
      <h1>Projects</h1>
      <p>Each project is one board: its documents, research, firmware and build history. Open one to continue, or start a new bring-up.</p>
    </section>

    <div class="hc-projects-grid">
      <form class="hc-card hc-projects-new" onsubmit={create}>
        <div class="hc-card-head"><strong>New project</strong></div>
        <div class="hc-card-pad" style="display:grid;gap:10px">
          <label class="hc-field" style="margin:0">
            <span>Name</span>
            <input class="hc-input" placeholder="e.g. Gripper PCB rev C" bind:value={name} maxlength="120" />
          </label>
          <label class="hc-field" style="margin:0">
            <span>What is it? (optional)</span>
            <textarea class="hc-input" style="height:72px;padding:8px 10px;resize:vertical" placeholder="Board, MCU, what the firmware should do…" bind:value={description}></textarea>
          </label>
          <button type="submit" class="hc-btn primary" disabled={!name.trim() || creating || pending}><Plus size={14} /> {creating ? "Creating…" : "Create project"}</button>
          <button type="button" class="hc-btn" disabled={pending} onclick={onImport}><FolderInput size={14} /> Import existing folder</button>
          <p class="hc-hint" style="margin:0">The board is picked inside the project — or HardcoreAI suggests one during research.</p>
        </div>
      </form>

      <section class="hc-card hc-projects-list">
        <div class="hc-card-head">
          <strong>Your projects{total ? ` · ${total}` : ""}</strong>
          {#if total > 4}
            <div style="position:relative;width:220px">
              <Search size={13} style="position:absolute;left:9px;top:9px;color:var(--hc-dim)" />
              <input class="hc-input" style="height:30px;padding-left:28px" placeholder="Search projects" bind:value={query} />
            </div>
          {/if}
        </div>
        {#if loading}
          <div class="hc-empty">Loading projects…</div>
        {:else if $workspaceStore.projectsError && !total}
          <div class="hc-empty" role="alert">
            {$workspaceStore.projectsError}
            <div style="margin-top:8px"><button type="button" class="hc-btn sm" onclick={() => actions.refreshProjectList()}>Try again</button></div>
          </div>
        {:else if !projects.length}
          <div class="hc-empty">{total ? "No projects match your search." : "No projects yet. Create your first one on the left."}</div>
        {:else}
          <ul class="hc-project-rows">
            {#each projects as p (p.id)}
              <li class="hc-project-row" class:current={String(p.id) === String(activeProjectId)}>
                {#if renamingId === p.id}
                  <form class="hc-row" style="flex:1" onsubmit={(e) => { e.preventDefault(); void commitRename(p.id); }}>
                    <input class="hc-input" bind:value={renameValue} use:focus onkeydown={(e) => e.key === "Escape" && (renamingId = null)} />
                    <button type="submit" class="hc-btn primary sm">Save</button>
                    <button type="button" class="hc-btn ghost sm" onclick={() => (renamingId = null)}>Cancel</button>
                  </form>
                {:else}
                  <button type="button" class="hc-project-open" disabled={pending} onclick={() => onOpen(p.id)}>
                    <span class="nm">{p.name}{#if String(p.id) === String(activeProjectId)}<em>last opened</em>{/if}</span>
                    <span class="meta"><Cpu size={12} /> {boardLabel(p.board_id)} · updated {when(p.updated_at || p.created_at)}</span>
                    {#if p.description}<span class="desc">{p.description}</span>{/if}
                  </button>
                  <div class="hc-project-acts">
                    <button type="button" class="hc-icon-btn" title="Rename" onclick={() => { renamingId = p.id; renameValue = p.name; }}><Pencil size={13} /></button>
                    <button type="button" class="hc-icon-btn" title="Delete" onclick={() => onDelete(p)}><Trash2 size={13} /></button>
                    <button type="button" class="hc-btn sm" disabled={pending} onclick={() => onOpen(p.id)}>Open <ArrowRight size={13} /></button>
                  </div>
                {/if}
              </li>
            {/each}
          </ul>
        {/if}
      </section>
    </div>
  </main>
</div>
