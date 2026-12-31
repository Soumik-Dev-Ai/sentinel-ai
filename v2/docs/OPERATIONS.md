# Sentinel AI Operations & Alerting Runbook (T60)

## Redaction & Cardinality Policy
- Telemetry spans and `/api/metrics` + `/api/alerts` snapshots correlate strictly by `run_id` and `trace_id` (`W3C 32-hex`).
- Raw user prompts, file contents, source code, and secrets are NEVER attached to metrics, labels, or alert payloads; free-form errors pass through `redact_text`.
- Metric sampling windows (`deque(maxlen=256)`) and alert history (`deque(maxlen=128)`) are strictly bounded. Exporter downtime increments `counters.exporter_errors` cleanly and never raises into execution paths.

## Tracked Operational Signals (`/api/metrics`)
| Metric / Counter | Unit | Owner |
|---|---|---|
| `queue_depth`, `active_jobs` | count | Platform Runtime |
| `stage_latency_avg_ms` (`planning`, `generation`, `execution`, `verification`) | milliseconds | Orchestrator |
| `first_token_avg_ms` | milliseconds | Provider Gateway |
| `counters.cancellations`, `counters.retries` | count | Orchestrator |
| `counters.provider_degraded` | count | Provider Health |
| `cost_total_usd`, `counters.unknown_cost_runs` | USD / count | Billing & Cost |
| `counters.verification_failures` | count | Verification |
| `counters.storage_failures`, `counters.spend_rejections` | count | Data & Budget |

## Alert Families & Triage (`/api/alerts`)
| Family | Trigger | Owner | Response Steps |
|---|---|---|---|
| `queue_pressure` | Interactive/eval pool rejection (`CapacityExceededError`) or queue watermark | Platform Runtime | Inspect `/health` & `/api/metrics`; scale worker concurrency or shed background eval jobs. |
| `spend_rejection` | Run hits `budget_exhausted` (`max_total_tokens` / `max_total_cost_usd`) | Billing & Cost | Check `unknown_cost_runs` and per-run token cap; adjust limit only via explicit quota config. |
| `storage_failure` | SQLite/Turso `StorageWriteError` during run/eval persistence | Storage Team | Check disk/WAL locks or `TURSO_DATABASE_URL` reachability; restore from snapshot if needed (`docs/RELEASE.md`). |
| `provider_degraded` | Provider circuit trips open on rate limits or auth failure | Provider Gateway | Inspect `/api/providers/health`; confirm backup tier failover or rotate credentials. |
| `verification_regression` | Deterministic verification check fails (`verification == "failed"`) | Quality / Eval | Inspect trace `verification_report` and paired benchmark regressions. |
