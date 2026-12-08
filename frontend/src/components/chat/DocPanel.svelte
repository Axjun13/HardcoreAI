<script lang="ts">
  // Document panel beside the chat, like documents in claude.ai: the chat
  // stays usable on the left while a file, a proposed change or a research
  // document is open on the right. Content is read live from the stores, so
  // it follows the agent while it writes.
  import { onMount } from "svelte";
  import { workspaceStore, actions } from "../../store";
  import { research } from "../../lib/research";
  import { renderMarkdown, languageForFile } from "../../lib/markdown";
  import { closeDoc, RESEARCH_DOC_NAME, type DocRef } from "../../lib/docPanel";
  import { X, Copy, Check, Download, PanelRightOpen, FileText, FileCode } from "lucide-svelte";

  export let doc: DocRef;
  export let onOpenEditor: () => void;

  type Resolved = {
    title: string;
    path: string;
    content: string;
    original: string | null; // set when showing a pending change as a diff
    status: "" | "writing" | "pending" | "applied" | "rejected" | "deleted";
    missing: string;
  };

  let view: "preview" | "code" = "preview";
  let copied = false;
  let lastDocKey = "";

  $: s = $workspaceStore;
  $: rstate = $research.state;
  $: resolved = resolve(doc, s, rstate);
  $: isMarkdown = /\.md$/i.test(resolved.path);
  $: docKey = JSON.stringify(doc);
  $: if (docKey !== lastDocKey) { lastDocKey = docKey; view = "preview"; }
  $: showPreview = isMarkdown && view === "preview" && resolved.original === null;
  $: lineCount = resolved.content ? resolved.content.split("\n").length : 0;

  const norm = (p: string) => p.replace(/^\/+/, "");

  // Newest message first: the file's latest proposed or written content.
  function fromMessages(path: string, msgId?: string) {
    const msgs = s.aiMessages || [];
    for (let i = msgs.length - 1; i >= 0; i--) {
      const m: any = msgs[i];
      if (msgId && m.id !== msgId) continue;
      const steps = [...(m.steps || [])].reverse();
      const step = steps.find((st: any) => (st.kind === "code" || st.kind === "proposal") && st.path && norm(st.path) === path);
      if (step) return { code: String(step.code ?? ""), streaming: !!m.streaming && step === steps[0] };
    }
    return null;
  }

  function resolve(d: DocRef, ws: typeof s, rs: any): Resolved {
    if (d.kind === "research") {
      const content = (d.which === "plan" ? rs?.plan_markdown : d.which === "verification" ? rs?.verification_markdown : rs?.final_markdown) || "";
      const name = RESEARCH_DOC_NAME[d.which];
      return { title: name, path: name, content, original: null, status: "", missing: content ? "" : "This document hasn't been written yet." };
    }
    const path = norm(d.path);
    const title = path.split("/").pop() || path;
    if (d.kind === "proposal") {
      const m: any = ws.aiMessages.find((x) => x.id === d.msgId);
      const p = m?.proposals?.find((x: any) => norm(x.path) === path);
      if (p) {
        const status = p.deleted ? "deleted" : p.decision === "allowed" ? "applied" : p.decision === "rejected" ? "rejected" : "pending";
        return {
          title, path,
          content: p.deleted ? "" : p.code,
          original: status === "pending" ? (p.old || "") : null,
          status,
          missing: p.deleted && status !== "pending" ? "This file was deleted." : "",
        };
      }
    }
    const saved = ws.fileContents["/" + path];
    const live = fromMessages(path, d.kind === "file" ? d.msgId : undefined);
    if (live?.streaming) return { title, path, content: live.code, original: null, status: "writing", missing: "" };
    if (saved !== undefined) return { title, path, content: saved, original: null, status: "", missing: "" };
    if (live) return { title, path, content: live.code, original: null, status: "", missing: "" };
    return { title, path, content: "", original: null, status: "", missing: "This file isn't in the project anymore." };
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(resolved.content);
      copied = true;
      setTimeout(() => (copied = false), 1200);
    } catch {
      /* clipboard blocked */
    }
  }

  function download() {
    const blob = new Blob([resolved.content], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = resolved.title;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function openInEditor() {
    if (doc.kind === "proposal" && resolved.status === "pending") actions.openDiffProposal(doc.msgId, doc.path);
    else if (doc.kind !== "research") actions.setActiveFile("/" + norm(doc.path));
    closeDoc();
    onOpenEditor();
  }

  function accept() {
    if (doc.kind === "proposal") void actions.approveProposal(doc.msgId, doc.path);
  }
  function reject() {
    if (doc.kind === "proposal") actions.rejectProposal(doc.msgId, doc.path);
  }

  onMount(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !(e.target as HTMLElement)?.closest?.("textarea,input")) closeDoc();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  // Read-only Monaco view (plain file or a diff of a pending change). Monaco
  // is loaded on first use so the chat page stays light.
  type ViewParams = { content: string; original: string | null; language: string; follow: boolean };
  function monacoView(node: HTMLElement, params: ViewParams) {
    let monaco: typeof import("monaco-editor") | null = null;
    let editor: import("monaco-editor").editor.IStandaloneCodeEditor | null = null;
    let diff: import("monaco-editor").editor.IStandaloneDiffEditor | null = null;
    let current = params;
    let disposed = false;

    const theme = () => (document.body.classList.contains("light-theme") ? "vs" : "hc-dark");
    const options = {
      readOnly: true,
      automaticLayout: true,
      minimap: { enabled: false },
      fontFamily: "JetBrains Mono",
      fontSize: 12.5,
      lineHeight: 20,
      scrollBeyondLastLine: false,
      padding: { top: 10 },
    };

    function create() {
      if (!monaco) return;
      monaco.editor.defineTheme("hc-dark", {
        base: "vs-dark",
        inherit: true,
        rules: [{ token: "comment", foreground: "5c626b", fontStyle: "italic" }],
        colors: { "editor.background": "#0b0c0f", "editorGutter.background": "#0b0c0f" },
      });
      monaco.editor.setTheme(theme());
      if (current.original !== null) {
        diff = monaco.editor.createDiffEditor(node, { ...options, renderSideBySide: node.clientWidth > 760, originalEditable: false });
        diff.setModel({
          original: monaco.editor.createModel(current.original, current.language),
          modified: monaco.editor.createModel(current.content, current.language),
        });
      } else {
        editor = monaco.editor.create(node, { ...options, value: current.content, language: current.language });
      }
    }

    function teardown() {
      if (diff) {
        const m = diff.getModel();
        diff.dispose();
        m?.original.dispose();
        m?.modified.dispose();
        diff = null;
      }
      editor?.dispose();
      editor = null;
    }

    import("monaco-editor").then((m) => {
      if (disposed) return;
      monaco = m;
      create();
    });

    return {
      update(next: ViewParams) {
        const modeChanged = (next.original === null) !== (current.original === null);
        current = next;
        if (!monaco) return;
        if (modeChanged) { teardown(); create(); return; }
        if (diff) {
          const m = diff.getModel();
          if (m && m.original.getValue() !== next.original) m.original.setValue(next.original || "");
          if (m && m.modified.getValue() !== next.content) m.modified.setValue(next.content);
        } else if (editor) {
          const model = editor.getModel();
          if (model) monaco.editor.setModelLanguage(model, next.language);
          if (editor.getValue() !== next.content) {
            editor.setValue(next.content);
            if (next.follow) editor.revealLine(editor.getModel()?.getLineCount() || 1);
          }
        }
      },
      destroy() {
        disposed = true;
        teardown();
      },
    };
  }

  const STATUS_TEXT: Record<string, string> = {
    writing: "writing…",
    pending: "change awaiting your approval",
    applied: "applied",
    rejected: "dismissed",
    deleted: "deleted",
  };
</script>

<aside class="hc-docpanel" aria-label="Document: {resolved.title}">
  <header class="hc-docpanel-head">
    <span class="hc-docpanel-icon">{#if isMarkdown}<FileText size={14} />{:else}<FileCode size={14} />{/if}</span>
    <div class="hc-docpanel-title">
      <strong title={resolved.path}>{resolved.title}</strong>
      <small>
        {resolved.path !== resolved.title ? resolved.path + " · " : ""}{lineCount} {lineCount === 1 ? "line" : "lines"}
        {#if resolved.status}<span class="hc-docpanel-status {resolved.status}">{STATUS_TEXT[resolved.status]}</span>{/if}
      </small>
    </div>
    {#if isMarkdown && resolved.original === null && !resolved.missing}
      <div class="hc-seg hc-docpanel-seg" role="tablist">
        <button type="button" role="tab" class:active={view === "preview"} aria-selected={view === "preview"} onclick={() => (view = "preview")}>Preview</button>
        <button type="button" role="tab" class:active={view === "code"} aria-selected={view === "code"} onclick={() => (view = "code")}>Code</button>
      </div>
    {/if}
    <button type="button" class="hc-icon-btn" title="Copy" aria-label="Copy" disabled={!resolved.content} onclick={copy}>{#if copied}<Check size={14} />{:else}<Copy size={14} />{/if}</button>
    <button type="button" class="hc-icon-btn" title="Download" aria-label="Download" disabled={!resolved.content} onclick={download}><Download size={14} /></button>
    {#if doc.kind !== "research"}
      <button type="button" class="hc-icon-btn" title="Open in editor" aria-label="Open in editor" onclick={openInEditor}><PanelRightOpen size={14} /></button>
    {/if}
    <button type="button" class="hc-icon-btn" title="Close (Esc)" aria-label="Close document" onclick={closeDoc}><X size={15} /></button>
  </header>

  <div class="hc-docpanel-body">
    {#if resolved.missing && !resolved.content}
      <div class="hc-docpanel-empty">{resolved.missing}</div>
    {:else if showPreview}
      <div class="hc-docpanel-md hc-ai-body"><div class="chat-markdown">{@html renderMarkdown(resolved.content)}</div></div>
    {:else}
      <div
        class="hc-docpanel-code"
        use:monacoView={{ content: resolved.content, original: resolved.original, language: languageForFile(resolved.path), follow: resolved.status === "writing" }}
      ></div>
    {/if}
  </div>

  {#if resolved.status === "pending" && doc.kind === "proposal"}
    <footer class="hc-docpanel-foot">
      <span class="hc-muted">Nothing is saved until you accept.</span>
      <button type="button" class="hc-btn sm" onclick={reject}>Reject</button>
      <button type="button" class="hc-btn primary sm" onclick={accept}>Accept change</button>
    </footer>
  {/if}
</aside>
