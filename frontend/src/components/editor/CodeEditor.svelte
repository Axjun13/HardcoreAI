<script lang="ts">
  // Center column of the Editor workspace: tabs, Monaco (code, proposal
  // diffs, markdown preview) and the status bar. Logic moved from the former
  // App.svelte; saving still goes through actions.updateFileContent.
  import { onDestroy } from "svelte";
  import * as monaco from "monaco-editor";
  import { workspaceStore, actions, DIFF_PREFIX, isDebugFile } from "../../store";
  import { renderMarkdown, languageForFile } from "../../lib/markdown";
  import { parseProblems } from "../../lib/workflow";

  export let isLightTheme = false;
  export let buildState: "ok" | "failed" | "running" | "none" = "none";
  export let onToggleBottom: () => void;
  export let bottomOpen = true;

  let editor: monaco.editor.IStandaloneCodeEditor | null = null;
  let diffEditor: monaco.editor.IStandaloneDiffEditor | null = null;
  let decorations: monaco.editor.IEditorDecorationsCollection | null = null;
  let lastSynced: string | null = null;
  let applyingRemote = false;
  let line = 1;
  let column = 1;
  let markdownPreview = true;
  let saving: Record<string, number> = {};

  $: s = $workspaceStore;
  $: activeFile = s.activeFile;
  $: isDiff = !!activeFile && activeFile.startsWith(DIFF_PREFIX);
  $: isMarkdown = !!activeFile && !isDiff && activeFile.endsWith(".md");
  $: if (activeFile) { void activeFile; markdownPreview = true; }

  $: activeDiff = (() => {
    if (!activeFile || !isDiff) return null;
    const ref = s.diffTabs[activeFile];
    if (!ref) return null;
    const m = s.aiMessages.find((x) => x.id === ref.msgId);
    const proposal = m?.proposals?.find((p) => p.path === ref.path);
    return proposal ? { ...ref, proposal } : null;
  })();

  function theme() {
    return isLightTheme ? "vs" : "hc-dark";
  }

  monaco.editor.defineTheme("hc-dark", {
    base: "vs-dark",
    inherit: true,
    rules: [
      { token: "comment", foreground: "5c626b", fontStyle: "italic" },
      { token: "keyword", foreground: "7fb4ff" },
      { token: "string", foreground: "e0b467" },
      { token: "number", foreground: "f0b03a" },
      { token: "type", foreground: "86d98b" },
    ],
    colors: {
      "editor.background": "#0b0c0f",
      "editor.lineHighlightBackground": "#14171c",
      "editorLineNumber.foreground": "#3c4149",
      "editorLineNumber.activeForeground": "#7c828c",
      "editorGutter.background": "#0b0c0f",
      "editor.selectionBackground": "#2a3140",
      "editorIndentGuide.background1": "#16191e",
    },
  });
  $: monaco.editor.setTheme(isLightTheme ? "vs" : "hc-dark");

  function initMonaco(node: HTMLElement) {
    editor = monaco.editor.create(node, {
      value: s.fileContents[s.activeFile || ""] || "",
      language: languageForFile(s.activeFile || ""),
      theme: theme(),
      automaticLayout: true,
      fontFamily: "JetBrains Mono",
      fontSize: 13,
      lineHeight: 22,
      minimap: { enabled: false },
      glyphMargin: true,
      scrollBeyondLastLine: false,
      renderLineHighlight: "line",
      padding: { top: 12 },
    });
    lastSynced = s.activeFile;
    document.fonts?.ready.then(() => {
      monaco.editor.remeasureFonts();
      editor?.layout();
    });
    const change = editor.onDidChangeModelContent(() => {
      if (applyingRemote || !editor) return;
      const path = $workspaceStore.activeFile;
      if (!path || path.startsWith(DIFF_PREFIX)) return;
      actions.updateFileContent(path, editor.getValue());
      if (!editedSinceBuild.has(path)) editedSinceBuild = new Set([...editedSinceBuild, path]);
      saving = { ...saving, [path]: Date.now() };
      setTimeout(() => (saving = { ...saving }), 1300);
    });
    const cursor = editor.onDidChangeCursorPosition((e) => {
      line = e.position.lineNumber;
      column = e.position.column;
    });
    const mouse = editor.onMouseDown((e) => {
      if (e.target.type === monaco.editor.MouseTargetType.GUTTER_GLYPH_MARGIN) {
        const ln = e.target.position?.lineNumber;
        const path = $workspaceStore.activeFile;
        if (ln && path) actions.toggleBreakpoint(path, ln);
      }
    });
    return {
      destroy() {
        change.dispose();
        cursor.dispose();
        mouse.dispose();
        decorations = null;
        editor?.dispose();
        editor = null;
        lastSynced = null;
      },
    };
  }

  function setValueQuietly(value: string) {
    if (!editor) return;
    applyingRemote = true;
    editor.setValue(value);
    applyingRemote = false;
  }

  // Switch files, and pick up external writes (agent apply, refresh) when the
  // user isn't typing in this file.
  $: if (editor && activeFile && !isDiff) {
    const content = s.fileContents[activeFile] ?? "";
    if (activeFile !== lastSynced) {
      setValueQuietly(content);
      monaco.editor.setModelLanguage(editor.getModel()!, languageForFile(activeFile));
      lastSynced = activeFile;
    } else if (!editor.hasTextFocus() && editor.getValue() !== content) {
      setValueQuietly(content);
    }
    editor.updateOptions({ readOnly: !!s.untrackedPaths[activeFile] });
  }

  $: if (editor) {
    const decs: monaco.editor.IModelDeltaDecoration[] = [];
    if (activeFile) {
      for (const bp of s.debugBreakpoints) {
        if (isDebugFile(bp.file, activeFile)) decs.push({ range: new monaco.Range(bp.line, 1, bp.line, 1), options: { glyphMarginClassName: "gutter-breakpoint" } });
      }
      if (s.debugHalted && s.debugCurrentLine && isDebugFile(s.debugCurrentFile, activeFile)) {
        decs.push({ range: new monaco.Range(s.debugCurrentLine, 1, s.debugCurrentLine, 1), options: { isWholeLine: true, className: "debug-line-highlight", glyphMarginClassName: "gutter-current-line" } });
      }
    }
    if (!decorations) decorations = editor.createDecorationsCollection(decs);
    else decorations.set(decs);
  }

  // Compiler errors and warnings from the last build, underlined in the open
  // file (the same list the Problems tab shows).
  // Line numbers go stale once the file is edited: hide its markers until the next build.
  let editedSinceBuild = new Set<string>();
  let markersForLogs: string[] | null = null;
  $: if (s.buildLogs !== markersForLogs) { markersForLogs = s.buildLogs; editedSinceBuild = new Set(); }
  $: buildProblems = parseProblems(s.buildLogs);
  $: if (editor) {
    const model = editor.getModel();
    if (model) {
      const path = (activeFile || "").replace(/\\/g, "/");
      const markers = !path || isDiff || editedSinceBuild.has(activeFile || "") ? [] : buildProblems
        .filter((p) => {
          const f = p.file.replace(/\\/g, "/");
          return f === path || f.endsWith("/" + path) || path.endsWith("/" + f);
        })
        .map((p) => ({
          startLineNumber: p.line,
          startColumn: p.column || 1,
          endLineNumber: p.line,
          endColumn: model.getLineMaxColumn(Math.min(Math.max(p.line, 1), model.getLineCount())),
          message: p.message,
          severity: p.severity === "error" ? monaco.MarkerSeverity.Error : monaco.MarkerSeverity.Warning,
          source: "compiler",
        }));
      monaco.editor.setModelMarkers(model, "build", markers);
    }
  }

  function initDiff(node: HTMLElement) {
    const d = activeDiff;
    const lang = languageForFile(d?.proposal.path || "");
    const original = monaco.editor.createModel(d?.proposal.old || "", lang);
    const modified = monaco.editor.createModel(d?.proposal.deleted ? "" : d?.proposal.code || "", lang);
    diffEditor = monaco.editor.createDiffEditor(node, {
      theme: theme(),
      automaticLayout: true,
      fontFamily: "JetBrains Mono",
      fontSize: 13,
      minimap: { enabled: false },
      readOnly: true,
      renderSideBySide: true,
    });
    diffEditor.setModel({ original, modified });
    return {
      destroy() {
        diffEditor?.dispose();
        diffEditor = null;
        original.dispose();
        modified.dispose();
      },
    };
  }

  onDestroy(() => {
    editor?.dispose();
    diffEditor?.dispose();
  });

  $: isSaving = (p: string) => !!saving[p] && Date.now() - saving[p] < 1200;
  $: lang = activeFile && !isDiff ? languageForFile(activeFile) : "";
