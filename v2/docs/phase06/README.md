# Phase 06 Evidence Report — Make Memory Incremental and Durable (T34–T39)

## Scope
- **Tasks:** `T34` (partitioned memory identity, owner/project/eval boundaries, deduplication), `T35` (backup, resumable batch migration with quarantine & verified restore), `T36` (256-dim alignment, pre-mutation shape guards, separate embedder spaces), `T37` (SQLite WAL incremental appends, `PRAGMA data_version` multi-writer sync, `vector_blob` warm reload, `< 10ms` median insert at 5,000 entries), `T38` (pooled Turso HTTP client, lock-free network calls, idempotent outbox batching & reconciliation), `T39` (single-embed recall, expiry/deletion/scope filtering, bounded prompt size).
- **Host / Environment:** Windows, isolated `v2/.phase00-clean` (Python 3.12.0), Node v24.16.0 / Vite v8.1.4. `v1/` untouched (`V1_CHANGED:0`).
- **Key Files Added / Modified:**
  - `backend/db/schema.sql`, `backend/config.py` — Partitioned `memories` schema (`owner_id`, `project_id`, `eval_arm`, `content_hash`, `provenance`, `verification_status`, `embedder`, `dim`, `embed_version`, `expires_at`, `deleted`), scope/content indexes, `memory_outbox` table, and Phase 06 bounds (`MEMORY_EMBED_DIM=256`, `MEMORY_MAX_CACHED_NAMESPACES=16`, `MEMORY_MAX_RECALL_CHARS=1600`, `MEMORY_OUTBOX_BATCH_SIZE=32`).
  - `backend/db/migrate_memory.py` — `create_backup`, `restore_backup` (SHA-256 verified), resumable `migrate_legacy_history` (`MIGRATION_VERSION="m06-v1"`, checkpointing, malformed-row quarantine idempotent by input index), and `reconcile_migration`.
  - `backend/db/turso.py` — Persistent keep-alive `httpx.Client` connection pool (`close_client()`) rebuilt on config/credential rotation with health counters (`get_health_stats()`) and `httpx.post` test-patch compatibility.
  - `backend/memory/vector_store.py` — `DimensionMismatchError`, `validate_vectors`, `VectorStore` backed by transactional SQLite WAL (`PRAGMA busy_timeout=15000`, `PRAGMA data_version` O(1) external-writer check), `vector_blob` warm reload (zero re-embedding), doubling numpy buffer + incremental FAISS append, `VectorStoreManager` bounded LRU, lock-free Turso `flush_outbox` + `reconcile_remote`, `delete`/`purge_expired`, single-embed `format_preamble_for_coder`, and `WeakSet` + `atexit` handle cleanup.
  - `backend/orchestrator/coder.py`, `backend/orchestrator/pipeline.py`, `backend/tests/conftest.py` — Scoped `owner_id`/`project_id`/`eval_arm` recall & persistence plus clean `pytest_sessionfinish` handle teardown.
  - `backend/tests/integration/test_memory_durable_and_incremental.py` — 6 integration suites covering `T34`–`T39`.

## Benchmark Results (Local Offline Durable Mode, Saved in [perf_bench.txt](perf_bench.txt))
| Corpus Size | Median Durable Insert (`add()`) | Warm Reopen (`vector_blob`) | Scoped Single-Embed Recall |
|---:|---:|---:|---:|
| `0` | `6.246 ms` | `38.22 ms` | `2.571 ms` |
| `100` | `3.485 ms` | `60.84 ms` | `3.859 ms` |
| `1,000` | `4.149 ms` | `690.45 ms` | `9.934 ms` |
| `5,000` | **`4.628 ms`** (`< 10 ms` target) | `2358.63 ms` (`0` re-embeds) | `32.541 ms` |

## Verification Results (Post-Final-Edit)
- **Focused Phase 06 integration suite:** `6 passed in 14.08s` (`test_memory_durable_and_incremental.py`).
- **Full integration suite (uncontended):** `37 passed in 21.74s`.
- **Full offline test suite & coverage** (saved in [pytest.txt](pytest.txt)):
  - **`287 passed, 6 skipped in 54.54s`**, **`82.39%` total coverage** (`7581 stmts, 1335 miss`; rounded `82%`, below `85.0%` gate). Clean process exit (`0` locked-file cleanup errors).
- **Scripted E2E (`HEVA_E2E=1`)** (saved in [e2e_runner.txt](e2e_runner.txt)): `exit 0`.
- **Lint & Static Type Checks** (saved in [mypy.txt](mypy.txt)):
  - `python backend/scripts/check_lint_budget.py`: **exit `0`**, `0` regressions (`E501` reduced further to `62`).
  - `ruff check` on Phase 06 modules & tests: **`All checks passed!`** (`exit 0`).
  - `mypy --follow-imports=silent` on all 6 Phase 06 core modules: **`Success: no issues found in 6 source files`** (`exit 0`).
  - Global `mypy backend`: **`1 error in 1 file`** across `73` checked files (`together_provider.py`, pre-existing).
- **Frontend Build & Playwright Edge Harness:**
  - `npm run build` in `v2/frontend`: passed (`exit 0`).
  - `uv run --no-project --with playwright python tests/test_run_lifecycle.py` (Edge headless on `127.0.0.1:5175`): **`exit 0`**.

## Remaining Risks & Open Debt
- Total offline test coverage (`82.39%`) remains below the `85.0%` release gate.
- `1` pre-existing `mypy` error remains (`backend/llm/together_provider.py:16`, missing `config.TOGETHER_API_KEY`).
- 6 Docker/native-compiler tests remain skipped on Windows until Phase 10 provisioning.
- Live Turso cluster latencies and live OpenAI embeddings remain outside offline scope.

## Rollback Notes
- Legacy `memories.json` sources remain intact and backed up with verified SHA-256 digests (`backup_manifest.json`); `restore_backup` restores byte-for-byte snapshots cleanly and disables recall cleanly if dimension/namespace integrity checks fail.
