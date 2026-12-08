# 20 — Glossary (seed; grows each module)

| Term | Meaning in HardcoreAI |
|---|---|
| **Action mode** | The firmware-agent phase (`mode="agent"`), metered by the daily 500k-token free allowance |
| **Research mode** | Staged ideation → component selection → verification → final review flow |
| **Proposal** | An agent file change streamed to the UI with old/new content, persisted only when the user clicks Allow (or Auto-apply) |
| **THINK/CALL** | The text tool-calling protocol the agent must use |
| **Compaction** | Replacing old agent steps with a summary when the context window is <20 % free |
| **agentRunId** | UUID tying all cloud calls of one agent run together for quota accounting |
| **Workspace** | The on-disk folder a project builds in: the user's real folder (if it has `.git`) or `backend/data/workspaces/<id>` |
| **Registry / Device** | Board metadata source (`boards/registry.py`) and its model |
| **RLS** | Postgres Row-Level Security; enabled with `SET LOCAL ROLE authenticated` + JWT `sub` |
| **SSE** | Server-Sent Events: `data: {...}\n\n` frames over a long HTTP response |
| **ASGI** | Async server gateway interface; uvicorn ↔ FastAPI contract |
| **PlatformIO** | Cross-vendor embedded build system/CLI (`pio`) used for builds, uploads, libraries |
| **OpenOCD** | On-chip debugger daemon: talks to probes (ST-Link) and exposes a GDB server (:3333) |
| **GDB/MI** | Machine-readable GDB interface the backend parses |
| **RSP** | GDB Remote Serial Protocol between GDB and OpenOCD |
| **SWD** | Serial Wire Debug, ARM's 2-wire debug port |
| **IDCODE / DBGMCU** | STM32 register read at `0xE0042000` to identify the chip family |
| **HAL** | ST's Hardware Abstraction Layer (STM32Cube) |
| **ELF** | Executable and Linkable Format; the debug-symbol-carrying firmware image |
| **RAG** | Retrieval-Augmented Generation over uploaded datasheets |
| **fastembed** | Local ONNX embedding library used for RAG vectors |
| **HardcoreAI Cloud** | The private proxy that owns paid model access, keys and server quotas |