</script>

<div class="hc-tabs" role="tablist">
  {#each s.openFiles as path}
    {@const diff = path.startsWith(DIFF_PREFIX)}
    <button type="button" role="tab" class="hc-tab" class:active={path === activeFile} class:diff onclick={() => actions.setActiveFile(path)} title={diff ? path.slice(DIFF_PREFIX.length) : path}>
      <span>{diff ? `${path.slice(DIFF_PREFIX.length).split("/").pop()} · diff` : path.split("/").pop()}</span>
      {#if !diff && isSaving(path)}<span class="mod" title="Saving"></span>{/if}
      <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
      <span class="x" title="Close" onclick={(e) => { e.stopPropagation(); actions.closeFileTab(path); }}>×</span>
    </button>
  {/each}
</div>

<div class="hc-editor-body">
  {#if activeDiff}
    <div class="hc-diffbar">
      <span>{activeDiff.proposal.deleted ? "Proposed deletion" : activeDiff.proposal.created ? "Proposed new file" : "Proposed change"} · <span class="hc-mono">{activeDiff.proposal.path}</span></span>
      <span class="sp"></span>
      {#if activeDiff.proposal.decision === "pending"}
        <button type="button" class="hc-btn ghost xs" onclick={() => actions.rejectProposal(activeDiff.msgId, activeDiff.path)}>Dismiss</button>
        <button type="button" class="hc-btn primary xs" onclick={() => actions.approveProposal(activeDiff.msgId, activeDiff.path)}>Apply</button>
        <button type="button" class="hc-btn xs" onclick={() => actions.approveAllProposals(activeDiff.msgId)}>Apply all</button>
      {:else}
        <span class={activeDiff.proposal.decision === "allowed" ? "hc-ok" : "hc-dim"}>{activeDiff.proposal.decision === "allowed" ? "Applied" : "Dismissed"}</span>
      {/if}
    </div>
    {#key activeFile}
      <div class="monaco-container" use:initDiff></div>
    {/key}
  {:else if isDiff}
    <div class="hc-editor-empty">This proposal is no longer available.</div>
  {:else if activeFile}
    {#if isMarkdown}
      <div class="hc-diffbar" style="color:var(--hc-muted)">
        <span class="hc-mono">{activeFile}</span><span class="sp"></span>
        <div class="hc-seg"><button type="button" class:active={markdownPreview} onclick={() => (markdownPreview = true)}>Preview</button><button type="button" class:active={!markdownPreview} onclick={() => (markdownPreview = false)}>Source</button></div>
      </div>
    {/if}
    {#if isMarkdown && markdownPreview}
      <div class="hc-md hc-ai-body"><div class="chat-markdown">{@html renderMarkdown(s.fileContents[activeFile] || "")}</div></div>
    {:else}
      <div class="monaco-container" use:initMonaco></div>
    {/if}
  {:else}
    <div class="hc-editor-empty">
      <div>Open a file from the explorer.<br /><span class="hc-dim">Generated firmware lands here after the agent writes it.</span></div>
    </div>
  {/if}
</div>

<div class="hc-statusbar">
  <span>{lang ? (lang === "c" ? "C" : lang) : "—"} · UTF-8</span>
  {#if activeFile && !isDiff}<span>Ln {line}, Col {column}</span>{/if}
  {#if activeFile && s.untrackedPaths[activeFile]}<span>read-only (build output)</span>{/if}
  <span class={buildState === "ok" ? "hc-ok" : buildState === "failed" ? "hc-err" : buildState === "running" ? "hc-warn" : ""}>
    {buildState === "ok" ? "build ok" : buildState === "failed" ? "build failed" : buildState === "running" ? "building…" : "not built"}
  </span>
  <span class="sp"></span>
  <span class={s.deviceStatus.connected ? "hc-ok" : ""}>{s.deviceStatus.connected ? `${s.deviceStatus.probe || "probe"} connected` : "no debugger"}</span>
  <button type="button" onclick={onToggleBottom}>{bottomOpen ? "hide panel" : "show panel"}</button>
</div>
