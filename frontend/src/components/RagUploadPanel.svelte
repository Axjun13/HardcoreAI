<script lang="ts">
  import { workspaceStore, actions } from "../store";
  import { api } from "../api";
  import ProjectMemoryPanel from "./ProjectMemoryPanel.svelte";
  import { 
    Upload, 
    FileText, 
    Globe,
    Trash2, 
    Search, 
    Sparkles, 
    BookOpen, 
    HelpCircle,
    Link
  } from "lucide-svelte";

  let filesInput: HTMLInputElement;
  let isDragOver = false;
  let queryText = "";

  function handleDragOver(e: DragEvent) {
    e.preventDefault();
    isDragOver = true;
  }

  function handleDragLeave() {
    isDragOver = false;
  }

  function handleDrop(e: DragEvent) {
    e.preventDefault();
    isDragOver = false;
    
    if (e.dataTransfer?.files && e.dataTransfer.files.length > 0) {
      const files = Array.from(e.dataTransfer.files);
      uploadFiles(files);
    }
  }

  function handleFileSelect(e: Event) {
    const target = e.target as HTMLInputElement;
    if (target.files && target.files.length > 0) {
      const files = Array.from(target.files);
      uploadFiles(files);
    }
  }

  function uploadFiles(files: File[]) {
    files.forEach(file => {
      actions.uploadDocument(file);
    });
  }

  function triggerSearch() {
    actions.searchRag(queryText);
  }

  function handleKeyPress(e: KeyboardEvent) {
    if (e.key === "Enter") {
      triggerSearch();
    }
  }

  let urlInput = "";

  function handleIngestUrl() {
    const trimmed = urlInput.trim();
    if (!trimmed) return;
    urlInput = "";
    actions.ingestUrl(trimmed);
  }

  function handleUrlKeyPress(e: KeyboardEvent) {
    if (e.key === "Enter") handleIngestUrl();
  }

  async function deleteDoc(name: string) {
    if (!confirm(`Delete "${name}" from this project's knowledge base?`)) return;
    await actions.deleteRagDocument(name, "project");
  }

  async function deleteLibraryDoc(name: string) {
    if (!confirm(`Delete "${name}" from your library? Every project that searches your library loses it.`)) return;
    await actions.deleteRagDocument(name, "library");
  }

  let packBusy = "";
  let packError = "";

  async function installPack(id: string) {
    packBusy = id;
    packError = "";
    try {
      await actions.installRagPack(id);
    } catch (e) {
      packError = e instanceof Error ? e.message : String(e);
    } finally {
      packBusy = "";
    }
  }

  // Web search & ingest: search, then fetch and index the top pages.
  let webQuery = "";
  let webBusy = false;
  let webMessage = "";
  let webResults: { title: string; url: string; snippet?: string; error?: string }[] = [];

  async function handleWebSearch() {
    const q = webQuery.trim();
    if (!q || webBusy) return;
    webBusy = true;
    webMessage = "";
    webResults = [];
    try {
      const res = await api.scrapeSearch(q, 3);
      webResults = (res.search_results || []).filter((r: any) => r.url || r.error);
      const failed = webResults.find((r) => r.error);
      const queued = (res.background_urls || []).length;
      if (!res.ingested?.length) {
        webMessage = failed?.error ? `Web search failed: ${failed.error}` : "No pages found for that search.";
      } else {
        webMessage = `Indexed 1 page now${queued ? `; ${queued} more are being indexed in the background` : ""}.`;
      }
      await actions.fetchRagDocuments();
      // Background pages land a few seconds later.
      if (queued) setTimeout(() => actions.fetchRagDocuments(), 8000);
    } catch (e: any) {
      webMessage = e?.message || "Web search failed.";
    } finally {
      webBusy = false;
    }
  }
</script>

