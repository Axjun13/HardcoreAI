# HardcoreAI — CTO Mastery Knowledge Base

**Audit date:** 2026-12-07
**Audited revision:** branch `push-to-target-main`, HEAD `900b81d` **plus a large uncommitted working tree** (25 modified files, ~38 untracked files incl. `services/pin_design.py`, `services/pin_setup.py`, `services/build_diagnostics.py`, `services/free_tier.py`, `services/board_profiles.py`, the whole chat-first UI under `frontend/src/components/{chat,editor,shell,hardware}`). Everything here describes the working tree as it existed on the audit date, not just the last commit.
**Test status at audit:** `backend/.venv/Scripts/python.exe -m pytest tests -q` → **414 passed in ~20 s**.

## Rules this knowledge base follows

1. The code is the source of truth. Every claim links to a file.
2. Each statement is tagged where it matters:
   - **[VERIFIED]** — read directly in the code during the audit.
   - **[INFERRED]** — strongly implied by the code but not executed end-to-end.
   - **[UNKNOWN]** — cannot be established from this repository (e.g. the private cloud proxy).
   - **[RECOMMENDATION]** — my opinion, not a fact about the system.
3. No secrets. Environment variables are listed by name only.
4. No application code was modified to produce these docs.

## Index

| # | File | Status |
|---|---|---|
| 00 | [Project overview](00-project-overview.md) | Complete (initial) |
| 01 | [Repository map](01-complete-repository-map.md) | Complete |
| 02 | [Technology stack](02-technology-stack.md) | Complete |
| 03 | [High-level architecture](03-high-level-architecture.md) | Complete |
| 04 | [Frontend architecture](04-frontend-architecture.md) | Initial — deepen in Module F |
| 05 | [Backend architecture](05-backend-architecture.md) | Complete (initial) |
| 06 | [API reference](06-api-reference.md) | Complete — every route |
| 07 | [Database architecture](07-database-architecture.md) | Complete (initial) |
| 08 | [AI architecture](08-ai-architecture.md) | Complete (initial) |
| 09 | [Firmware generation](09-firmware-generation.md) | Initial |
| 10 | [Embedded & hardware integration](10-embedded-and-hardware-integration.md) | Initial |
| 11 | [Debugging & simulation](11-debugging-and-simulation.md) | Initial |
| 12 | [Infrastructure & deployment](12-infrastructure-and-deployment.md) | Complete (initial) |
| 13 | [Security audit](13-security-audit.md) | Complete (initial) |
| 14 | [Performance & scalability](14-performance-and-scalability.md) | Complete (initial) |
| 15 | [Technical debt](15-technical-debt-and-improvements.md) | Complete (initial) |
| 16 | [File-by-file reference](16-file-by-file-reference.md) | Checklist + summaries; deep dives added per module |
| 17 | [Architecture decisions](17-architecture-decisions.md) | Complete (initial) |
| 18 | [CTO question bank](18-cto-question-bank.md) | Seed bank; grows per module |
| 19 | [Learning progress](19-learning-progress.md) | Tracker — read first every session |
| 20 | [Glossary](20-glossary.md) | Seed |

"Initial" means the facts are verified but the teaching depth (line-by-line walk-throughs, exercises) will be added during the matching training module.
