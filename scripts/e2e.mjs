#!/usr/bin/env node
// Isolated instance for UI testing: local SQLite database and project folder
// under E2E_ROOT, test sign-in, separate ports. Never touches backend/.env's
// database or the user's projects.
//   node scripts/e2e.mjs backend    -> FastAPI on 62118
//   node scripts/e2e.mjs backend --no-ai  -> same, with every AI call failing
//        fast (no paid requests): for testing the UI's "model unavailable" paths
//   node scripts/e2e.mjs frontend   -> Vite on 32116 (signed in as the test user)
import { spawn } from "node:child_process";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const e2eRoot = process.env.E2E_ROOT || resolve(root, "..", "hardcoreai-e2e");
const which = process.argv[2];
const win = process.platform === "win32";
let cmd, args, cwd, env;
if (which === "backend") {
  cwd = resolve(root, "backend");
  cmd = resolve(cwd, ".venv", win ? "Scripts/python.exe" : "bin/python");
  args = ["-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", "62118"];
  env = {
    ...process.env,
    HARDCOREAI_LOCAL_DB: "1",
    HARDCOREAI_DATA_DIR: resolve(e2eRoot, "data"),
    HARDCOREAI_PROJECTS_DIR: resolve(e2eRoot, "projects"),
    ALLOW_TEST_TOKEN: "1",
    ...(process.argv.includes("--no-ai")
      ? { HARDCOREAI_LLM: "proxy", HARDCOREAI_PROXY_URL: "http://127.0.0.1:9" }
      : {}),
  };
} else if (which === "frontend") {
  cwd = resolve(root, "frontend");
  cmd = win ? "npx.cmd" : "npx";
  args = ["vite", "--port", "32116", "--strictPort", "--host", "127.0.0.1"];
  env = { ...process.env, VITE_BACKEND_URL: "http://127.0.0.1:62118", VITE_E2E_TEST_TOKEN: "TEST_TOKEN" };
} else {
  console.error("usage: node scripts/e2e.mjs backend|frontend");
  process.exit(2);
}
const child = spawn(cmd, args, { cwd, env, stdio: "inherit", shell: win && which === "frontend" });
child.on("exit", (code) => process.exit(code ?? 0));
for (const sig of ["SIGINT", "SIGTERM"]) process.on(sig, () => child.kill(sig));
