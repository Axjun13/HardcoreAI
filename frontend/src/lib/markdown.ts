// Markdown + diff helpers shared by the chat, copilot and editor views.
// Moved verbatim (behaviour-preserving) out of the former monolithic App.svelte.

export function escapeHtml(value: string) {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function renderInlineMarkdown(value: string) {
  // Code spans are set aside first so nothing inside them is formatted.
  const codes: string[] = [];
  const text = escapeHtml(value).replace(/`([^`]+)`/g, (_m, code) => {
    codes.push(code);
    return `\u0000${codes.length - 1}\u0000`;
  });
  return text
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    // Underscores only count at word edges, so HAL_UART_Init and
    // USART1_REMAP stay intact (as in CommonMark).
    .replace(/(^|[^\w])__([^_\n]+)__(?!\w)/g, "$1<strong>$2</strong>")
    .replace(/\*([^*\n]+)\*/g, "<em>$1</em>")
    .replace(/(^|[^\w])_([^_\n]+)_(?!\w)/g, "$1<em>$2</em>")
    .replace(/\u0000(\d+)\u0000/g, (_m, i) => `<code>${codes[Number(i)]}</code>`);
}

export function renderMarkdown(markdown: string) {
  const lines = (markdown || "").replace(/\r\n/g, "\n").split("\n");
  const html: string[] = [];
  let paragraph: string[] = [];
  let listType: "ul" | "ol" | null = null;
  let inCode = false;
  let codeLang = "";
  let codeLines: string[] = [];

  const closeParagraph = () => {
    if (paragraph.length === 0) return;
    html.push(`<p>${paragraph.map(renderInlineMarkdown).join("<br>")}</p>`);
    paragraph = [];
  };
  const closeList = () => {
    if (!listType) return;
    html.push(`</${listType}>`);
    listType = null;
  };
  const openList = (type: "ul" | "ol") => {
    if (listType === type) return;
    closeParagraph();
    closeList();
    html.push(`<${type}>`);
    listType = type;
  };
  const flushCode = () => {
    const lang = codeLang ? `<span>${escapeHtml(codeLang)}</span>` : "";
    html.push(`<pre class="chat-code-block markdown-code">${lang}<code>${escapeHtml(codeLines.join("\n"))}</code></pre>`);
  };

  // GitHub-style tables: a header row, a |---|---| separator, then rows.
  const cells = (row: string) =>
    row.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
  const isSeparator = (row: string | undefined) => !!row && /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(row);

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (!inCode && line.trim().startsWith("|") && isSeparator(lines[i + 1])) {
      closeParagraph();
      closeList();
      const head = cells(line);
      const align = cells(lines[i + 1]).map((c) => (c.startsWith(":") && c.endsWith(":") ? "center" : c.endsWith(":") ? "right" : ""));
      const style = (k: number) => (align[k] ? ` style="text-align:${align[k]}"` : "");
      const rows: string[] = [];
      i += 2;
      while (i < lines.length && lines[i].trim().startsWith("|")) {
        rows.push(`<tr>${cells(lines[i]).map((c, k) => `<td${style(k)}>${renderInlineMarkdown(c)}</td>`).join("")}</tr>`);
        i++;
      }
      i--;
      html.push(
        `<div class="md-table"><table><thead><tr>${head.map((c, k) => `<th${style(k)}>${renderInlineMarkdown(c)}</th>`).join("")}</tr></thead>` +
          `<tbody>${rows.join("")}</tbody></table></div>`,
      );
      continue;
    }
    const fence = line.match(/^```(\w+)?\s*$/);
    if (fence) {
      if (inCode) {
        flushCode();
        inCode = false;
        codeLang = "";
        codeLines = [];
      } else {
        closeParagraph();
        closeList();
        inCode = true;
        codeLang = fence[1] || "";
      }
      continue;
    }
    if (inCode) {
      codeLines.push(line);
      continue;
    }
    if (!line.trim()) {
      closeParagraph();
      closeList();
      continue;
    }
    const heading = line.match(/^(#{1,3})\s+(.+)$/);
    if (heading) {
      closeParagraph();
      closeList();
      const level = heading[1].length + 2;
      html.push(`<h${level}>${renderInlineMarkdown(heading[2])}</h${level}>`);
      continue;
    }
    const bullet = line.match(/^\s*[-*]\s+(.+)$/);
    if (bullet) {
      openList("ul");
      html.push(`<li>${renderInlineMarkdown(bullet[1])}</li>`);
      continue;
    }
    const numbered = line.match(/^\s*\d+\.\s+(.+)$/);
    if (numbered) {
      openList("ol");
      html.push(`<li>${renderInlineMarkdown(numbered[1])}</li>`);
      continue;
    }
    closeList();
    paragraph.push(line);
  }
  if (inCode) flushCode();
  closeParagraph();
  closeList();
  return html.join("");
}