<div class="rag-container">
  
  <!-- Left Side: File Drop & Vector Index Stepper -->
  <div class="rag-upload-col">
    <div class="rag-section-title">
      <Upload size={13} style="color: var(--accent-violet);" />
      <span>RAG DOCUMENT INGESTION ZONE</span>
    </div>

    <!-- Drag & Drop Zone -->
    <!-- svelte-ignore a11y-click-events-have-key-events -->
    <!-- svelte-ignore a11y-no-static-element-interactions -->
    <div 
      class="drag-drop-zone {isDragOver ? 'drag-over' : ''} {$workspaceStore.ragUploadProgress ? 'disabled' : ''}"
      ondragover={handleDragOver}
      ondragleave={handleDragLeave}
      ondrop={handleDrop}
      onclick={() => !$workspaceStore.ragUploadProgress && filesInput.click()}
    >
      <input 
        type="file" 
        bind:this={filesInput} 
        onchange={handleFileSelect} 
        style="display: none;" 
        multiple
        accept=".pdf,.txt,.c,.h,.cpp,.json"
      />
      <div class="drop-icon-circle">
        <Upload size={22} style="color: var(--accent-violet);" />
      </div>
      <h3>Drag & drop hardware reference docs here</h3>
      <p>Supports STM32 Datasheets, PDF reference manuals, C registers libraries (Max 50MB)</p>
      <button class="select-files-btn" disabled={!!$workspaceStore.ragUploadProgress}>Select File</button>
    </div>

    <!-- URL Ingestion Row -->
    <div class="url-ingest-row">
      <div class="url-ingest-box">
        <Link size={12} style="color: var(--accent-cyan); flex-shrink: 0;" />
        <input
          type="url"
          class="url-ingest-input"
          placeholder="Paste a URL to fetch & ingest (e.g. https://www.st.com/...)"
          bind:value={urlInput}
          onkeypress={handleUrlKeyPress}
          disabled={!!$workspaceStore.ragUploadProgress}
        />
        <button
          class="url-ingest-btn"
          onclick={handleIngestUrl}
          disabled={!!$workspaceStore.ragUploadProgress || !urlInput.trim()}
        >
          Fetch & Ingest
        </button>
      </div>
    </div>

    <!-- Dynamic Ingesting Progress Tracker -->
    {#if $workspaceStore.ragUploadProgress}
      <div class="indexing-progress-card">
        <div class="spinner-group">
          <div class="pulse-ring"></div>
          <span class="status-indicator-dot"></span>
        </div>
        <div class="progress-details">
          <h4>INGESTION ENGINE ACTIVE</h4>
          <p>{$workspaceStore.ragUploadProgress}</p>
        </div>
      </div>
    {/if}

    <div class="rag-section-title" style="margin-top: 14px;">
      <BookOpen size={13} style="color: var(--accent-cyan);" />
      <span>ACTIVE CONTEXT KNOWLEDGE REGISTRY</span>
    </div>

    <!-- Active Document List -->
    <div class="rag-doc-list">
      {#each $workspaceStore.ragDocuments as doc}
        <div class="doc-card">
          <div class="doc-icon-cell">
            {#if doc.source === "web"}
              <Globe size={16} style="color: var(--accent-cyan);" />
            {:else}
              <FileText size={16} style="color: var(--accent-violet);" />
            {/if}
          </div>
          <div class="doc-info-cell">
            <span class="doc-name" title={doc.url || doc.name}>{doc.name}</span>
            <div class="doc-meta">
              <span>{doc.size}</span>
              <span class="dot-separator">•</span>
              {#if doc.status === "Ready in Database"}
                <span>{doc.chunks > 0 ? `${doc.chunks.toLocaleString()} chunks` : "Indexed"}</span>
              {:else if doc.status === "Failed" || doc.status === "No text"}
                <span class="doc-error" title={doc.error || ""}>{doc.error || "Could not be indexed"}</span>
              {:else}
                <span>{doc.status === "Uploading..." ? "Uploading…" : "Indexing, usually under a minute…"}</span>
              {/if}
              {#if doc.tokens > 0}
                <span class="dot-separator">•</span>
                <span style="color: var(--accent-cyan);">{doc.tokens.toLocaleString()} tokens</span>
              {/if}
              {#if doc.source === "web"}
                <span class="dot-separator">•</span>
                {#if doc.trustTier === "vendor"}
                  <span class="web-source-badge" title="From the chip vendor's website">🌐 Vendor doc</span>
                {:else}
                  <span class="web-source-badge" title="Unofficial web page: ranked below vendor documents">🌐 Web (unofficial)</span>
                {/if}
              {/if}
            </div>
          </div>
          <div class="doc-status-cell">
            {#if doc.status === "Ready in Database"}
              <span class="status-badge ready">Ready</span>
            {:else if doc.status === "Failed"}
              <span class="status-badge failed" title={doc.error || ""}>Failed</span>
            {:else if doc.status === "No text"}
              <span class="status-badge failed" title={doc.error || ""}>No text</span>
            {:else}
              <span class="status-badge processing">{doc.status === "Uploading..." ? "Uploading" : "Indexing"}</span>
            {/if}
          </div>
          <button 
            class="delete-doc-btn" 
            onclick={() => deleteDoc(doc.name)}
            title="Remove document from AI workspace context"
          >
            <Trash2 size={12} />
          </button>
        </div>
      {/each}
    </div>

    {#if $workspaceStore.ragPacks.installed.length > 0 || $workspaceStore.ragPacks.available.length > 0}
      <div class="rag-section-title" style="margin-top: 14px;">
        <BookOpen size={13} style="color: var(--accent-cyan);" />
        <span>KNOWLEDGE PACKS</span>
      </div>
      <p class="library-note">
        {#if $workspaceStore.ragPacks.mode === "auto"}
          Vendor documents prepared for each MCU family. This project uses the packs for
          {$workspaceStore.ragPacks.family || "its board's family (board family unknown, so none)"}.
        {:else}
          This project uses the packs ticked below.
          <button class="link-button" onclick={() => actions.useAutomaticRagPacks()}>Use the packs for this board instead</button>
        {/if}
      </p>
      {#each $workspaceStore.ragPacks.installed as pack}
        <label class="library-toggle" title={pack.compatible ? "" : "Built for another embedding model, so it can't be searched"}>
          <input
            type="checkbox"
            checked={pack.active}
            disabled={!pack.compatible}
            onchange={(e) => actions.toggleRagPack(pack.id, (e.currentTarget as HTMLInputElement).checked)}
          />
          <span>{pack.title} <span class="pack-meta">v{pack.version} · {pack.families.join(", ")} · {pack.documents ?? 0} docs</span></span>
        </label>
      {/each}
      {#each $workspaceStore.ragPacks.available as pack}
        <div class="library-toggle">
          <span>{pack.title} <span class="pack-meta">v{pack.version} · {pack.families.join(", ")}{pack.size_mb ? ` · ${pack.size_mb} MB` : ""}</span></span>
          <button class="link-button" disabled={packBusy !== ""} onclick={() => installPack(pack.id)}>
            {packBusy === pack.id ? "Installing…" : "Install"}
          </button>
        </div>
      {/each}
      {#if packError}<p class="library-note" style="color: var(--accent-danger, #e5534b);">{packError}</p>{/if}
    {/if}

    {#if $workspaceStore.ragLibraryDocuments.length > 0}
      <div class="rag-section-title" style="margin-top: 14px;">
        <BookOpen size={13} style="color: var(--accent-violet);" />
        <span>MY LIBRARY ({$workspaceStore.ragLibraryDocuments.length})</span>
      </div>
      <label class="library-toggle">
        <input
          type="checkbox"
          checked={$workspaceStore.ragIncludeLibrary}
          onchange={(e) => actions.setRagIncludeLibrary((e.currentTarget as HTMLInputElement).checked)}
        />
        <span>Search my library in this project</span>
      </label>
      <p class="library-note">
        Documents you added before each project had its own knowledge base. They are shared by all your
        projects and are searched here only when this box is ticked.
      </p>
      <div class="rag-doc-list">
        {#each $workspaceStore.ragLibraryDocuments as doc}
          <div class="doc-card">
            <div class="doc-icon-cell">
              {#if doc.source === "web"}
                <Globe size={16} style="color: var(--accent-cyan);" />
              {:else}
                <FileText size={16} style="color: var(--accent-violet);" />
              {/if}
            </div>
            <div class="doc-info-cell">
              <span class="doc-name" title={doc.url || doc.name}>{doc.name}</span>
              <div class="doc-meta">
                <span>{doc.size}</span>
                {#if doc.source === "web"}
                  <span class="dot-separator">•</span>
                  <span class="web-source-badge">🌐 Web</span>
                {/if}
              </div>
            </div>
            <div class="doc-status-cell">
              <span class="status-badge ready">Library</span>
            </div>
            <button
              class="delete-doc-btn"
              onclick={() => deleteLibraryDoc(doc.name)}
              title="Delete document from your library"
            >
              <Trash2 size={12} />
            </button>
          </div>
        {/each}
      </div>
    {/if}

    <ProjectMemoryPanel />
  </div>

  <!-- Right Side: Semantic Snippet Search + Web Search Placeholder -->
  <div class="rag-search-col">
    <div class="rag-section-title">
      <Search size={13} style="color: var(--accent-success);" />
      <span>SEMANTIC RETRIEVAL TESTER</span>
    </div>

    <p class="search-desc-txt">
      Conduct dense vector matches against your uploaded hardware knowledge databases. Test if the AI extracts exact memory maps or pin functions.
    </p>

    <!-- Search Input Bar -->
    <div class="semantic-search-box">
      <Search size={13} class="search-ico" />
      <input 
        type="text" 
        placeholder="Type semantic query... (e.g. USART2 pin configurations)" 
        bind:value={queryText}
        onkeypress={handleKeyPress}
        class="semantic-input"
      />
      <button class="search-action-btn" onclick={triggerSearch}>Retrieve</button>
    </div>

    <!-- Match Results Container -->
    <div class="semantic-results-panel">
      {#if $workspaceStore.semanticResults.length === 0}
        <div class="search-placeholder-view">
          <HelpCircle size={28} style="color: var(--text-dark); stroke-width: 1.5;" />
          <p>No active semantic search results.</p>
          <span>Enter a query above to extract hardware specification chunks.</span>
        </div>
      {:else}
        <div class="results-header-info">
          <span>Found {$workspaceStore.semanticResults.length} high-probability specifications matching query</span>
        </div>
        
        <div class="results-scroller">
          {#each $workspaceStore.semanticResults as res}
            <div class="result-chunk-card">
              <div class="chunk-header">
                <span class="chunk-filename">{res.file}</span>
                <span class="chunk-score">Relevance: {(res.score * 100).toFixed(0)}%</span>
              </div>
              <div class="chunk-body">
                "{res.match}"
              </div>
              <div class="chunk-footer">
                <Sparkles size={10} style="color: var(--accent-cyan);" />
                <span>Indexed inside vector store memory</span>
              </div>
            </div>
          {/each}
        </div>
      {/if}
    </div>

    <!-- Web Search & Ingest -->
    <div class="web-search-placeholder">
      <div class="rag-section-title" style="margin-bottom: 8px;">
        <Globe size={13} style="color: var(--accent-violet);" />
        <span>WEB SEARCH & INGEST</span>
      </div>
      <form class="url-ingest-box" onsubmit={(e) => { e.preventDefault(); handleWebSearch(); }}>
        <Search size={12} style="color: var(--accent-cyan); flex-shrink: 0;" />
        <input
          class="url-ingest-input"
          placeholder="Search the web, e.g. BME280 datasheet I2C address"
          bind:value={webQuery}
          disabled={webBusy}
        />
        <button type="submit" class="url-ingest-btn" disabled={webBusy || !webQuery.trim()}>
          {webBusy ? "Searching…" : "Search & Ingest"}
        </button>
      </form>
      {#if webMessage}<p class="web-search-msg">{webMessage}</p>{/if}
      {#each webResults.filter((r) => r.url) as r}
        <a class="web-search-result" href={r.url} target="_blank" rel="noreferrer noopener" title={r.snippet || r.url}>{r.title || r.url}</a>
      {/each}
    </div>
  </div>
</div>

<style>
  .rag-container {
    display: flex;
    flex-direction: column;
    gap: 16px;
    height: 100%;
    width: 100%;
    background: #09090D;
    color: var(--text-light);
    font-family: var(--font-sans);
    box-sizing: border-box;
    overflow-y: auto;
    padding: 8px;
  }

  .rag-upload-col {
    flex: 1.1;
    display: flex;
    flex-direction: column;
    gap: 10px;
    background: #0E0E14;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    padding: 12px;
    box-sizing: border-box;
  }

  .rag-search-col {
    flex: 1;
    display: flex;
    flex-direction: column;
    gap: 10px;
    background: #0E0E14;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    padding: 12px;
    box-sizing: border-box;
  }

  .rag-section-title {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 0.7rem;
    font-weight: 700;
    color: var(--text-muted);
    letter-spacing: 0.8px;
    text-transform: uppercase;
    border-bottom: 1px solid var(--border-color);
    padding-bottom: 4px;
  }

  .drag-drop-zone {
    border: 2px dashed var(--border-color);
    border-radius: var(--radius-md);
    background: #0B0B0F;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    padding: 24px 16px;
    text-align: center;
    cursor: pointer;
    transition: all 0.22s ease;
  }

  .drag-drop-zone:hover:not(.disabled) {
    border-color: var(--accent-violet);
    background: rgba(139, 92, 246, 0.02);
  }

  .drag-drop-zone.drag-over {
    border-color: var(--accent-cyan);
    background: rgba(6, 182, 212, 0.05);
  }

  .drag-drop-zone.disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }

  .drop-icon-circle {
    width: 44px;
    height: 44px;
    border-radius: 50%;
    background: #151522;
    display: flex;
    align-items: center;
    justify-content: center;
    margin-bottom: 10px;
  }

  .drag-drop-zone h3 {
    margin: 0 0 6px 0;
    font-size: 0.82rem;
    color: var(--text-bright);
    font-weight: 600;
  }

  .drag-drop-zone p {
    margin: 0 0 12px 0;
    font-size: 0.65rem;
    color: var(--text-dark);
    max-width: 280px;
    line-height: 1.3;
  }

  .select-files-btn {
    background: #14141E;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    color: var(--text-light);
    font-size: 0.72rem;
    font-weight: 500;
    padding: 4px 14px;
    cursor: pointer;
  }

  .select-files-btn:hover:not(:disabled) {
    background: #1D1D2C;
    border-color: var(--accent-violet);
  }

  .indexing-progress-card {
    display: flex;
    align-items: center;
    gap: 12px;
    background: rgba(139, 92, 246, 0.05);
    border: 1px dashed var(--accent-violet);
    border-radius: var(--radius-sm);
    padding: 8px 12px;
  }

  .spinner-group {
    position: relative;
    width: 14px;
    height: 14px;
    display: flex;
    align-items: center;
    justify-content: center;
  }

  .status-indicator-dot {
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: var(--accent-violet);
    z-index: 2;
  }

  .pulse-ring {
    position: absolute;
    width: 14px;
    height: 14px;
    border-radius: 50%;
    border: 1.5px solid var(--accent-violet);
    animation: ringPulse 1.5s infinite linear;
    z-index: 1;
  }

  @keyframes ringPulse {
    from {
      transform: scale(0.6);
      opacity: 1;
    }
    to {
      transform: scale(1.6);
      opacity: 0;
    }
  }

  .progress-details h4 {
    margin: 0 0 2px 0;
    font-size: 0.68rem;
    font-weight: 700;
    color: var(--accent-violet-hover);
    letter-spacing: 0.4px;
  }

  .progress-details p {
    margin: 0;
    font-size: 0.65rem;
    color: var(--text-light);
  }

  .library-toggle {
    display: flex;
    align-items: center;
    gap: 8px;
    margin: 6px 0 4px;
    font-size: 12px;
    color: var(--text-primary, inherit);
    cursor: pointer;
  }

  .pack-meta {
    opacity: 0.6;
    font-size: 11px;
  }

  .link-button {
    background: none;
    border: none;
    padding: 0;
    color: var(--accent-cyan);
    font-size: 11px;
    cursor: pointer;
    text-decoration: underline;
  }

  .link-button:disabled {
    opacity: 0.5;
    cursor: default;
  }

  .library-note {
    margin: 0 0 8px;
    font-size: 11px;
    line-height: 1.4;
    opacity: 0.7;
  }

  .rag-doc-list {
    flex-grow: 1;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }

  .doc-card {
    display: flex;
    align-items: center;
    background: #111116;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    padding: 6px 10px;
    gap: 10px;
  }

  .doc-icon-cell {
    display: flex;
    align-items: center;
  }

  .doc-info-cell {
    flex-grow: 1;
    display: flex;
    flex-direction: column;
    min-width: 0;
  }

  .doc-name {
    font-size: 0.72rem;
    font-weight: 600;
    color: var(--text-bright);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .doc-meta {
    display: flex;
    align-items: center;
    gap: 4px;
    font-size: 0.6rem;
    color: var(--text-dark);
  }

  .dot-separator {
    color: var(--border-color);
  }

  .doc-status-cell {
    display: flex;
    align-items: center;
  }

  .status-badge {
    font-size: 0.58rem;
    font-weight: 600;
    padding: 2px 6px;
    border-radius: 10px;
  }

  .status-badge.ready {
    background: var(--hc-accent-soft);
    color: var(--hc-accent);
    border: 1px solid color-mix(in srgb, var(--hc-accent) 30%, transparent);
  }

  .status-badge.failed {
    background: rgba(239, 68, 68, 0.08);
    color: var(--hc-red, #ef4444);
    border: 1px solid rgba(239, 68, 68, 0.25);
  }

  .doc-error {
    color: var(--hc-red, #ef4444);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    max-width: 360px;
  }

  .status-badge.processing {
    background: rgba(245, 158, 11, 0.08);
    color: #F59E0B;
    border: 1px solid rgba(245, 158, 11, 0.2);
  }

  .delete-doc-btn {
    background: none;
    border: none;
    color: var(--text-dark);
    cursor: pointer;
    padding: 4px;
    display: flex;
    align-items: center;
    justify-content: center;
  }

  .delete-doc-btn:hover {
    color: var(--accent-error);
  }

  .search-desc-txt {
    font-size: 0.7rem;
    color: var(--text-muted);
    line-height: 1.35;
    margin: 0 0 4px 0;
  }

  .semantic-search-box {
    display: flex;
    align-items: center;
    background: #08080C;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    padding: 4px 8px;
    gap: 8px;
  }

  .semantic-input {
    background: none;
    border: none;
    color: var(--text-bright);
    font-family: var(--font-sans);
    font-size: 0.72rem;
    flex-grow: 1;
    min-width: 0;
    outline: none;
  }

  .search-action-btn {
    background: var(--accent-violet);
    border: none;
    border-radius: var(--radius-sm);
    color: white;
    font-size: 0.68rem;
    font-weight: 500;
    padding: 3px 10px;
    cursor: pointer;
  }

  .search-action-btn:hover {
    background: var(--accent-violet-hover);
  }

  .semantic-results-panel {
    flex-grow: 1;
    background: #08080C;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    padding: 10px;
    box-sizing: border-box;
    display: flex;
    flex-direction: column;
    min-height: 0;
  }

  .search-placeholder-view {
    margin: auto;
    display: flex;
    flex-direction: column;
    align-items: center;
    text-align: center;
    gap: 8px;
    max-width: 220px;
  }

  .search-placeholder-view p {
    margin: 0;
    font-size: 0.72rem;
    font-weight: 600;
    color: var(--text-muted);
  }

  .search-placeholder-view span {
    font-size: 0.65rem;
    color: var(--text-dark);
    line-height: 1.3;
  }

  .results-header-info {
    font-size: 0.65rem;
    font-weight: 600;
    color: var(--text-muted);
    border-bottom: 1px solid #1A1A26;
    padding-bottom: 6px;
    margin-bottom: 8px;
  }

  .results-scroller {
    flex-grow: 1;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }

  .result-chunk-card {
    background: #111116;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    padding: 8px;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }

  .chunk-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 0.62rem;
    font-weight: 600;
  }

  .chunk-filename {
    color: var(--accent-violet-hover);
  }

  .chunk-score {
    color: var(--accent-success);
    background: rgba(16, 185, 129, 0.05);
    padding: 1px 4px;
    border-radius: 3px;
  }

  .chunk-body {
    font-size: 0.68rem;
    color: var(--text-light);
    line-height: 1.35;
    font-family: var(--font-mono);
    background: #08080C;
    border-radius: var(--radius-sm);
    padding: 6px;
  }

  .chunk-footer {
    display: flex;
    align-items: center;
    gap: 4px;
    font-size: 0.58rem;
    color: var(--text-dark);
  }

  /* -- URL Ingestion Row ------------------------------------------------- */

  .url-ingest-row {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }

  .url-ingest-box {
    display: flex;
    align-items: center;
    gap: 8px;
    background: #08080C;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    padding: 4px 8px;
    transition: border-color 0.2s ease;
  }

  .url-ingest-box:focus-within {
    border-color: var(--accent-cyan);
  }

  .url-ingest-input {
    background: none;
    border: none;
    color: var(--text-bright);
    font-family: var(--font-sans);
    font-size: 0.7rem;
    flex-grow: 1;
    min-width: 0;
    outline: none;
  }

  .url-ingest-input::placeholder {
    color: var(--text-dark);
    font-size: 0.68rem;
  }

  .url-ingest-btn {
    background: rgba(6, 182, 212, 0.1);
    border: 1px solid rgba(6, 182, 212, 0.25);
    border-radius: var(--radius-sm);
    color: var(--accent-cyan);
    font-size: 0.68rem;
    font-weight: 500;
    padding: 3px 10px;
    cursor: pointer;
    white-space: nowrap;
    transition: background 0.2s ease, border-color 0.2s ease;
  }

  .url-ingest-btn:hover:not(:disabled) {
    background: rgba(6, 182, 212, 0.18);
    border-color: var(--accent-cyan);
  }

  .url-ingest-btn:disabled {
    opacity: 0.4;
    cursor: not-allowed;
  }

  /* -- Web source badge -------------------------------------------------- */

  .web-source-badge {
    color: var(--accent-cyan);
    font-size: 0.58rem;
    font-weight: 600;
  }

  /* -- Web Search Placeholder -------------------------------------------- */

  .web-search-placeholder {
    margin-top: auto;
    padding-top: 10px;
    border-top: 1px solid var(--border-color);
  }

  .web-search-msg {
    margin: 6px 0 2px;
    font-size: 0.65rem;
    color: var(--text-muted);
  }

  .web-search-result {
    display: block;
    font-size: 0.65rem;
    color: var(--accent-cyan);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    padding: 2px 0;
  }





</style>
