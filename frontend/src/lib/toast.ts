import { writable } from "svelte/store";

export type Toast = { id: number; message: string; kind: "error" | "info" };

/** Messages shown in the corner of the app (replaces blocking alert() boxes). */
export const toasts = writable<Toast[]>([]);

let next = 1;

export function dismissToast(id: number) {
  toasts.update((list) => list.filter((t) => t.id !== id));
}

/** Show *message*; errors stay until dismissed or 12 s, info for 5 s. */
export function notify(message: string, kind: Toast["kind"] = "error") {
  const id = next++;
  toasts.update((list) => [...list.slice(-3), { id, message, kind }]);
  setTimeout(() => dismissToast(id), kind === "error" ? 12000 : 5000);
}
