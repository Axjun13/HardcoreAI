// Live serial monitor controller. Talks to the local hardware backend
// (/api/serial/*) and appends received lines to workspaceStore.serialLogs,
// which the Serial tab renders.
import { get, writable } from "svelte/store";
import { api } from "../api";
import { workspaceStore } from "../store";

export type SerialState = "closed" | "connecting" | "open" | "paused" | "error";
export type LineEnding = "none" | "lf" | "cr" | "crlf";

export const DEFAULT_BAUDS = [9600, 19200, 38400, 57600, 74880, 115200, 230400, 460800, 921600];
const MAX_LINES = 2000;
const PREFS_KEY = "hardcoreai.serial";

type Prefs = { port: string; baud: number; lineEnding: LineEnding };

function loadPrefs(): Prefs {
  try {
    const raw = JSON.parse(localStorage.getItem(PREFS_KEY) || "{}");
    return {
      port: typeof raw.port === "string" ? raw.port : "",
      baud: DEFAULT_BAUDS.includes(raw.baud) ? raw.baud : 115200,
      lineEnding: ["none", "lf", "cr", "crlf"].includes(raw.lineEnding) ? raw.lineEnding : "lf",
    };
  } catch {
    return { port: "", baud: 115200, lineEnding: "lf" };
  }
}

const prefs = loadPrefs();

export const serial = writable({
  ports: [] as { port: string; description: string }[],
  port: prefs.port,
  baud: prefs.baud,
  lineEnding: prefs.lineEnding,
  state: "closed" as SerialState,
  message: "",
  loadingPorts: false,
});

function savePrefs() {
  const s = get(serial);
  try {
    localStorage.setItem(PREFS_KEY, JSON.stringify({ port: s.port, baud: s.baud, lineEnding: s.lineEnding }));
  } catch {
    /* private mode */
  }
}

let controller: AbortController | null = null;
let lastSeq = 0;
let streamPort = "";

function stamp(t?: number) {
  const d = t ? new Date(t * 1000) : new Date();
  const pad = (n: number, w = 2) => String(n).padStart(w, "0");
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}.${pad(d.getMilliseconds(), 3)}`;
}

function appendLines(lines: string[]) {
  if (!lines.length) return;
  workspaceStore.update((s) => {
    const next = s.serialLogs.concat(lines);
    return { ...s, serialLogs: next.length > MAX_LINES ? next.slice(-MAX_LINES) : next };
  });
}

function note(text: string) {
  appendLines([`${stamp()} [monitor] ${text}`]);
}

export function setPort(port: string) {
  serial.update((s) => ({ ...s, port }));
  savePrefs();
}

export function setLineEnding(lineEnding: LineEnding) {
  serial.update((s) => ({ ...s, lineEnding }));
  savePrefs();
}

export async function refreshPorts() {
  serial.update((s) => ({ ...s, loadingPorts: true }));
  try {
    const data = await api.serialPorts();
    const ports = data.ports.map((p) => ({ port: p.port, description: p.description }));
    serial.update((s) => {
      // Keep the chosen port if it is still there; otherwise pick the only one.
      const keep = ports.some((p) => p.port === s.port);
      const port = keep ? s.port : ports.length === 1 ? ports[0].port : "";
      const openBaud = port ? data.open[port] : undefined;
      return {
        ...s, ports, port, loadingPorts: false,
        message: ports.length ? s.message : "No serial ports found. Plug the board in over USB.",
        ...(openBaud && s.state !== "open" ? { state: "open" as SerialState, baud: openBaud } : {}),
      };
    });
    const s = get(serial);
    if (s.state === "open" && s.port && streamPort !== s.port) startStream(s.port);
  } catch (e: any) {
    serial.update((s) => ({ ...s, loadingPorts: false, message: e?.message || "Could not list serial ports." }));
  }
}

function startStream(port: string) {
  controller?.abort();
  const mine = new AbortController();
  controller = mine;
  if (streamPort !== port) lastSeq = 0;
  streamPort = port;
  const run = async () => {
    while (!mine.signal.aborted) {
      let batch: string[] = [];
      let flush: ReturnType<typeof setTimeout> | null = null;
      try {
        await api.streamSerial(port, lastSeq, (ev) => {
          if (ev.type === "line") {
            if (ev.seq <= lastSeq) return;
            lastSeq = ev.seq;
            batch.push(`${stamp(ev.t)} ${ev.text}`);
            // Batch fast output so a chatty board doesn't re-render per line.
            if (!flush) flush = setTimeout(() => { appendLines(batch); batch = []; flush = null; }, 50);
          } else if (ev.type === "status") {
            const state = (ev.state === "open" || ev.state === "paused" || ev.state === "error") ? ev.state : "closed";
            serial.update((s) => ({ ...s, state: s.state === "closed" && state === "closed" ? "closed" : state, message: ev.text || s.message }));
            if (ev.text) note(ev.text);
          }
        }, mine.signal);
      } catch {
        /* network blip or backend restart: retry below */
      }
      if (flush) { clearTimeout(flush); appendLines(batch); }
      if (mine.signal.aborted) return;
      await new Promise((r) => setTimeout(r, 2000));
    }
  };
  void run();
}

export async function connect(port?: string, baud?: number) {
  const s = get(serial);
  const target = port ?? s.port;
  const rate = baud ?? s.baud;
  if (!target) {
    serial.update((x) => ({ ...x, message: "Choose a serial port first." }));
    return;
  }
  serial.update((x) => ({ ...x, port: target, baud: rate, state: "connecting", message: "" }));
  savePrefs();
  try {
    await api.serialOpen(target, rate);
    serial.update((x) => ({ ...x, state: "open" }));
    startStream(target);
  } catch (e: any) {
    serial.update((x) => ({ ...x, state: "error", message: e?.message || `Could not open ${target}.` }));
    note(e?.message || `Could not open ${target}.`);
  }
}

export async function disconnect() {
  const s = get(serial);
  controller?.abort();
  controller = null;
  streamPort = "";
  if (s.port) {
    try { await api.serialClose(s.port); } catch { /* already closed */ }
  }
  serial.update((x) => ({ ...x, state: "closed", message: "" }));
  if (s.port) note(`Disconnected from ${s.port}.`);
}

export async function setBaud(baud: number) {
  const s = get(serial);
  serial.update((x) => ({ ...x, baud }));
  savePrefs();
  if (s.state === "open" || s.state === "paused") await connect(s.port, baud);
}

export async function send(text: string) {
  const s = get(serial);
  if (s.state !== "open" || !s.port) return false;
  try {
    await api.serialSend(s.port, text, s.lineEnding);
    appendLines([`${stamp()} → ${text}`]);
    return true;
  } catch (e: any) {
    note(e?.message || "Send failed.");
    return false;
  }
}

/** Used by "Open serial monitor": list ports and connect when the choice is obvious. */
export async function ensureConnected() {
  await refreshPorts();
  const s = get(serial);
  if (s.state === "open" || s.state === "connecting") return;
  if (s.port) await connect();
}
