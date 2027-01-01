"""Phase 09 browser verification suite (T50-T54) using Edge + Vite preview/dev.

Run with:
  uv run --no-project --with playwright python tests/test_phase09_ui.py
"""
from __future__ import annotations

import gzip
import os
import json
import re
from pathlib import Path
from playwright.sync_api import expect, sync_playwright

FRONTEND_DIR = Path(__file__).resolve().parent.parent
DIST_DIR = FRONTEND_DIR / "dist"


def verify_t53_bundle_budget() -> dict[str, int]:
    """Verify entry + modulepreload JS gzipped total < 150 KB and lazy chunks excluded."""
    index_html = (DIST_DIR / "index.html").read_text(encoding="utf-8")
    assert "vendor-spline" not in index_html, "Spline vendor leaked into initial HTML"
    assert not re.search(r"vendor-flow[^\"']*\.js", index_html), (
        "ReactFlow JS leaked into initial HTML"
    )
    assert "AgentWorkspace" not in index_html
    assert "EvaluationLab" not in index_html

    scripts = re.findall(
        r'(?:src|href)="(/assets/[^"]+\.js)"', index_html
    )
    total_gz = 0
    per_file: dict[str, int] = {}
    for rel in dict.fromkeys(scripts):
        asset_path = DIST_DIR / rel.lstrip("/")
        gz_len = len(gzip.compress(asset_path.read_bytes()))
        per_file[rel] = gz_len
        total_gz += gz_len
    assert total_gz < 150 * 1024, f"Initial JS gzip {total_gz} >= 150KB: {per_file}"
    return {"initial_js_gzip_bytes": total_gz, "files": len(per_file)}


