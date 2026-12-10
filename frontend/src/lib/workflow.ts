// Pure derivations that turn real workspace state (RAG documents, research
// state, agent messages, build/flash outcomes) into the chat workflow view.
// Nothing here fabricates data: every value is computed from backend-sourced
// state, and anything unknown is reported as unknown.

import type { BuildOutcome, FlashOutcome } from "../store";

export type DocKind = "schematic" | "bom" | "datasheet";

export type ClassifiedDoc = {
  name: string;
  size: string;
  status: string;
  kind: DocKind;
  source?: string;
  url?: string;
};

const SCHEMATIC_RE = /(schem|\bsch\b|_sch|\.sch$|kicad|netlist)/i;
const BOM_RE = /(\bbom\b|_bom|bom_|bill[\s_-]*of[\s_-]*materials)/i;

export function classifyDocument(name: string): DocKind {
  if (SCHEMATIC_RE.test(name)) return "schematic";
  if (BOM_RE.test(name)) return "bom";
  return "datasheet";
}

export function classifyDocuments(docs: any[]): ClassifiedDoc[] {
  return (docs || []).map((doc) => ({
    name: doc.name,
    size: doc.size,
    status: doc.status,
    source: doc.source,
    url: doc.url,
    kind: classifyDocument(doc.name || ""),
  }));
}

export function isDocReady(doc: { status: string }) {
  return doc.status === "Ready in Database";
}

// ── Research (component verification) ─────────────────────────────────────

export type ComponentRow = {
  ref: string;
  id: string;
  name: string;
  drives: string;
  source: { label: string; url: string | null } | null;
  verified: boolean;
  needsUpload: boolean;
  warnings: string[];
  pinCount: number;
};

function hostLabel(url: string) {
  try {
    const u = new URL(url);
    const file = u.pathname.split("/").filter(Boolean).pop() || "";
    return file ? `${u.hostname.replace(/^www\./, "")} · ${decodeURIComponent(file).slice(0, 28)}` : u.hostname.replace(/^www\./, "");
  } catch {
    return url.slice(0, 36);
  }
}

export function componentRows(research: any): ComponentRow[] {
  const verifications: any[] = Array.isArray(research?.component_verifications)
    ? research.component_verifications
    : [];
  if (verifications.length) {
    return verifications.map((v, index) => {
      const protocols: string[] = Array.isArray(v.protocols) ? v.protocols : [];
      const voltage = v.operating_voltage && v.operating_voltage !== "Unresolved" ? v.operating_voltage : "";
      const drives = [protocols.join(", "), voltage, v.pin_count ? `${v.pin_count} pins` : ""]
        .filter(Boolean)
        .join(" · ");
      const url: string | null = v.datasheet_url || (Array.isArray(v.source_urls) ? v.source_urls[0]?.url || v.source_urls[0] : null) || null;
      return {
        ref: `U${index + 1}`,
        id: String(v.component_id ?? index),
        name: String(v.name ?? "Unnamed part"),
        drives: drives || "Interface not resolved",
        source: url && typeof url === "string" ? { label: hostLabel(url), url } : null,
        verified: !!v.verified,
        needsUpload: !!v.needs_upload,
        warnings: Array.isArray(v.warnings) ? v.warnings.map(String) : [],
        pinCount: Number(v.pin_count) || 0,
      };
    });
  }
  // Before verification has run, fall back to the selected components so the
  // user can still see what the research picked (marked as not yet verified).
  const selected: any[] = Array.isArray(research?.selected_components) ? research.selected_components : [];
  return selected.map((c, index) => ({
    ref: `U${index + 1}`,
    id: String(c.id ?? index),
    name: String(c.name ?? "Unnamed part"),
    drives: [Array.isArray(c.protocols) ? c.protocols.join(", ") : "", c.category || ""].filter(Boolean).join(" · ") || c.description || "—",
    source: c.datasheet_url ? { label: hostLabel(c.datasheet_url), url: c.datasheet_url } : null,
    verified: false,
    needsUpload: false,
    warnings: [],
    pinCount: Array.isArray(c.pins) ? c.pins.length : 0,
  }));
}

export const RESEARCH_STAGES = [
  "ideation",
  "idea_confirmation",
  "component_selection",
  "verification",
  "final_review",
  "act",
] as const;

export function researchStageIndex(stage: string | undefined | null) {
  const i = RESEARCH_STAGES.indexOf((stage || "ideation") as any);
  return i < 0 ? 0 : i;
}

export const RESEARCH_STAGE_LABEL: Record<string, string> = {
  ideation: "Describing the idea",
  idea_confirmation: "Confirming the idea",
  component_selection: "Choosing parts",
  verification: "Verifying parts against datasheets",
  final_review: "Final review",
  act: "Approved — firmware stage",
};

// ── Generated files (from agent proposals / code steps) ───────────────────

export type GeneratedFile = {
  path: string;
  lines: number | null;
  state: "writing" | "pending" | "applied" | "rejected" | "written" | "deleted";
  msgId: string;
};

function countLines(text: string | undefined) {
  if (!text) return 0;
  return text.split("\n").length;
}

/** Every file the agent has touched in this chat, with its latest state.
 *
 * Counting only the newest message made "0 of 1 written" appear right after
 * the user applied four files, because a later reply re-proposed one of them.
 * The latest proposal for each path wins, across all messages.
 */
