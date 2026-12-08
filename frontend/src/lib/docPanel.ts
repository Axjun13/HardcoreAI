// Side document panel beside the chat (like documents in claude.ai): which
// document is open, and how wide the panel is. Content is read live from the
// store, so the panel updates while the agent is still writing.
import { writable } from "svelte/store";

export type ResearchDoc = "plan" | "verification" | "final";

export type DocRef =
  | { kind: "file"; path: string; msgId?: string }
  | { kind: "proposal"; path: string; msgId: string }
  | { kind: "research"; which: ResearchDoc };

const WIDTH_KEY = "hardcoreai.docPanelWidth";
export const DOC_MIN_WIDTH = 360;

function initialWidth() {
  try {
    const saved = Number(localStorage.getItem(WIDTH_KEY));
    if (Number.isFinite(saved) && saved >= DOC_MIN_WIDTH) return saved;
  } catch {
    /* private mode */
  }
  return 620;
}

export const docPanel = writable<{ doc: DocRef | null; width: number }>({ doc: null, width: initialWidth() });

export function openDoc(doc: DocRef) {
  docPanel.update((s) => ({ ...s, doc }));
}

export function closeDoc() {
  docPanel.update((s) => ({ ...s, doc: null }));
}

export function setDocWidth(width: number) {
  const w = Math.max(DOC_MIN_WIDTH, Math.round(width));
  docPanel.update((s) => ({ ...s, width: w }));
  try {
    localStorage.setItem(WIDTH_KEY, String(w));
  } catch {
    /* private mode */
  }
}

export const RESEARCH_DOC_NAME: Record<ResearchDoc, string> = {
  plan: "plan.md",
  verification: "verification.md",
  final: "final-review.md",
};
