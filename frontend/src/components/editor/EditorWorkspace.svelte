<script lang="ts">
  // Secondary workspace: explorer | code | copilot, with the hardware
  // monitoring panel (Serial / Build / Problems) under the editor.
  import { workspaceStore, actions } from "../../store";
  import { Plus, FolderPlus, Eye, EyeOff, Sparkles } from "lucide-svelte";
  import FileTree from "./FileTree.svelte";
  import DebugPanel from "./DebugPanel.svelte";
  import CodeEditor from "./CodeEditor.svelte";
  import BottomPanel from "./BottomPanel.svelte";
  import CopilotPane from "./CopilotPane.svelte";

  export let isLightTheme = false;
  export let workingPhrase = "Working";
  export let onNewFile: (folder: string) => void;
  export let onNewFolder: (folder: string) => void;
  export let onDelete: (path: string, isFolder: boolean) => void;

  let explorerTab: "files" | "debug" = "files";
  // Narrow windows show the Copilot as a slide-over panel: start it closed there.
  let showCopilot = typeof window === "undefined" || window.innerWidth > 860;
  let bottomHeight = 240;
  let dragging = false;

  $: s = $workspaceStore;
  $: buildState = (s.isCompiling ? "running" : s.lastBuild ? (s.lastBuild.success ? "ok" : "failed") : "none") as "ok" | "failed" | "running" | "none";
  $: if (s.isDebugging) explorerTab = "debug";

  function startDrag(e: MouseEvent) {
    e.preventDefault();
    dragging = true;
    const startY = e.clientY;
    const start = bottomHeight;
    const move = (ev: MouseEvent) => (bottomHeight = Math.max(120, Math.min(window.innerHeight * 0.7, start - (ev.clientY - startY))));
    const up = () => {
      dragging = false;
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", up);
    };
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
  }
</script>

<div class="hc-editor" class:no-copilot={!showCopilot} style="--hc-bottom-h:{bottomHeight}px" class:dragging>
  <aside class="hc-explorer" aria-label="Explorer">
    <div class="hc-explorer-head">
      <div class="hc-explorer-tabs">
        <button type="button" class="hc-btn ghost xs" style={explorerTab === "files" ? "color:var(--hc-text)" : ""} onclick={() => (explorerTab = "files")}>EXPLORER</button>
        <button type="button" class="hc-btn ghost xs" style={explorerTab === "debug" ? "color:var(--hc-text)" : ""} onclick={() => (explorerTab = "debug")}>DEBUG{#if s.isDebugging}&nbsp;<span class="hc-dot on"></span>{/if}</button>
      </div>
      {#if explorerTab === "files"}
        <div style="display:flex">
          <button type="button" class="hc-icon-btn" title="New file" onclick={() => onNewFile("")}><Plus size={13} /></button>
          <button type="button" class="hc-icon-btn" title="New folder" onclick={() => onNewFolder("")}><FolderPlus size={13} /></button>
          <button type="button" class="hc-icon-btn" class:active={s.showHiddenFiles} title={s.showHiddenFiles ? "Hide dotfiles" : "Show dotfiles"} onclick={() => actions.toggleHiddenFiles()}>{#if s.showHiddenFiles}<Eye size={13} />{:else}<EyeOff size={13} />{/if}</button>
        </div>
      {/if}
    </div>
    {#if explorerTab === "files"}
      <FileTree {onNewFile} {onNewFolder} {onDelete} />
    {:else}
      <DebugPanel />
    {/if}
  </aside>

  <section class="hc-center" style="grid-template-rows: 38px minmax(0,1fr) 28px {s.terminalOpen ? 'auto' : '0px'}">
    <CodeEditor {isLightTheme} {buildState} bottomOpen={s.terminalOpen} onToggleBottom={() => actions.setTerminalOpen(!s.terminalOpen)} />
    {#if s.terminalOpen}
      <div style="position:relative">
        <!-- svelte-ignore a11y_no_static_element_interactions -->
        <div style="position:absolute;top:-3px;left:0;right:0;height:6px;cursor:row-resize;z-index:5" onmousedown={startDrag}></div>
        <BottomPanel onAsk={(t) => actions.sendAiMessage(t)} />
      </div>
    {/if}
  </section>

  {#if showCopilot}
    <CopilotPane {workingPhrase} onClose={() => (showCopilot = false)} />
  {:else}
    <button type="button" class="hc-btn sm hc-copilot-open" onclick={() => (showCopilot = true)}><Sparkles size={13} /> Copilot</button>
  {/if}
</div>