export type DiffLine = { text: string; type: string };

/** Parse the "=== Unified Diff ===" block that agent tool results carry. */
export function parseDiff(resultText: string): DiffLine[] {
  const idx = resultText.indexOf("=== Unified Diff ===");
  if (idx === -1) return [];
  let diffContent = resultText.substring(idx + "=== Unified Diff ===".length).trim();
  if (diffContent.endsWith("============")) {
    diffContent = diffContent.substring(0, diffContent.length - "============".length).trim();
  }
  return diffContent.split("\n").map((line) => {
    let type = "normal";
    if (line.startsWith("+") && !line.startsWith("+++")) type = "add";
    else if (line.startsWith("-") && !line.startsWith("---")) type = "del";
    else if (line.startsWith("@@")) type = "meta";
    else if (line.startsWith("+++") || line.startsWith("---")) type = "file";
    return { text: line, type };
  });
}

/** Line-level LCS diff between old and proposed content. */
export function computeProposalDiff(oldText: string, newText: string): DiffLine[] {
  const a = (oldText || "").split("\n");
  const b = (newText || "").split("\n");
  const n = a.length;
  const m = b.length;
  // Guard against pathological sizes: fall back to a plain replace view.
  if (n * m > 4_000_000) {
    return [...a.map((t) => ({ text: "- " + t, type: "del" })), ...b.map((t) => ({ text: "+ " + t, type: "add" }))];
  }
  const lcs: number[][] = Array.from({ length: n + 1 }, () => new Array(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i--)
    for (let j = m - 1; j >= 0; j--)
      lcs[i][j] = a[i] === b[j] ? lcs[i + 1][j + 1] + 1 : Math.max(lcs[i + 1][j], lcs[i][j + 1]);
  const out: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) {
      out.push({ text: "  " + a[i], type: "normal" });
      i++;
      j++;
    } else if (lcs[i + 1][j] >= lcs[i][j + 1]) {
      out.push({ text: "- " + a[i], type: "del" });
      i++;
    } else {
      out.push({ text: "+ " + b[j], type: "add" });
      j++;
    }
  }
  while (i < n) out.push({ text: "- " + a[i++], type: "del" });
  while (j < m) out.push({ text: "+ " + b[j++], type: "add" });
  return out;
}

export function diffStats(oldText: string, newText: string) {
  let add = 0;
  let del = 0;
  for (const l of computeProposalDiff(oldText, newText)) {
    if (l.type === "add") add++;
    else if (l.type === "del") del++;
  }
  return { add, del };
}

export function languageForFile(path: string): string {
  if (path.endsWith(".c") || path.endsWith(".h") || path.endsWith(".cpp") || path.endsWith(".hpp") || path.endsWith(".ino")) return "c";
  if (path.endsWith(".md")) return "markdown";
  if (path.endsWith(".json")) return "json";
  if (path.endsWith(".ini")) return "ini";
  if (path.endsWith(".py")) return "python";
  return "plaintext";
}
