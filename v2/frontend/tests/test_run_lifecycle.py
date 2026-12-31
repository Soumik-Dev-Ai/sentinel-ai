"""Run with uv run --no-project --with playwright python tests/test_run_lifecycle.py."""
import os
import json
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(channel=os.getenv("SENTINEL_BROWSER", "msedge"), headless=True)
    page = browser.new_page()
    page.goto('http://127.0.0.1:5175')
    page.evaluate('''async () => {
      const React = (await import('/node_modules/.vite/deps/react.js')).default;
      const {createRoot} = (await import('/node_modules/.vite/deps/react-dom_client.js')).default;
      const {useAgentSocket} = await import('/src/hooks/useAgentSocket.ts');
      window.sockets = [];
      window.WebSocket = class {
        static OPEN = 1;
        readyState = 0;
        sent = [];
        constructor() { window.sockets.push(this); }
        send(data) { this.sent.push(JSON.parse(data)); }
        close() { this.readyState=3; this.onclose?.(); }
        open() { this.readyState=1; this.onopen?.(); }
        message(data) { this.onmessage?.({data:JSON.stringify(data)}); }
      };
      function Harness({goal}) {
        window.state = useAgentSocket(goal);
        return React.createElement('div', {id:'test-state'}, window.state.phase);
      }
      const container = document.createElement('div'); document.body.append(container);
      const root = createRoot(container);
      window.renderGoal = goal => root.render(React.createElement(React.StrictMode, null, React.createElement(Harness,{goal})));
      window.renderGoal('one');
    }''')
    page.wait_for_function('window.sockets.length >= 1')
    page.evaluate('window.sockets.forEach(s => s.open())')
    assert page.evaluate('window.sockets.reduce((n,s)=>n+s.sent.filter(x=>x.type==="start").length,0)') == 1
    page.evaluate('window.sockets.at(-1).close()')
    page.wait_for_function('window.state.phase === "error"')
    assert page.evaluate('window.state.finalReport') == ''
    count = page.evaluate('window.sockets.length')
    page.wait_for_timeout(100)
    assert page.evaluate('window.sockets.length') == count
    page.evaluate('window.state.triggerRun()')
    page.wait_for_function(f'window.sockets.length > {count}')
    page.evaluate('window.sockets.at(-1).open(); window.sockets.at(-1).message({type:"terminal_line",text:"started",line_type:"info"}); window.sockets.at(-1).close()')
    page.wait_for_function('window.state.phase === "error"')
    page.evaluate('window.renderGoal("two")')
    page.wait_for_function('window.state.phase === "running"')
    page.evaluate('window.sockets.at(-1).open(); window.sockets.at(-2).message({type:"completed",result:{success:true}}); window.sockets.at(-1).message({type:"completed",result:{status:"failed",success:false,reason:"invalid_paths"}})')
    page.wait_for_function('window.state.error === "invalid_paths"')
    page.evaluate('window.sockets.at(-1).message({type:"completed",result:{status:"succeeded",success:true}})')
    assert page.evaluate('window.state.phase') == 'error'
    page.evaluate('window.renderGoal("")')
    page.wait_for_timeout(100)
    print(json.dumps({'strict_mode_single_start':True,'disconnect_before_and_after_event':True,
                     'manual_retry':True,'stale_event_ignored':True,'failed_completion_preserved':True}))
    page.reload()
    page.get_by_role("button", name="Start", exact=True).click()
    page.get_by_role("button", name="View simulated demo").click()
    assert page.get_by_role("heading", name="Simulated demo — no agent execution").is_visible()
    page.get_by_role("button", name="Close demo").click()
    assert page.get_by_role("button", name="View simulated demo").is_visible()
    print(json.dumps({"explicit_demo_label": True, "demo_exit": True}))
    browser.close()

