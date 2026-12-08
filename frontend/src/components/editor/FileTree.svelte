<script lang="ts">
  import { workspaceStore, actions, type FileItem } from "../../store";
  import { ChevronRight, Plus, FolderPlus, Trash2 } from "lucide-svelte";

  export let onNewFile: (folder: string) => void;
  export let onNewFolder: (folder: string) => void;
  export let onDelete: (path: string, isFolder: boolean) => void;

  $: s = $workspaceStore;
  const visible = (items: FileItem[] | undefined, showHidden: boolean) => (items || []).filter((c) => showHidden || !c.name.startsWith("."));
</script>

{#snippet node(item: FileItem)}
  {#if item.isFolder}
    {@const open = !!s.expandedFolders[item.path]}
    <button type="button" class="hc-node folder" onclick={() => actions.toggleFolder(item.path)}>
      <ChevronRight size={12} class="chev {open ? 'open' : ''}" />
      <span class="nm">{item.name}</span>
      <span class="acts">
        <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
        <span title="New file" onclick={(e) => { e.stopPropagation(); onNewFile(item.path.replace(/^\//, "")); }}><Plus size={11} /></span>
        <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
        <span title="New folder" onclick={(e) => { e.stopPropagation(); onNewFolder(item.path.replace(/^\//, "")); }}><FolderPlus size={11} /></span>
        <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
        <span title="Delete folder" onclick={(e) => { e.stopPropagation(); onDelete(item.path, true); }}><Trash2 size={11} /></span>
      </span>
    </button>
    {#if open}
      <div class="hc-tree-children">
        {#each visible(item.children, s.showHiddenFiles) as child (child.path)}
          {@render node(child)}
        {/each}
      </div>
    {/if}
  {:else}
    <button type="button" class="hc-node" class:active={s.activeFile === item.path} onclick={() => actions.setActiveFile(item.path)} title={item.path}>
      <span style="width:12px;flex:none"></span>
      <span class="nm">{item.name}</span>
      <span class="acts">
        <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
        <span title="Delete file" onclick={(e) => { e.stopPropagation(); onDelete(item.path, false); }}><Trash2 size={11} /></span>
      </span>
    </button>
  {/if}
{/snippet}

<div class="hc-tree">
  {#each visible(s.fileTree, s.showHiddenFiles) as item (item.path)}
    {@render node(item)}
  {:else}
    <div class="hc-empty">No files yet. Ask HardcoreAI to write the firmware, or create a file.</div>
  {/each}
</div>
