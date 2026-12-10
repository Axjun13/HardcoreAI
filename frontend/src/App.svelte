<script lang="ts">
  // HardcoreAI shell — chat-first. This file only wires views together and
  // owns project lifecycle + dialogs; every operation goes through the
  // existing store actions / API client (no backend contract changes).
  // The previous IDE layout is preserved in frontend/legacy/App.legacy.svelte.txt.
  import { onMount, tick } from "svelte";
  import { api } from "./api";
  import { authConfigured, authState, signInWithOAuth, signOut, switchUser } from "./auth";
  import { workspaceStore, actions } from "./store";
  import { latestGeneratedFiles } from "./lib/workflow";
  import { research, loadResearch, setActModeHandler } from "./lib/research";
  import { ensureConnected as ensureSerialConnected } from "./lib/serial";
  import type { RailView, WorkspaceMode } from "./lib/views";
  import { Github, RotateCw, Check, Bug, Square } from "lucide-svelte";

  import NavRail from "./components/shell/NavRail.svelte";
  import BoardPicker from "./components/shell/BoardPicker.svelte";
  import ProjectsPage from "./components/shell/ProjectsPage.svelte";
  import ChatWorkspace from "./components/chat/ChatWorkspace.svelte";
  import EditorWorkspace from "./components/editor/EditorWorkspace.svelte";
  import TargetSettings from "./components/hardware/TargetSettings.svelte";
  import EmbeddedConfigurator from "./components/EmbeddedConfigurator.svelte";
  import RagUploadPanel from "./components/RagUploadPanel.svelte";
  import AdminPanel from "./components/AdminPanel.svelte";
  import Onboarding from "./components/Onboarding.svelte";
  import ReadmeModal from "./components/ReadmeModal.svelte";
  import ProjectLimitModal from "./components/ProjectLimitModal.svelte";
  import ActionModeLimitModal from "./components/ActionModeLimitModal.svelte";

  // ── View state ──────────────────────────────────────────────────────────
  // After sign-in the user lands on the Projects page; opening or creating a
  // project enters the app (chat landing).
  let screen: "projects" | "app" = "projects";
  let projectsLoading = true;
  let view: RailView = "workspace";
  let mode: WorkspaceMode = "chat";
  let showAdmin = false;
  let showReadme = false;
  let showOnboarding = false;
  let showProjectLimit = false;
  let showActionLimit = false;
  let actionLimitReason: "code" | "limit" = "limit";
  let actionLimitTokens = 500_000;
  let projectPending = false;
  let choosingAnotherUser = false;

  let isLightTheme = typeof localStorage !== "undefined" && localStorage.getItem("theme") === "light";

  // Dialogs
  let confirmDialog: { title: string; body: string; action: string; run: () => Promise<void> | void } | null = null;
  let promptDialog: { title: string; placeholder: string; value: string; run: (v: string) => Promise<void> | void } | null = null;

  // ── Derived project / board state ───────────────────────────────────────
  $: s = $workspaceStore;
  $: activeProject = s.projectsList?.find((p: any) => String(p.id) === String(s.activeProjectId)) || null;
  $: projectBoardId = (activeProject?.board_id as string) || null;
  $: boardMeta = projectBoardId ? s.boardCatalog.find((b: any) => b.id === projectBoardId) : null;
  $: boardLabel = projectBoardId ? boardMeta?.label || projectBoardId : null;
  $: boardMcu = (boardMeta?.mcu as string) || null;
  $: generated = latestGeneratedFiles(s.aiMessages);
  $: streaming = s.aiMessages.some((m) => m.sender === "ai" && m.streaming);
  $: hasProject = !!s.activeProjectId;
  $: if (!hasProject && view !== "workspace") view = "workspace";

  const phrases = ["Reading the project", "Checking registers and datasheets", "Planning the next step", "Writing firmware"];
  let phraseIndex = 0;
  $: workingPhrase = phrases[phraseIndex];

  // ── Research state (shared with the chat via lib/research) ─────────────
  let researchFor = "";
  $: if ((s.activeProjectId || "") !== researchFor) {
    researchFor = s.activeProjectId || "";
    void loadResearch(researchFor || null);
  }
  // Refresh when an agent run ends (Act-mode TODO statuses change).
  let wasStreaming = false;
  $: {
    if (wasStreaming && !streaming && s.activeProjectId) void loadResearch(s.activeProjectId);
    wasStreaming = streaming;
  }
  function selectView(next: RailView) {
    view = next;
    showAdmin = false;
  }

  // ── Auth / onboarding / limits (unchanged behaviour) ────────────────────
  let onboardingCheckedFor = "";
  $: if ($authState.user?.id && onboardingCheckedFor !== $authState.user.id) {
    onboardingCheckedFor = $authState.user.id;
    api.getOnboarding().then((d) => (showOnboarding = !d.completed)).catch((e) => console.warn("Unable to check onboarding status", e));
  }
  $: if (!$authState.user) {
    onboardingCheckedFor = "";
    showOnboarding = false;
  }
  let premiumCheckedFor = "";
  $: if ($authState.user?.id && premiumCheckedFor !== $authState.user.id) {
    premiumCheckedFor = $authState.user.id;
    api.getActionModeAllowance()
      .then((a) => workspaceStore.update((st) => ({ ...st, isPremium: !!a.premium })))
      .catch(() => {});
  }

  onMount(() => {
    // Ask "would you pay?" once per account: after the agent first generates
    // code, or when the daily cap blocks a request (that event itself proves
    // the cap was hit, so no second "exhausted" check is needed).
    const ask = async (reason: "code" | "limit") => {
      if (showActionLimit) return;
      try {
        const allowance = await api.getActionModeAllowance();
        if (allowance.premium || allowance.willingness_answered) return;
        actionLimitReason = reason;
        actionLimitTokens = Number(allowance.limit) || actionLimitTokens;
        await api.recordWillingnessPromptShown(reason === "code" ? "code_generated" : "action_limit");
        showActionLimit = true;
      } catch (error) {
        console.warn("Unable to load Action Mode allowance", error);
      }
    };
    const onLimit = () => ask("limit");
    const onCode = () => ask("code");
    window.addEventListener("hardcoreai:action-limit", onLimit);
    window.addEventListener("hardcoreai:code-generated", onCode);
    return () => {
      window.removeEventListener("hardcoreai:action-limit", onLimit);
      window.removeEventListener("hardcoreai:code-generated", onCode);
    };
  });

  onMount(() => {
    if (isLightTheme) document.body.classList.add("light-theme");
    // One-time cleanup of legacy global board keys (kept from the IDE build).
    try {
      const FLAG = "hcai_legacy_board_cleared_v1";
      if (!localStorage.getItem(FLAG)) {
        localStorage.removeItem("selectedBoard");
        localStorage.removeItem("selectedBoardInfo");
        localStorage.removeItem("selectedProbe");
        localStorage.setItem(FLAG, "1");
        workspaceStore.update((st) => ({ ...st, selectedBoard: "", selectedBoardInfo: null, selectedProbe: null }));
      }
    } catch (e) {
      console.warn("Legacy board cleanup failed", e);
    }
    const t = window.setInterval(() => (phraseIndex = (phraseIndex + 1) % phrases.length), 2400);
    return () => window.clearInterval(t);
  });

  // Initial data load once signed in.
  let bootedFor = "";
  $: if ($authState.user?.id && bootedFor !== $authState.user.id) {
    bootedFor = $authState.user.id;
    void boot();
  }
  async function boot() {
    screen = "projects";
    projectsLoading = true;
    void actions.loadBoardCatalog();
    await refreshProjectList();
    projectsLoading = false;
    try {
      const res = await api.getAgentProviders();
      const cloud = (res.providers ?? []).find((p: any) => p.id === "cloud");
      if (cloud && $workspaceStore.selectedProvider !== "cloud") {
        localStorage.setItem("selectedProvider", "cloud");
        workspaceStore.update((st) => ({ ...st, selectedProvider: "cloud", agentContextStatus: null }));
      }
    } catch (e) {
      console.warn("Failed to load agent providers", e);
    }
    // Keep the last-opened project id only as a hint on the Projects page.
    const saved = $workspaceStore.activeProjectId;
    if (saved && !$workspaceStore.projectsList.some((p: any) => String(p.id) === String(saved))) closeProject();
  }

  // Hardware status chip.
  onMount(() => {
    const poll = () => {
      if ($authState.user) void actions.pollDeviceStatus();
    };
    poll();
    const t = window.setInterval(poll, 5000);
    return () => window.clearInterval(t);
  });

  function toggleTheme() {
    isLightTheme = !isLightTheme;
    localStorage.setItem("theme", isLightTheme ? "light" : "dark");
    document.body.classList.toggle("light-theme", isLightTheme);
  }

  function clearUserWorkspace() {
    api.setActiveProject(null);
    localStorage.removeItem("activeProjectId");
    localStorage.removeItem("activeFile");
    localStorage.removeItem("openFiles");
    workspaceStore.update((st) => ({
      ...st,
      activeProjectId: null,
      projectsList: [],
      activeFile: null,
      openFiles: [],
      diffTabs: {},
      fileContents: {},
      fileTree: [],
      untrackedPaths: {},
      expandedFolders: {},
      aiMessages: [],
      agentContextStatus: null,
      lastBuild: null,
      lastFlash: null,
    }));
    screen = "projects";
  }

  async function handleSwitchUser() {
    choosingAnotherUser = true;
    if (await switchUser()) clearUserWorkspace();
    else choosingAnotherUser = false;
  }
  async function handleSignOut() {
    choosingAnotherUser = false;
    if (await signOut()) clearUserWorkspace();
  }

  // ── Project lifecycle ───────────────────────────────────────────────────
  function closeProject() {
    api.setActiveProject(null);
    localStorage.removeItem("activeProjectId");
    workspaceStore.update((st) => ({
      ...st,
      activeProjectId: null,
      activeFile: null,
      openFiles: [],
      diffTabs: {},
      fileContents: {},
      fileTree: [],
      untrackedPaths: {},
      aiMessages: [],
      agentContextStatus: null,
      ragDocuments: [],
      buildLogs: [],
      serialLogs: [],
      lastBuild: null,
      lastFlash: null,
      selectedBoard: "",
      selectedBoardInfo: null,
    }));
    view = "workspace";
    mode = "chat";
  }

  async function openProject(id: string) {
    if (projectPending) return;
    projectPending = true;
    try {
      await actions.loadProject(id);
      actions.setShowWelcomeScreen(false);
      view = "workspace";
      mode = "chat";
      showAdmin = false;
      screen = "app";
    } finally {
      projectPending = false;
    }
  }

  /** Leave the workspace for the Projects page (the project stays remembered). */
  function goToProjects() {
    showAdmin = false;
    screen = "projects";
    void refreshProjectList();
  }

  function projectNameFrom(text: string) {
    const first = text.replace(/\s+/g, " ").trim();
    const cleaned = first.replace(/^(i\s+(want|need|would like)\s+to\s+)/i, "").replace(/^(please\s+)/i, "");
    const name = cleaned.length > 48 ? cleaned.slice(0, 48).replace(/\s+\S*$/, "") : cleaned;
    return name ? name.charAt(0).toUpperCase() + name.slice(1) : "New board bring-up";
  }

  /** Refresh the project list without auto-opening a project (unlike actions.loadProjects). */
  async function refreshProjectList() {
    try {
      const projects = await api.getProjects();
      workspaceStore.update((st) => ({ ...st, projectsList: projects }));
    } catch (e) {
      console.warn("Failed to refresh projects", e);
    }
  }

  async function createProject(name: string, description: string): Promise<boolean> {
    try {
      const project = await api.createProject(name, description, null, null);
      // A new project never inherits a previously selected board.
      workspaceStore.update((st) => ({
        ...st,
        selectedBoard: "",
        selectedBoardInfo: null,
        projectsList: [project, ...st.projectsList.filter((p: any) => String(p.id) !== String(project.id))],
      }));
      try {
        localStorage.removeItem("selectedBoard");
        localStorage.removeItem("selectedBoardInfo");
      } catch {}
      await actions.loadProject(project.id);
      void refreshProjectList();
      actions.setShowWelcomeScreen(false);
      view = "workspace";
      mode = "chat";
      showAdmin = false;
      screen = "app";
      return true;
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      if (message.toLowerCase().includes("project limit")) showProjectLimit = true;
      else alert(`Could not create the project: ${message}`);
      return false;
    }
  }

  async function ensureProject(firstMessage: string) {
    if ($workspaceStore.activeProjectId) return true;
    if (projectPending) return false;
    projectPending = true;
    try {
      return await createProject(projectNameFrom(firstMessage), firstMessage.slice(0, 500));
    } finally {
      projectPending = false;
    }
  }

  async function createFromPage(name: string, description: string) {
    if (projectPending) return false;
    projectPending = true;
    try {
      const ok = await createProject(name, description);
      // Put the description in the chat box so it starts the research,
      // instead of being stored and never used.
      if (ok && description.trim()) workspaceStore.update((st) => ({ ...st, pendingChatDraft: description.trim() }));
      return ok;
    } finally {
      projectPending = false;
    }
  }

  async function renameProject(id: string, name: string) {
    try {
      const updated = await api.renameProject(id, name);
      workspaceStore.update((st) => ({
        ...st,
        projectsList: st.projectsList.map((p: any) => (String(p.id) === String(id) ? { ...p, ...updated } : p)),
      }));
    } catch (e) {
      alert(`Could not rename the project: ${e instanceof Error ? e.message : String(e)}`);
    }
  }

  async function importFolder() {
    if (projectPending) return;
    projectPending = true;
    try {
      const path = await api.pickFolder();
      if (!path) return;
      const name = path.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || "Imported Project";
      const project = await api.createProject(name, "", path);
      workspaceStore.update((st) => ({ ...st, projectsList: [project, ...st.projectsList] }));
      await openProjectUnlocked(project.id);
      void refreshProjectList();
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      if (message.toLowerCase().includes("project limit")) showProjectLimit = true;
      else alert(`Import failed: ${message}`);
    } finally {
      projectPending = false;
    }
  }
  async function openProjectUnlocked(id: string) {
    await actions.loadProject(id);
    actions.setShowWelcomeScreen(false);
    view = "workspace";
    mode = "chat";
    screen = "app";
  }

  function deleteProject(project: any) {
    const isActive = String($workspaceStore.activeProjectId) === String(project.id);
    confirmDialog = {
      title: `Delete “${project.name}”?`,
      body: "This permanently erases the project, its files, research and chat history. This cannot be undone.",
      action: "Delete project",
      run: async () => {
        try {
          await api.deleteProject(project.id);
        } catch (e) {
          alert(`Could not delete the project: ${e instanceof Error ? e.message : String(e)}`);
          return;
        }
        workspaceStore.update((st) => ({ ...st, projectsList: st.projectsList.filter((p: any) => String(p.id) !== String(project.id)) }));
        if (isActive || String($workspaceStore.activeProjectId) === String(project.id)) {
          closeProject();
          screen = "projects";
        }
        void refreshProjectList();
      },
    };
  }

  // ── Files (editor) ──────────────────────────────────────────────────────
  function newFile(folder: string) {
    promptDialog = { title: folder ? `New file in ${folder}` : "New file", placeholder: folder ? "filename.c" : "src/main.c", value: "", run: (v) => actions.createFile(v, folder) };
  }
  function newFolder(folder: string) {
    promptDialog = { title: folder ? `New folder in ${folder}` : "New folder", placeholder: "include", value: "", run: (v) => actions.createFolder(v, folder) };
  }
  function deletePath(path: string, isFolder: boolean) {
    confirmDialog = {
      title: `Delete ${path.split("/").pop()}?`,
      body: isFolder ? `This permanently deletes ${path} and everything inside it.` : `This permanently deletes ${path}.`,
      action: "Delete",
      run: () => (isFolder ? actions.deleteFolder(path) : actions.deleteFile(path)),
    };
  }

  // ── Research → firmware handoff (same prompt the IDE used) ──────────────
  function startActMode(startAgent = false, handoff: any = null) {
    view = "workspace";
    mode = "chat";
    if (handoff) research.update((r) => ({ ...r, state: handoff }));
    if (!startAgent) return;
    const pending = (handoff?.todos || [])
      .filter((todo: any) => todo.status !== "completed")
      .map((todo: any) => `- ${todo.label}`)
      .join("\n");
    actions.sendAiMessage(
      `The final research plan is approved. Enter Act mode now. Read final-review.md, plan.md, components.md, verification.md, pin-diagram.md, connection-diagram.md, configuration.md, pin-config.json, and .hardcoreai/component_context.json. Execute the mandatory TODO in order and keep the user informed:\n${pending}\nImplement the firmware and run a build. Fix build errors until it succeeds. Do not flash or upload to hardware; flashing requires a separate explicit user action after the build. Honor the current auto-approve setting for proposed file changes.`,
    );
  }

  setActModeHandler(startActMode);

  async function onHalFilesGenerated(files: { path: string; content: string }[]) {
    const id = $workspaceStore.activeProjectId;
    if (!id) return;
    try {
      await actions.loadProject(id);
      if (files.length > 0) actions.setActiveFile(files[0].path.startsWith("/") ? files[0].path : "/" + files[0].path);
      view = "workspace";
      mode = "editor";
    } catch (e: any) {
      actions.addBuildLog("[HAL] Failed to refresh project: " + e.message);
    }
  }

  function openEditor() {
    view = "workspace";
    mode = "editor";
  }
  function openMonitor() {
    actions.setBottomTab("terminal");
    actions.setTerminalOpen(true);
    openEditor();
    // Connect straight away when the port is known (or is the only one).
    void ensureSerialConnected();
  }

  // Capture the action before clearing dialog state: in Svelte 5 a template
  // {@const} is re-evaluated lazily, so reading it after the state is nulled
  // loses the action (this is why delete/new previously did nothing).
  async function runConfirmDialog() {
    const dialog = confirmDialog;
    confirmDialog = null;
    if (!dialog) return;
    try {
      await dialog.run();
    } catch (e) {
      alert(e instanceof Error ? e.message : String(e));
    }
  }

  async function submitPromptDialog(e: SubmitEvent) {
    e.preventDefault();
    const dialog = promptDialog;
    const value = dialog?.value.trim();
    if (!dialog || !value) return;
    promptDialog = null;
    try {
      await dialog.run(value);
    } catch (err) {
      alert(err instanceof Error ? err.message : String(err));
    }
  }

  function focusInput(node: HTMLInputElement) {
    tick().then(() => {
      node.focus();
      node.select();
    });
  }
