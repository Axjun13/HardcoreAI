// Files attached to a chat message. They upload into the project's document
// library straight away; the message records which ones went with it in a
// last line ("Attached: a.pdf (datasheet); b.pdf (schematic)") that the model
// reads as context and the chat shows as file tiles.

export type AttachmentKind = "datasheet" | "schematic";

export interface Attachment {
  name: string;
  kind: AttachmentKind | "";
}

const FOOTER = /\n*Attached: ([^\n]+)\s*$/;
const ENTRY = /^(.+?)(?: \((datasheet|schematic)\))?$/;

export function withAttachments(text: string, files: Attachment[]): string {
  if (!files.length) return text;
  const list = files.map((f) => (f.kind ? `${f.name} (${f.kind})` : f.name)).join("; ");
  return `${text.trim()}\n\nAttached: ${list}`;
}

export function splitAttachments(text: string): { text: string; files: Attachment[] } {
  const match = FOOTER.exec(text || "");
  if (!match) return { text, files: [] };
  const files = match[1]
    .split("; ")
    .map((entry) => ENTRY.exec(entry.trim()))
    .filter((m): m is RegExpExecArray => Boolean(m && m[1]))
    .map((m) => ({ name: m[1], kind: (m[2] as AttachmentKind) || "" }));
  return { text: text.slice(0, match.index).trimEnd(), files };
}

export function fileExtension(name: string): string {
  const ext = /\.([a-z0-9]{1,5})$/i.exec(name)?.[1];
  return ext ? ext.toUpperCase() : "FILE";
}
