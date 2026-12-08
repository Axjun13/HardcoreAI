// Research workflow controller for the chat workspace. This is the logic that
// used to live in ResearchPanel.svelte (ideation stream, stage advance, the
// Phase-3 verification stream, free-plan checkpoint, board suggestion,
// research threads), moved into a store so the main chat drives Research.
// It calls the same /research endpoints with the same payloads.

import { get, writable } from "svelte/store";
import { api } from "../api";
import { actions, workspaceStore } from "../store";

export type ResearchActivity = {
  status?: string;
  phase?: string;
  title?: string;
  detail?: string;
  component?: string;
  index?: number;
  total?: number;
  progress_percent?: number;
  elapsed_seconds?: number;
};

export type ResearchView = {
  projectId: string;
  state: any | null;
  loaded: boolean;
  loading: boolean;
  pendingUser: string;
  streamingText: string;
  thinkingLabel: string;
  /** One-off status/result line (dismissible). */
  notice: string;
  /** Model trouble for the latest turn (fallback reply / estimated score). */
  warning: string;
  /** Message typed while a Research turn was running; sent when it ends. */
  queued: string;
  selected: string[];
  notes: string;
  activity: ResearchActivity | null;
  activityLog: (ResearchActivity & { at: string })[];
  elapsed: number;
  boardSuggestionVisible: boolean;
  willingnessSaving: boolean;
};

const empty = (projectId = ""): ResearchView => ({
  projectId,
  state: null,
  loaded: false,
  loading: false,
  pendingUser: "",
  streamingText: "",
  thinkingLabel: "",
  notice: "",
  warning: "",
  queued: "",
  selected: [],
  notes: "",
  activity: null,
  activityLog: [],
  elapsed: 0,
  boardSuggestionVisible: false,
  willingnessSaving: false,
});

export const research = writable<ResearchView>(empty());

/** Called with (startAgent, handoffState) when Research enters Act mode. */
let onActMode: (startAgent: boolean, handoff: any) => void = () => {};
export function setActModeHandler(fn: (startAgent: boolean, handoff: any) => void) {
  onActMode = fn;
}

const cur = () => get(research);
const provider = () => (get(workspaceStore) as any).selectedProvider || "cloud";

/**
 * Patch the store only while it still belongs to `projectId`. A stream that
 * outlives a project switch must never write into the other project's view.
 */
function patchFor(projectId: string, p: Partial<ResearchView>) {
  research.update((r) => (r.projectId === projectId ? { ...r, ...p } : r));
}

let controller: AbortController | null = null;
let clock: number | null = null;
function startClock(projectId: string) {
  stopClock();
  clock = window.setInterval(() => {
    const r = cur();
    if (r.projectId === projectId && r.loading && r.state?.stage === "verification") patchFor(projectId, { elapsed: r.elapsed + 1 });
  }, 1000);
}
function stopClock() {
  if (clock !== null) window.clearInterval(clock);
  clock = null;
}

export function activeContext(state: any) {
  const contexts: any[] = state?.contexts || [];
  return contexts.find((c) => c.id === state?.active_context_id) || contexts[0] || null;
}

function selectionFrom(state: any) {
  const ctx = activeContext(state);
  const ids: string[] = ctx?.selected_component_ids?.length
    ? ctx.selected_component_ids
    : (state?.selected_components || []).map((c: any) => c.id);
  return { selected: ids.map(String), notes: ctx?.decision_notes || state?.decision_notes || "" };
}

/** The board the user named in their own messages (board or exact MCU). */
export function userNamedBoard(state: any): string | null {
  const decision = state?.board_selection || {};
  return ["board", "mcu"].includes(decision.user_named) && state?.target_board_id ? String(state.target_board_id) : null;
}

/** A board the user named is applied directly, not offered as a suggestion. */
async function applyUserNamedBoard(projectId: string, state: any) {
  const id = userNamedBoard(state);
  if (!id) return;
  const ws = get(workspaceStore) as any;
  const current = (ws.projectsList || []).find((p: any) => String(p.id) === String(projectId))?.board_id;
  if (String(ws.activeProjectId) !== String(projectId) || current === id) return;
  try {
    await actions.setSelectedBoard(id, true);
    patchFor(projectId, { notice: `Target board set to ${state?.target_board_label || id}, the board you named.` });
  } catch (e) {
    patchFor(projectId, { notice: e instanceof Error ? e.message : String(e) });
  }
}

export function hasBoardSuggestion(state: any) {
  const decision = state?.board_selection || {};
  if (userNamedBoard(state)) return false;
  return Boolean(
    state?.target_board_id &&
      ["explicit", "requirements"].includes(decision.source) &&
      ["medium", "high"].includes(decision.confidence),
  );
}