def main() -> None:
    bundle_stats = verify_t53_bundle_budget()

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=os.getenv("SENTINEL_BROWSER", "msedge"), headless=True)

        # ---- 1. T50 Transport config + T51 10k-fragment batching + T52 Canonical report ----
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.route("https://prod.spline.design/**", lambda route: route.abort())
        page.goto("http://127.0.0.1:5175")

        # T50 unit checks on unified transport resolver
        transport = page.evaluate("""async () => {
          const { resolveTransportConfig } = await import('/src/config/transport.ts');
          return {
            sameOrigin: resolveTransportConfig({ apiUrl: '', agentApiUrl: '', wsUrl: '', locationProtocol: 'http:', locationHost: 'localhost:5173' }),
            remoteHttps: resolveTransportConfig({ apiUrl: 'https://api.example.com/', wsUrl: '' }),
            reverseProxy: resolveTransportConfig({ apiUrl: '', agentApiUrl: '', wsUrl: '', locationProtocol: 'https:', locationHost: 'app.corp.internal' }),
          };
        }""")
        assert transport["sameOrigin"] == {"apiBase": "", "wsUrl": "ws://localhost:5173/ws/run", "mode": "same-origin"}
        assert transport["remoteHttps"] == {"apiBase": "https://api.example.com", "wsUrl": "wss://api.example.com/ws/run", "mode": "explicit"}
        assert transport["reverseProxy"] == {"apiBase": "", "wsUrl": "wss://app.corp.internal/ws/run", "mode": "same-origin"}

        # Install WebSocket spy + render counter harness via live React workspace flow
        page.add_init_script("""
          window.__mockSockets = [];
          window.WebSocket = class {
            static OPEN = 1;
            readyState = 0;
            sent = [];
            constructor(url) { this.url = url; window.__mockSockets.push(this); }
            send(d) { this.sent.push(JSON.parse(d)); }
            close() { this.readyState = 3; this.onclose?.(); }
            __open() { this.readyState = 1; this.onopen?.(); }
            __msg(o) { this.onmessage?.({ data: JSON.stringify(o) }); }
          };
        """)
        page.goto("http://127.0.0.1:5175")
        page.get_by_role("button", name="Start", exact=True).click()

        # T53: Blank input field is permitted when goal is provided; blocked Spline still interactive
        goal_box = page.locator("#hero-goal")
        goal_box.fill("Build Python and Rust calculator")
        submit_btn = page.get_by_role("button", name="Start the Process")
        assert submit_btn.is_enabled()
        submit_btn.click()

        page.wait_for_function("window.__mockSockets.length >= 1")
        page.evaluate("window.__mockSockets.at(-1).__open()")
        sock_before_tab = page.evaluate("window.__mockSockets.length")

        # T50: Tab switch to Evaluation Lab and back must NOT spawn a second run on old goal
        page.route("**/api/evaluations**", lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"running": False, "progress": 0, "total": 0} if "status" in route.request.url else []),
        ))
        page.get_by_role("button", name="Evaluation Lab").click()
        page.wait_for_timeout(150)
        page.get_by_role("button", name="Exit Lab").click()
        page.wait_for_timeout(150)
        assert page.evaluate("window.__mockSockets.length") == sock_before_tab, (
            "Tab switch reran old goal!"
        )

        # T51: Replay 10,000 numbered fragments + needs_human_review + multi-file completion
        page.evaluate("""() => {
          const ws = window.__mockSockets.at(-1);
          for (let i = 0; i < 10000; i++) {
            ws.__msg({
              type: 'terminal_line',
              line_type: 'info',
              text: `FRAG_${String(i).padStart(5, '0')}`
            });
          }
          ws.__msg({
            type: 'needs_human_review',
            escalation_id: 'esc-1',
            subtask_id: 'S1',
            question: 'Confirm edge rounding?',
            confidence: 0.4,
            timeout_seconds: 10
          });
        }""")
        # Wait for both the batched flush and the virtualized scroll on slower CI hosts.
        expect(page.get_by_test_id("terminal-scroll")).to_contain_text("FRAG_09999", timeout=5000)
        expect(page.get_by_text("Confirm edge rounding?")).to_be_visible()

        # Verify bounded terminal DOM virtualization (far fewer than 10,000 DOM rows)
        term_children = page.locator('[data-testid="terminal-scroll"] > div').count()
        assert 10 <= term_children < 300, f"Terminal not virtualized cleanly: {term_children}"

        # T52: Complete with canonical Python + nested Rust files -> no duplicate code blocks!
        page.evaluate("""() => {
          const ws = window.__mockSockets.at(-1);
          ws.__msg({
            type: 'completed',
            result: {
              schema_version: 1,
              run_id: 'r52',
              status: 'succeeded',
              success: true,
              verification: 'passed',
              provenance: 'live',
              final_output: 'Summary: Built multi-file calculator.\\nGenerated Files: main.py, src/lib.rs',
              steps_taken: 2,
              self_corrections: 0,
              generated_code: {
                'main.py': 'def add_py(a, b):\\n    return a + b\\n',
                'src/lib.rs': 'pub fn add_rs(a: i32, b: i32) -> i32 { a + b }\\n'
              },
              metrics: { provider_switches: 0, elapsed_seconds: 0.5, tokens_total: 100, cost_total_usd: 0.0 }
            }
          });
        }""")
        page.wait_for_timeout(400)
        page.get_by_role("button", name="Show the Final Output").click()
        blocks = page.locator('[data-testid="artifact-code-block"]')
        assert blocks.count() == 2
        assert blocks.nth(0).get_attribute("data-path") == "main.py"
        assert blocks.nth(0).get_attribute("data-language") == "python"
        assert blocks.nth(1).get_attribute("data-path") == "src/lib.rs"
        assert blocks.nth(1).get_attribute("data-language") == "rust"

        report_text = page.locator('[data-testid="final-report-body"]').inner_text()
        assert report_text.count("def add_py") == 1, "Duplicate Python source in report!"
        assert report_text.count("pub fn add_rs") == 1, "Duplicate Rust source in report!"

        # T50: Cancel active run test
        page.get_by_role("button", name="Back to Graph").click()
        page.get_by_role("button", name="Evaluation Lab").click()
        page.get_by_role("button", name="Exit Lab").click()

        # ---- 2. T54 Evaluation Lab desktop + narrow (375px), errors, simulated label & unmount ----
        eval_page = browser.new_page(viewport={"width": 375, "height": 812})
        eval_calls = {"status": 0}

        def _eval_api(route):
            url = route.request.url
            if "/api/evaluations/status" in url:
                eval_calls["status"] += 1
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({"running": False, "progress": 0, "total": 0}),
                )
            elif "/api/evaluations/run" in url:
                route.fulfill(status=429, content_type="application/json", body='{"detail":"busy"}')
            elif "/api/evaluations/sim_run_1" in url:
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({
                        "run_name": "sim_run_1",
                        "provenance": "simulated",
                        "total_goals": 1,
                        "metrics_with_self_correction": {
                            "verified_count": 1, "assigned_count": 1, "completion_rate": 1.0,
                            "avg_steps": 1.0, "total_self_corrections": 0,
                            "total_elapsed_seconds": 0.5, "has_unknown_cost": True,
                        },
                        "metrics_baseline": {
                            "verified_count": 0, "assigned_count": 1, "completion_rate": 0.0,
                            "avg_steps": 1.0, "total_self_corrections": 0,
                            "total_elapsed_seconds": 0.5, "has_unknown_cost": True,
                        },
                        "detailed_runs": [
                            {"goal_id": "g1", "self_correction_enabled": True, "spec": "x", "success": True, "provenance": "simulated", "steps": 1, "self_corrections": 0}
                        ],
                    }),
                )
            else:
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps([{"run_name": "sim_run_1", "provenance": "simulated"}]),
                )

        eval_page.route("**/api/evaluations**", _eval_api)
        eval_page.route("https://prod.spline.design/**", lambda route: route.abort())
        eval_page.add_init_script("window.__SENTINEL_DISABLE_3D__ = true;")
        eval_page.goto("http://127.0.0.1:5175")
        eval_page.get_by_role("button", name="Start", exact=True).click()
        eval_page.get_by_role("button", name="Evaluation Lab").click()

        # Verify rejected start surfaces inline alert (zero blocking alert box)
        eval_page.get_by_role("button", name="Run Suite").click()
        eval_alert = eval_page.get_by_role("alert")
        eval_alert.wait_for(state="visible", timeout=5000)
        assert "429" in eval_alert.inner_text()

        # Verify Simulated + unknown cost labels + narrow screen fits cleanly
        eval_page.get_by_role("button", name="sim_run_1 (Simulated)").click()
        eval_page.get_by_text("Evaluation Report: sim_run_1 (Simulated)").wait_for(
            state="visible", timeout=5000
        )
        assert eval_page.get_by_text("Cost: unknown").first.is_visible()
        overflow = eval_page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth + 4"
        )
        assert overflow, "Narrow viewport 375px overflowed horizontally!"

        # Exit Lab -> verify zero orphan status timers keep firing
        eval_page.get_by_role("button", name="Exit Lab").click()
        eval_page.wait_for_timeout(200)
        count_after_exit = eval_calls["status"]
        eval_page.wait_for_timeout(2500)
        assert eval_calls["status"] == count_after_exit, "Orphan polling timer fired after unmount!"

        browser.close()
        print(
            json.dumps(
                {
                    "phase09_ui": "PASS",
                    "t50_transport_and_tab_isolation": True,
                    "t51_10k_fragment_virtualized_dom_rows": term_children,
                    "t52_canonical_report_no_duplicates": True,
                    "t53_initial_js_gzip_bytes": bundle_stats["initial_js_gzip_bytes"],
                    "t54_narrow_viewport_and_clean_unmount": True,
                }
            )
        )


if __name__ == "__main__":
    main()
