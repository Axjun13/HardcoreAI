# 18 — CTO question bank (seed)

*Answers are deliberately NOT included. During training you answer first; the examiner then evaluates, corrects and escalates. Every question is grounded in the repo unless marked (H) = hypothetical design scenario.*

## Level 1 — Fundamentals
1. What is ASGI, and how does uvicorn run a FastAPI app?
2. Difference between a `def` and an `async def` FastAPI route — where does each execute?
3. What is Server-Sent Events, and why can't the browser's `EventSource` be used for our `POST` streams?
4. What does Postgres Row-Level Security do, and what is `auth.uid()` in Supabase?
5. What does OAuth 2.0 PKCE protect against?
6. What is a token, a context window, and why does `MAX_TOKENS` matter?
7. What does a linker produce, and what is an ELF file vs a `.bin`/`.hex`?
8. What is SWD and what does an ST-Link do?
9. What is a Svelte store and how does reactivity propagate?
10. What is an embedding and what does a vector store return?

## Level 2 — Implementation
1. Which function validates a user's token, and what network call does it make?
2. Name the two endpoints that run the agent and the key behavioural difference between them.
3. Where is the file that a build actually compiles — DB, disk, or git? How does it get there?
4. What exactly must the user have said for the `flash` tool to proceed?
5. What does `filter_project_files` exclude and redact, and for which providers is it skipped?
6. Where does research state live, and what is its file name?
7. Which file generates STM32 HAL init code, and why is it in `api/routers`?
8. How does the UI know an agent edit happened before the run finishes?
9. What is `agentRunId` used for?
10. Which routes have no authentication dependency?

## Level 3 — Internal mechanics
1. Trace bytes from `CALL write_file("src/main.c")` + fence to a row in `code_files`.
2. How does `run_phase` compact context, and what is preserved verbatim?
3. How does `DebugSession` correlate a GDB/MI response with the command that caused it?
4. Explain GDB → OpenOCD → ST-Link → MCU for "monitor reset halt".
5. Why does `SET LOCAL ROLE authenticated` only last for one transaction, and why does that matter here?
6. Why does the cloud gateway client refuse to retry after text has arrived?
7. How does the build-fix loop guard detect "the same error came back"?
8. What happens on the event loop while the agent's `build` tool runs?

## Level 4 — Architecture
1. Map every source of truth for a project's state and the code that syncs them. Where can they diverge?
2. Defend or attack: quotas enforced inside the user's local backend.
3. Why might the THINK/CALL protocol be the right choice for small models and wrong for frontier models?
4. What breaks if Supabase Auth is down? If the proxy is down? If PlatformIO's registry is down?
5. Why is binding the release to `0.0.0.0` dangerous given the current route table?
6. How could a malicious datasheet lead to code execution on a user's machine? Which controls interrupt the chain?

## Level 5 — CTO grilling
1. Walk me through the full lifecycle of a firmware request, from the chat composer to a blinking LED, naming every file and process.
2. An investor asks "can one bad user see another user's projects?" Give the honest answer for today's code and the plan.
3. Two browser tabs start the agent and a build on the same project simultaneously. What fails, where, and how do you fix it?
4. (H) We move to a hosted multi-tenant backend with 10,000 concurrent users compiling firmware. Design build isolation, queuing, caching and cost control.
5. (H) Design hardware-session isolation so one machine with three probes can serve three projects.
6. The AI produces firmware that compiles but bricks a board's option bytes. What in the current system prevents it, and what would you add?
7. What are the top three technical risks to the company right now, and what do you do in the next 30 days?

## Mistake log
Incorrect answers are recorded in [19-learning-progress.md](19-learning-progress.md).