function logActivity(projectId: string, activity: ResearchActivity | null | undefined) {
  if (!activity) return;
  const r = cur();
  if (r.projectId !== projectId) return;
  const prev = r.activityLog[r.activityLog.length - 1];
  const log =
    prev?.phase !== activity.phase || prev?.component !== activity.component
      ? [...r.activityLog, { ...activity, at: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) }].slice(-8)
      : r.activityLog;
  patchFor(projectId, { activity, activityLog: log, elapsed: Number(activity.elapsed_seconds ?? r.elapsed) });
}

export async function loadResearch(projectId: string | null) {
  if (!projectId) {
    controller?.abort();
    research.set(empty());
    return;
  }
  if (cur().projectId !== projectId) {
    // Switching project: stop whatever the previous project was streaming.
    controller?.abort();
    research.set(empty(projectId));
  }
  try {
    const state = await api.getResearchState(projectId);
    const r = cur();
    if (r.projectId !== projectId) return;
    const paused =
      state.stage === "verification" && state.verification_activity?.title && !r.loading
        ? {
            ...state.verification_activity,
            status: "paused",
            title: "Verification is ready to resume",
            detail: "The previous run is no longer attached. Resume to continue safely from component verification.",
          }
        : r.activity;
    patchFor(projectId, { state, loaded: true, ...(r.loading ? {} : selectionFrom(state)), activity: paused });
  } catch (e) {
    patchFor(projectId, { loaded: true, notice: e instanceof Error ? e.message : "Could not load research." });
  }
}

function looksLikeQuestion(message: string) {
  const v = message.trim();
  const verb = "(?:add|change|edit|include|modify|remove|rename|replace|revise|set|switch|update|use)";
  const explicitEdit = new RegExp(
    `^(?:(?:can|could|will|would) you\\s+)?(?:please\\s+)?${verb}\\b|^(?:i want|i need|i(?:'d| would) like|let's|we should)\\b`,
    "i",
  ).test(v);
  if (explicitEdit) return false;
  return /\?\s*$/.test(v) || /^(can|could|did|do|does|how|is|should|what|when|where|which|who|why|will|would)\b/i.test(v);
}

function isAbort(e: unknown) {
  return e instanceof DOMException ? e.name === "AbortError" : (e as any)?.name === "AbortError";
}

/** Stop the running Research reply or verification (the backend saves nothing for an unfinished reply). */
export function cancelResearch() {
  controller?.abort();
}

/** Queue a message typed while a Research turn is running. */
export function queueResearch(text: string) {
  const r = cur();
  patchFor(r.projectId, { queued: r.queued ? `${r.queued}\n${text}` : text });
}
export function clearQueuedResearch() {
  patchFor(cur().projectId, { queued: "" });
}

function flushQueue(projectId: string) {
  const r = cur();
  if (r.projectId !== projectId || !r.queued || r.loading) return;
  const next = r.queued;
  patchFor(projectId, { queued: "" });
  void sendResearch(next);
}

/**
 * Send a chat message to the Research agent.
 * `opts.question` forces it to be treated as a question (never a plan edit).
 */