export function latestGeneratedFiles(messages: any[]): { files: GeneratedFile[]; streaming: boolean } {
  const byPath = new Map<string, GeneratedFile>();
  let lastAi: any = null;
  for (const m of messages || []) {
    if (m.sender !== "ai") continue;
    lastAi = m;
    for (const step of m.steps || []) {
      if (step.kind === "code" && step.path) {
        byPath.set(step.path, { path: step.path, lines: countLines(step.code), state: "written", msgId: m.id });
      } else if (step.kind === "proposal" && step.path) {
        const decision = step.decision || "pending";
        byPath.set(step.path, {
          path: step.path,
          lines: step.deleted ? null : countLines(step.code),
          state: step.deleted ? "deleted" : decision === "allowed" ? "applied" : decision === "rejected" ? "rejected" : "pending",
          msgId: m.id,
        });
      }
    }
  }
  const files = [...byPath.values()];
  const streaming = !!lastAi?.streaming;
  if (streaming) {
    const last = [...files].reverse().find((f) => f.msgId === lastAi.id);
    if (last && last.state === "written") last.state = "writing";
  }
  return { files, streaming };
}

// ── Build metrics (parsed from real PlatformIO output) ────────────────────

export type MemoryUse = { used: number; total: number; percent: number };

export type BuildMetrics = {
  flash: MemoryUse | null;
  ram: MemoryUse | null;
  errors: number;
  warnings: number;
};

const MEM_RE = /^(RAM|Flash):\s*\[[^\]]*\]\s*([\d.]+)%\s*\(used\s+(\d+)\s+bytes\s+from\s+(\d+)\s+bytes\)/i;

export function parseBuildMetrics(log: string[]): BuildMetrics {
  let flash: MemoryUse | null = null;
  let ram: MemoryUse | null = null;
  let errors = 0;
  let warnings = 0;
  for (const raw of log || []) {
    const line = raw.trim();
    const mem = line.match(MEM_RE);
    if (mem) {
      const entry = { percent: Number(mem[2]), used: Number(mem[3]), total: Number(mem[4]) };
      if (mem[1].toLowerCase() === "ram") ram = entry;
      else flash = entry;
      continue;
    }
    if (/:\d+:\d+:\s+(fatal )?error:/i.test(line) || /\berror:\s/i.test(line) && /\.(c|h|cpp|hpp|s|ino):/i.test(line)) errors++;
    else if (/:\d+:\d+:\s+warning:/i.test(line)) warnings++;
  }
  return { flash, ram, errors, warnings };
}

export type Problem = { file: string; line: number; column: number; severity: "error" | "warning"; message: string };

export function parseProblems(log: string[]): Problem[] {
  const out: Problem[] = [];
  const re = /^(.*?\.(?:c|h|cpp|hpp|cc|s|S|ino)):(\d+):(\d+):\s+(fatal error|error|warning):\s+(.*)$/;
  for (const raw of log || []) {
    const m = raw.trim().match(re);
    if (m) {
      out.push({
        file: m[1],
        line: Number(m[2]),
        column: Number(m[3]),
        severity: m[4].includes("error") ? "error" : "warning",
        message: m[5],
      });
    }
  }
  return out;
}

export function formatBytes(n: number) {
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  if (n >= 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${n} B`;
}

// ── Gate model ─────────────────────────────────────────────────────────────

export type StepState = "done" | "active" | "warn" | "todo";
export type GateStep = { label: string; detail: string; state: StepState; upload?: DocKind };

export function inputsGate(opts: {
  docs: ClassifiedDoc[];
  missingDatasheets: string[];
  boardLabel: string | null;
  uploading: boolean;
}): { steps: GateStep[]; progress: number; complete: boolean } {
  const { docs, missingDatasheets, boardLabel, uploading } = opts;
  const ready = docs.filter(isDocReady);
  const schematics = ready.filter((d) => d.kind === "schematic");
  const sheets = ready.filter((d) => d.kind === "datasheet");
  const steps: GateStep[] = [
    {
      label: "Schematic",
      detail: schematics.length ? schematics.map((d) => d.name).join(", ") : "not uploaded",
      state: schematics.length ? "done" : "todo",
      upload: "schematic",
    },
    {
      label: "Datasheets",
      detail: missingDatasheets.length
        ? `${sheets.length} in library — ${missingDatasheets.length} still needed`
        : sheets.length
          ? `${sheets.length} in library`
          : uploading
            ? "ingesting…"
            : "none yet",
      state: missingDatasheets.length ? "warn" : sheets.length ? "done" : uploading ? "active" : "todo",
      upload: "datasheet",
    },
    {
      label: "Target board",
      detail: boardLabel || "set after parts are confirmed",
      state: boardLabel ? "done" : "todo",
    },
  ];
  const done = steps.filter((s) => s.state === "done").length;
  return { steps, progress: done / steps.length, complete: done === steps.length };
}

export type WorkflowPhase = "inputs" | "retrieval" | "generation" | "flash";

export function currentPhase(opts: {
  inputsComplete: boolean;
  researchStage: string;
  hasComponents: boolean;
  generating: boolean;
  generatedCount: number;
  lastBuild: BuildOutcome | null;
  lastFlash: FlashOutcome | null;
  compiling: boolean;
}): WorkflowPhase {
  if (opts.lastBuild?.success || opts.lastFlash) return "flash";
  if (opts.generating || opts.compiling || opts.generatedCount > 0 || opts.researchStage === "act" || opts.lastBuild) return "generation";
  if (opts.hasComponents) return "retrieval";
  return "inputs";
}
