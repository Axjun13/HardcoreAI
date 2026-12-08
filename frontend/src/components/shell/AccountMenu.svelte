<script lang="ts">
  // Avatar + account menu, shared by the nav rail and the Projects page.
  import { Moon, Sun, BookOpen, Shield, UserRound, LogOut } from "lucide-svelte";

  export let userName = "";
  export let userEmail = "";
  export let isLightTheme = false;
  /** Where the menu opens relative to the avatar. */
  export let placement: "right-up" | "down-left" = "right-up";
  export let onToggleTheme: () => void;
  export let onGettingStarted: () => void;
  export let onAdmin: () => void;
  export let onSwitchUser: () => void;
  export let onSignOut: () => void;

  let open = false;
  $: initials = (userName || userEmail || "U")
    .split(/[\s@._-]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((p) => p[0]!.toUpperCase())
    .join("");

  function pick(fn: () => void) {
    open = false;
    fn();
  }
</script>

<svelte:window onclick={(e) => { if (open && !(e.target as HTMLElement).closest(".hc-account")) open = false; }} />

<div class="hc-account" style="position:relative">
  <button type="button" class="hc-avatar" title={userEmail || "Account"} aria-haspopup="menu" aria-expanded={open} onclick={() => (open = !open)}>{initials}</button>
  {#if open}
    <div class="hc-menu" role="menu" style={placement === "right-up" ? "left:40px;bottom:0" : "right:0;top:38px"}>
      <div class="hc-menu-head"><strong>{userName || "Signed in"}</strong><small>{userEmail}</small></div>
      <button type="button" role="menuitem" onclick={() => pick(onToggleTheme)}>{#if isLightTheme}<Moon size={14} /> Dark theme{:else}<Sun size={14} /> Light theme{/if}</button>
      <button type="button" role="menuitem" onclick={() => pick(onGettingStarted)}><BookOpen size={14} /> Getting started</button>
      <button type="button" role="menuitem" onclick={() => pick(onAdmin)}><Shield size={14} /> Admin panel</button>
      <hr />
      <button type="button" role="menuitem" onclick={() => pick(onSwitchUser)}><UserRound size={14} /> Switch user</button>
      <button type="button" role="menuitem" class="danger" onclick={() => pick(onSignOut)}><LogOut size={14} /> Sign out</button>
    </div>
  {/if}
</div>