export async function sendResearch(text: string, opts: { question?: boolean } = {}) {
  let r = cur();
  const projectId = r.projectId;
  const message = text.trim();
  if (!projectId || !message) return;
  if (r.loading) {
    queueResearch(message);
    return;
  }
  let stage = r.state?.stage || "ideation";

  // Typing during idea confirmation means "that's not quite it": reopen the
  // idea (same as Edit) and continue the conversation with this message.
  if (stage === "idea_confirmation") {
    await advanceResearch("edit");
    r = cur();
    if (r.projectId !== projectId) return;
    stage = r.state?.stage || "ideation";
    if (stage === "idea_confirmation") return; // the edit failed; notice already shown
  }

  if (stage === "final_review" && !opts.question && !looksLikeQuestion(message)) {
    patchFor(projectId, { pendingUser: message, streamingText: "", thinkingLabel: "Revising the final plan" });
    await advanceResearch("revise", message);
    flushQueue(projectId);
    return;
  }

  controller?.abort();
  controller = new AbortController();
  const signal = controller.signal;
  patchFor(projectId, {
    pendingUser: message,
    streamingText: "",
    thinkingLabel: stage === "ideation" ? "Exploring your idea" : stage === "final_review" ? "Reviewing the final plan" : "Comparing the tradeoffs",
    loading: true,
    notice: "",
    warning: "",
  });
  let completed = false;
  let failed = "";
  try {
    await api.streamResearch(
      projectId,
      message,
      provider(),
      activeContext(r.state)?.id || undefined,
      (event: any) => {
        if (cur().projectId !== projectId) return;
        if (event.type === "prompt_usage") {
          patchFor(projectId, { state: event.state, ...(event.checkpoint_reached ? { notice: "You've reached the free Research checkpoint." } : {}) });
        } else if (event.type === "understanding" && event.understanding) {
          // Update the meter as soon as the assessment lands, not at the end.
          const st = cur().state;
          if (st) patchFor(projectId, { state: { ...st, idea_understanding: event.understanding } });
        } else if (event.type === "status") {
          patchFor(projectId, { thinkingLabel: event.text || cur().thinkingLabel });
        } else if (event.type === "delta") {
          patchFor(projectId, { thinkingLabel: "", streamingText: cur().streamingText + (event.text || "") });
        } else if (event.type === "done") {
          completed = true;
          if (event.applied_board_id) void actions.setSelectedBoard(event.applied_board_id, false);
          patchFor(projectId, {
            state: event.state,
            pendingUser: "",
            streamingText: "",
            thinkingLabel: "",
            boardSuggestionVisible: hasBoardSuggestion(event.state),
            ...selectionFrom(event.state),
          });
          void applyUserNamedBoard(projectId, event.state);
        } else if (event.type === "degraded") {
          patchFor(projectId, { warning: event.message || "The research model is unavailable; showing a fallback." });
        } else if (event.type === "error") {
          failed = event.message || "The research response was interrupted.";
        }
      },
      signal,
    );
    if (!completed && !failed) failed = "The research reply ended before it was saved. Please send it again.";
  } catch (e) {
    if (isAbort(e)) failed = signal.aborted && cur().projectId === projectId ? "Stopped. Nothing from that reply was saved." : "";
    else failed = e instanceof Error ? e.message : "The research agent could not respond.";
  } finally {
    patchFor(projectId, {
      loading: false,
      thinkingLabel: "",
      ...(completed ? {} : { pendingUser: "", streamingText: "" }),
      ...(failed ? { notice: failed } : {}),
    });
    if (cur().projectId === projectId) {
      await loadResearch(projectId);
      flushQueue(projectId);
    }
  }
}

/** Confirm / edit / revise the current stage (same contract as the old panel). */
export async function advanceResearch(action = "confirm", message = "") {
  const r = cur();
  const projectId = r.projectId;
  if (!projectId || r.loading) return;
  const stage = r.state?.stage || "ideation";
  if (stage === "act") {
    onActMode(false, r.state);
    return;
  }
  patchFor(projectId, { loading: true, notice: "", warning: "" });
  try {
    if ((stage === "component_selection" || stage === "verification") && action === "confirm") {
      patchFor(projectId, {
        elapsed: 0,
        activityLog: [],
        activity: {
          status: "running",
          phase: "starting",
          title: "Starting part verification",
          detail: "Building the component queue and preparing source checks.",
          progress_percent: 1,
          index: 0,
          total: r.selected.length,
        },
      });
      startClock(projectId);
      controller?.abort();
      controller = new AbortController();
      await api.streamResearchVerification(
        projectId,
        [...r.selected],
        r.notes,
        provider(),
        stage,
        (event: any) => {
          if (cur().projectId !== projectId) return;
          if (event.state) patchFor(projectId, { state: event.state });
          if (event.type === "activity") {
            logActivity(projectId, event.activity);
          } else if (event.type === "heartbeat") {
            patchFor(projectId, { elapsed: Number(event.elapsed_seconds ?? cur().elapsed) });
          } else if (event.type === "component_warning") {
            logActivity(projectId, event.activity || event.state?.verification_activity);
            patchFor(projectId, { notice: event.message || "A part check produced a warning; verification is continuing." });
          } else if (event.type === "component_done") {
            logActivity(projectId, event.state?.verification_activity);
          } else if (event.type === "datasheet_missing") {
            patchFor(projectId, { notice: `${event.component_name || "A part"} needs a datasheet — upload it from the panel on the right.` });
          } else if (event.type === "done") {
            logActivity(projectId, event.state?.verification_activity);
            if (event.applied_board_id) void actions.setSelectedBoard(event.applied_board_id, false);
            void actions.refreshProjectFiles(projectId);
            patchFor(projectId, { notice: event.artifacts?.length ? `Created ${event.artifacts.join(", ")}.` : "" });
          }
        },
        controller.signal,
      );
      if (cur().projectId === projectId && cur().state?.stage !== "final_review") {
        throw new Error("Verification ended before the final review was saved. You can resume it safely.");
      }
      return;
    }
    if (stage === "final_review" && action === "confirm") {
      patchFor(projectId, { notice: "Installing PlatformIO libraries and finalising the plan — this can take a few minutes on first run…" });
    }
    const result = await api.advanceResearch(projectId, action, [...r.selected], r.notes, message, provider(), stage);
    patchFor(projectId, { state: result.state, ...selectionFrom(result.state), notice: result.artifacts?.length ? `Created ${result.artifacts.join(", ")}.` : "" });
    if (action === "revise") patchFor(projectId, { pendingUser: "", streamingText: "", thinkingLabel: "" });
    void actions.refreshProjectFiles(projectId);
    if (result.act_mode && cur().projectId === projectId) onActMode(true, result.state);
  } catch (e) {
    const aborted = isAbort(e);
    const msg = aborted ? "Verification stopped. You can resume it." : e instanceof Error ? e.message : "Could not advance the workflow.";
    const a = cur().activity;
    patchFor(projectId, {
      notice: msg,
      ...(stage === "verification" || stage === "component_selection" ? { activity: { ...(a || {}), status: aborted ? "paused" : "error", title: aborted ? "Verification stopped" : "Verification was interrupted", detail: msg } } : {}),
      ...(action === "revise" ? { pendingUser: "", thinkingLabel: "" } : {}),
    });
    if (cur().projectId === projectId) void loadResearch(projectId);
  } finally {
    stopClock();
    patchFor(projectId, { loading: false });
  }
}

