# 06 — API reference (every mounted route)

*Audit date 2026-12-07. "Auth" = `Depends(get_current_user_id)` present. "Own" = `get_project_or_404` ownership check. "FE" = called from the mounted frontend (api.ts/components). Request/response schemas live in [backend/schemas/__init__.py](../../backend/schemas/__init__.py) unless noted. Per-endpoint deep dives (service calls, DB writes, error codes) are added in Module B.*

## Health / misc
| Method | Path | Auth | Handler | Notes | FE |
|---|---|---|---|---|---|
| GET | `/api/health` | no | `health.health` | `{"status":"ok"}` | — |
| POST | `/api/pick-folder` | yes | `projects.pick_folder` | Opens a **tkinter dialog on the server machine** | yes |
| GET | `/{full_path}` | no | `main.serve_frontend` | SPA fallback, 404 for `api/*` | — |

## Projects & files
| Method | Path | Auth/Own | Handler | Notes | FE |
|---|---|---|---|---|---|
| GET | `/api/projects` | yes | `list_projects` | ordered by `updated_at desc` | yes |
| POST | `/api/projects` | yes | `create_project` | free limit (2) + DB trigger; default files; git init | yes |
| GET/PATCH/DELETE | `/api/projects/{id}` | yes/own | `get/update/delete_project` | | yes |
| GET | `/api/projects/{id}/files` | yes/own | `files.list_files` | **first** `sync_disk_to_db` if real git folder | yes |
| GET | `/api/projects/{id}/tree` | yes/own | `get_tree` | disk tree or DB-derived | yes |
| GET | `/api/projects/{id}/disk-file?path=` | yes/own | `read_disk_file` | traversal-checked | yes |
| PUT | `/api/projects/{id}/files/{path:path}` | yes/own | `upsert_file` | DB upsert then `sync_db_to_disk`; `platformio.ini` special-cased | yes |
| DELETE | `/api/projects/{id}/files/{path:path}` | yes/own | `delete_file` | | yes |
| POST | `/api/projects/{id}/search` | **NO** | `search.workspace_search` | grep over project folder | yes |
| GET/PUT | `/api/projects/{id}/workbench` | yes/own | `workbench.*` | legacy wiring canvas | no |

## Agent
| Method | Path | Auth/Own | Handler | Notes | FE |
|---|---|---|---|---|---|
| GET | `/api/agent/providers` | no | `list_agent_providers` | | yes |
| POST | `/api/projects/{id}/agent/stream` | yes/own | `agent_stream` | **SSE**; proposals only | yes (main path) |
| POST | `/api/projects/{id}/agent/solve` | yes/own | `agent_solve` | blocking; **persists files directly** | yes (`askAgent`, legacy) |
| POST | `/api/projects/{id}/generate` | yes/own | `generate_project_firmware` | legacy netlist→`main.c` | no |

SSE event types emitted by the agent: `context_manifest`, `context`, `think`, `call`, `result`, `proposal`, `note`, `error`, `question` (with `confirm_action`), `plan`, `final`, `done`.

## Research (`/api/projects/{id}/research`)
| Method | Path | Handler | Notes |
|---|---|---|---|
| GET | `` | `get_research_state` | |
| POST | `/willingness-response`, `/continue-to-action` | free-tier funnel / stage → `act` | |
| POST/POST/DELETE | `/contexts`, `/contexts/{cid}/activate`, `/contexts/{cid}` | multiple idea contexts | |
| POST | `/ideate` and `/ideate/stream` (SSE) | research chat | |
| POST | `/select` | choose components | |
| POST | `/verify/stream` (SSE) | phase-3 datasheet verification + pin design | |
| POST | `/advance` | stage machine with `expected_stage` optimistic check | |
| POST | `/phase3`, `/condense`, `/readme` | prep / condensed hand-off / README | |
All research routes: auth yes, ownership yes (note: `/verify/stream` reads the state file *before* the ownership check). All called by FE.

