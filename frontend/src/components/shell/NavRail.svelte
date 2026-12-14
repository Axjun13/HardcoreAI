<script lang="ts">
  import BrandLogo from "./BrandLogo.svelte";
  import { FolderClosed, MessageSquare, Library } from "lucide-svelte";
  import AccountMenu from "./AccountMenu.svelte";
  import type { RailView } from "../../lib/views";

  export let active: RailView = "workspace";
  export let userName = "";
  export let userEmail = "";
  export let isLightTheme = false;
  export let onSelect: (view: RailView) => void;
  export let onProjects: () => void;
  export let onToggleTheme: () => void;
  export let onGettingStarted: () => void;
  export let onAdmin: () => void;
  export let onSwitchUser: () => void;
  export let onSignOut: () => void;
  /** Documents need a project; hide the button on the projects screen. */
  export let hasProject = false;

  $: items = [
    { id: "workspace" as RailView, label: "Chat & editor", icon: MessageSquare },
    ...(hasProject ? [{ id: "knowledge" as RailView, label: "Document library", icon: Library }] : []),
  ];
</script>

<nav class="hc-rail" aria-label="Primary">
  <button type="button" class="hc-logo" title="HardcoreAI — chat" onclick={() => onSelect("workspace")}><BrandLogo size={26} /></button>
  <button type="button" class="hc-rail-btn" aria-label="All projects" onclick={onProjects}>
    <FolderClosed size={17} /><span class="hc-tip">All projects</span>
  </button>
  {#each items as item}
    <button
      type="button"
      class="hc-rail-btn"
      class:active={active === item.id}
      aria-label={item.label}
      aria-current={active === item.id ? "page" : undefined}
      onclick={() => onSelect(item.id)}
    >
      <svelte:component this={item.icon} size={17} />
      <span class="hc-tip">{item.label}</span>
    </button>
  {/each}
  <div class="hc-rail-spacer"></div>
  <AccountMenu {userName} {userEmail} {isLightTheme} {onToggleTheme} {onGettingStarted} {onAdmin} {onSwitchUser} {onSignOut} />
</nav>