</script>

<svelte:window
  onkeydown={(e) => {
    if (e.key === "Escape") {
      confirmDialog = null;
      promptDialog = null;
    }
  }}
/>

{#if !$authState.user}
  <main class="hc-auth" aria-live="polite">
    <section class="hc-auth-card">
      <div class="hc-landing-mark" aria-hidden="true">&gt;_</div>
      <h1>HardcoreAI</h1>
      {#if $authState.loading}
        <p>Restoring your secure session…</p>
      {:else}
        <p>{choosingAnotherUser ? "Choose another account to continue." : "Sign in to open your projects and bring up your board."}</p>
        <button type="button" class="hc-btn primary" disabled={!authConfigured} onclick={() => signInWithOAuth("google")}>Continue with Google</button>
        <button type="button" class="hc-btn" disabled={!authConfigured} onclick={() => signInWithOAuth("github")}><Github size={16} /> Continue with GitHub</button>
      {/if}
      {#if $authState.error}<div class="hc-auth-error" role="alert">{$authState.error}</div>{/if}
    </section>
  </main>
{:else}
  {#if showOnboarding}
    <Onboarding onComplete={() => (showOnboarding = false)} onDismiss={() => (showOnboarding = false)} />
  {/if}

  {#if screen === "projects" && !showAdmin}
    <ProjectsPage
      pending={projectPending}
      loading={projectsLoading}
      activeProjectId={s.activeProjectId}
      userName={$authState.user?.user_metadata?.full_name || $authState.user?.user_metadata?.name || ""}
      userEmail={$authState.user?.email || ""}
      {isLightTheme}
      onOpen={openProject}
      onCreate={createFromPage}
      onImport={importFolder}
      onRename={renameProject}
      onDelete={deleteProject}
      onToggleTheme={toggleTheme}
      onGettingStarted={() => (showReadme = true)}
      onAdmin={() => (showAdmin = true)}
      onSwitchUser={handleSwitchUser}
      onSignOut={handleSignOut}
    />
  {:else}
  <div class="hc-shell">
    <NavRail
      active={showAdmin ? "workspace" : view}
      {hasProject}
      onProjects={goToProjects}
      userName={$authState.user?.user_metadata?.full_name || $authState.user?.user_metadata?.name || ""}
      userEmail={$authState.user?.email || ""}
      {isLightTheme}
      onSelect={selectView}
      onToggleTheme={toggleTheme}
      onGettingStarted={() => (showReadme = true)}
      onAdmin={() => (showAdmin = true)}
      onSwitchUser={handleSwitchUser}
      onSignOut={handleSignOut}
    />

    <div class="hc-main">
      <header class="hc-topbar">
        {#if view === "workspace" && !showAdmin}
          <div class="hc-seg" role="tablist" aria-label="Workspace">
            <button type="button" role="tab" aria-selected={mode === "chat"} class:active={mode === "chat"} onclick={() => (mode = "chat")}>Chat</button>
            <button type="button" role="tab" aria-selected={mode === "editor"} class:active={mode === "editor"} disabled={!hasProject} onclick={() => (mode = "editor")}>
              Editor{#if generated.files.length}<span class="hc-badge">{generated.files.length}</span>{/if}
            </button>
          </div>
        {:else}
          <div class="hc-seg">
            <button type="button" class="active">{showAdmin ? "Admin" : view === "configurator" ? "Configurator" : "Documents"}</button>
            <button type="button" onclick={() => { if (showAdmin) showAdmin = false; else { selectView("workspace"); mode = "chat"; } }}>{showAdmin && screen === "projects" ? "Back to projects" : "Back to chat"}</button>
          </div>
        {/if}
        {#if activeProject}<span class="hc-topbar-project" title={activeProject.name}>{activeProject.name}</span>{/if}
        <span class="hc-topbar-spacer"></span>
        {#if hasProject && view === "workspace" && mode === "editor"}
          {#if s.isDebugging}
            <button type="button" class="hc-chip" onclick={() => actions.stopDebugging()}><Square size={12} /> Stop debug</button>
          {:else}
            <button type="button" class="hc-chip" disabled={s.isCompiling || s.isFlashing} onclick={() => actions.startDebugging()} title="Start a GDB session on the connected target"><Bug size={13} /> Debug</button>
          {/if}
          <button type="button" class="hc-chip" disabled={s.isCompiling || s.isFlashing} onclick={() => actions.runBuild(false)}>
            {#if s.isCompiling}<RotateCw size={13} /> Building…{:else if s.lastBuild?.success}<Check size={13} /> Rebuild{:else}<RotateCw size={13} /> Build{/if}
          </button>
          {#if s.lastFlash?.flashed}
            <span class="hc-chip ok"><Check size={13} /> Flashed</span>
          {/if}
        {/if}
        <BoardPicker {projectBoardId} {hasProject} onAdvanced={() => selectView("configurator")} />
      </header>

      {#if showAdmin}
        <div class="hc-tool"><div class="hc-tool-body"><AdminPanel onClose={() => (showAdmin = false)} /></div></div>
      {:else if view === "configurator" && hasProject}
        <div class="hc-config">
          <aside class="hc-config-side"><TargetSettings {projectBoardId} /></aside>
          <div class="hc-config-main">
            <EmbeddedConfigurator
              selectedBoard={s.selectedBoard}
              onClose={() => selectView("workspace")}
              onFilesGenerated={onHalFilesGenerated}
            />
          </div>
        </div>
      {:else if view === "knowledge" && hasProject}
        <div class="hc-tool">
          <div class="hc-tool-body">
            <div class="hc-knowledge">
              <h2>Document library</h2>
              <p class="sub">Datasheets, reference manuals, schematics and BOMs for {activeProject?.name || "this project"}. Everything here is chunked, embedded and searchable by HardcoreAI.</p>
              <RagUploadPanel />
            </div>
          </div>
        </div>
      {:else if mode === "editor" && hasProject}
        <EditorWorkspace {isLightTheme} {workingPhrase} onNewFile={newFile} onNewFolder={newFolder} onDelete={deletePath} />
      {:else}
        <ChatWorkspace
          projectName={activeProject?.name || ""}
          {boardLabel}
          {boardMcu}
          {workingPhrase}
          {ensureProject}
          onOpenEditor={openEditor}
          onOpenKnowledge={() => selectView("knowledge")}
          onOpenMonitor={openMonitor}
          onGenerate={() => startActMode(true, $research.state)}
        />
      {/if}
    </div>
  </div>

  {/if}

  {#if showReadme && !showOnboarding}<ReadmeModal onClose={() => (showReadme = false)} />{/if}
  {#if showProjectLimit}<ProjectLimitModal onClose={() => (showProjectLimit = false)} />{/if}
  {#if showActionLimit}<ActionModeLimitModal reason={actionLimitReason} limitTokens={actionLimitTokens} onClose={() => (showActionLimit = false)} />{/if}

  {#if confirmDialog}
    {@const dlg = confirmDialog}
    <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
    <div class="hc-backdrop" onclick={() => (confirmDialog = null)}>
      <div class="hc-dialog" role="dialog" aria-modal="true" tabindex="-1" onclick={(e) => e.stopPropagation()}>
        <h3>{dlg.title}</h3>
        <p>{dlg.body}</p>
        <div class="hc-actions">
          <button type="button" class="hc-btn" onclick={() => (confirmDialog = null)}>Cancel</button>
          <button type="button" class="hc-btn danger" onclick={runConfirmDialog}>{dlg.action}</button>
        </div>
      </div>
    </div>
  {/if}

  {#if promptDialog}
    {@const dlg = promptDialog}
    <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
    <div class="hc-backdrop" onclick={() => (promptDialog = null)}>
      <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
      <form class="hc-dialog" onclick={(e) => e.stopPropagation()} onsubmit={submitPromptDialog}>
        <h3>{dlg.title}</h3>
        <input class="hc-input" placeholder={dlg.placeholder} bind:value={promptDialog.value} use:focusInput />
        <div class="hc-actions">
          <button type="button" class="hc-btn" onclick={() => (promptDialog = null)}>Cancel</button>
          <button type="submit" class="hc-btn primary" disabled={!dlg.value.trim()}>Create</button>
        </div>
      </form>
    </div>
  {/if}
{/if}