## Hardware
| Method | Path | Auth | Handler | FE |
|---|---|---|---|---|
| GET | `/api/device/status?project_id=` | yes | `device_status` (polled every 5 s) | yes |
| GET | `/api/device/detect?project_id=` | yes | `detect_board` | yes |
| POST | `/api/projects/{id}/build` | yes/own | `build` | yes |
| POST | `/api/projects/{id}/build/stream` | yes/own | `build_stream` (SSE, thread) | yes |
| POST | `/api/projects/{id}/flash` | yes/own | `flash` | yes |

## Debug (`/api/projects/{id}/debug/...`, all auth+own)
`POST start`, `POST stop`, `GET stream` (SSE), `GET snapshot`, `POST breakpoint`, `DELETE breakpoint/{bp_id}`, `POST continue`, `POST step-over`, `POST step-into`, `POST step-out`. All FE.

## Boards (`/api/boards`)
| Method | Path | Auth | Notes | FE |
|---|---|---|---|---|
| GET | `` | no | filtered list | yes |
| GET | `/search?q=`, `/{board_id}` | no | | `/{id}` yes |
| POST | `/refresh`, `/refresh-all` | **no** | runs `pio boards` import, rewrites cache | yes |
| POST | `/custom` | **no** | writes `boards_custom.json` | yes |
| GET/POST | `/stm32-data/status`, `/stm32-data/import?source_dir=` | **no** | import reads an arbitrary server directory | yes |
| GET/POST | `/mcu/{mcu}/metadata`, `/mcu/{mcu}/validate-peripherals` | no | | configurator |
| PATCH | `/projects/{project_id}` | yes/own | set project board | yes |

## Codegen
| POST | `/api/generate-hal` | yes/own | `hal_generate.generate_hal` → STM32 / Arduino / ESP-IDF generator, validates peripherals | EmbeddedConfigurator |

## Components & libraries
| Method | Path | Auth | Notes | FE |
|---|---|---|---|---|
| GET | `/api/components?q=`, `/api/components/schema` | no | catalogue | schema yes |
| GET | `/api/components/{slug}/image` | no | image proxy with SSRF guard (global IPs only, size/type limits) | yes |
| GET/POST | `/api/projects/{id}/components/context`, `/components/resolve?install_libraries=` | yes/own | | yes |
| GET | `/api/libraries`, `/api/libraries/categories` | no | curated registry | yes |
| GET | `/api/libraries/search` | no | PlatformIO registry search | orphaned LibraryManager only |
| GET | `/api/projects/{id}/libraries` | **NO** | | yes |
| POST | `/api/projects/{id}/libraries/install` | **NO** | accepts `git_url` → `lib_deps` → fetched by PlatformIO | yes |
| DELETE | `/api/projects/{id}/libraries/{lib}` | **NO** | | yes |

## Git (`/api/projects/{id}/git/...`, all auth+own)
`GET info`, `GET status`, `GET log?n=`, `POST commit`, `POST checkout`, `POST checkout-head`, `GET/POST branches`.

## RAG (`/api/projects/{id}/rag/...`, all auth+own) — storage is per **user**, not per project
`POST upload` (multipart, `.pdf/.txt`, 50 MB), `GET documents`, `POST search`, `DELETE documents/{filename}`, `POST scrape-url` (no SSRF guard), `POST web-search`, `POST scrape-search`.

## Profile (`/api/profile`, all auth)
`GET/PUT onboarding`, `POST project-limit-feedback`, `GET action-mode-allowance`, `POST willingness-response`, `POST willingness-prompt-shown`.

## Admin (`/api/admin`, `get_current_admin`)
`GET dashboard`, `GET users?search&page&page_size`, `GET users/{id}`, `PATCH users/{id}/project-limit`, `PATCH users/{id}/premium`, `GET usage?days=`.

## Not mounted
`api/routers/board_context.py` (test shim), `hal_codegen.py`, `arduino_codegen.py`, `espidf_codegen.py` (libraries).