export function toggleComponent(id: string) {
  const r = cur();
  patchFor(r.projectId, { selected: r.selected.includes(id) ? r.selected.filter((x) => x !== id) : [...r.selected, id] });
}

export function setNotes(notes: string) {
  patchFor(cur().projectId, { notes });
}

export function dismissNotice() {
  patchFor(cur().projectId, { notice: "", warning: "" });
}

export async function answerWillingness(willingToPay: boolean) {
  const r = cur();
  const projectId = r.projectId;
  if (!projectId || r.willingnessSaving) return;
  patchFor(projectId, { willingnessSaving: true, notice: "" });
  try {
    const result = await api.saveResearchWillingnessResponse(projectId, willingToPay);
    patchFor(projectId, { state: result.state, notice: "Thanks — your answer was saved. Research continues normally." });
  } catch (e) {
    patchFor(projectId, { notice: e instanceof Error ? e.message : "Could not save your answer." });
  } finally {
    patchFor(projectId, { willingnessSaving: false });
  }
}

export async function applySuggestedBoard(boardId?: string, boardLabel?: string) {
  const r = cur();
  const id = boardId || r.state?.target_board_id;
  if (!id) return;
  try {
    await actions.setSelectedBoard(id, true);
    patchFor(r.projectId, { boardSuggestionVisible: false, notice: `Applied ${boardLabel || (boardId ? id : r.state?.target_board_label) || id} to the project.` });
  } catch (e) {
    patchFor(r.projectId, { notice: e instanceof Error ? e.message : String(e) });
  }
}

export function dismissBoardSuggestion() {
  patchFor(cur().projectId, { boardSuggestionVisible: false });
}

// ── Research threads (separate idea conversations in one project) ─────────

export async function newResearchThread() {
  const r = cur();
  if (!r.projectId || r.loading) return;
  try {
    const result = await api.createResearchContext(r.projectId);
    patchFor(r.projectId, { state: result.state, ...selectionFrom(result.state), notice: "", warning: "" });
  } catch (e) {
    patchFor(r.projectId, { notice: e instanceof Error ? e.message : "Could not start a new thread." });
  }
}

export async function switchResearchThread(contextId: string) {
  const r = cur();
  if (!r.projectId || r.loading || !r.state) return;
  const state = { ...r.state, active_context_id: contextId };
  patchFor(r.projectId, { state, ...selectionFrom(state), notice: "", warning: "" });
  try {
    await api.activateResearchContext(r.projectId, contextId);
  } catch (e) {
    patchFor(r.projectId, { notice: e instanceof Error ? e.message : "Could not switch thread." });
  }
}

export async function deleteResearchThread(contextId: string) {
  const r = cur();
  if (!r.projectId || r.loading) return;
  try {
    const result = await api.deleteResearchContext(r.projectId, contextId);
    patchFor(r.projectId, { state: result.state, ...selectionFrom(result.state) });
  } catch (e) {
    patchFor(r.projectId, { notice: e instanceof Error ? e.message : "Could not delete the thread." });
  }
}

export function researchMessages(state: any): { role: string; content: string }[] {
  return activeContext(state)?.messages || [];
}

export function researchRecommendations(state: any): any[] {
  return activeContext(state)?.recommendations || state?.recommendations || [];
}
