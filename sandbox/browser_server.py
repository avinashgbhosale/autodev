"""Keeps one Chromium page alive inside the sandbox and serves actions over localhost."""
import itertools
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer

from playwright.sync_api import sync_playwright

PORT = 9333
SHOTS = "/tmp/shots"

TAG_JS = """
() => {
  const sel = 'a[href], button, input, textarea, select, [role=button], [role=link], [role=tab], [onclick], [contenteditable=true]';
  const out = [];
  let n = 0;
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    if (r.width < 2 || r.height < 2 || style.visibility === 'hidden' || style.display === 'none') continue;
    if (r.bottom < 0 || r.top > innerHeight * 3) continue;
    n += 1;
    el.setAttribute('data-agent-id', String(n));
    const tag = el.tagName.toLowerCase();
    let label = (el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('placeholder')
      || el.getAttribute('name') || el.getAttribute('title') || '').trim().replace(/\\s+/g, ' ').slice(0, 80);
    const type = el.getAttribute('type');
    out.push(`[${n}] <${tag}${type ? ' type=' + type : ''}> ${label}`);
    if (n >= 120) break;
  }
  return out;
}
"""


class Browser:
    def __init__(self):
        os.makedirs(SHOTS, exist_ok=True)
        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.launch(args=["--no-sandbox"])
        self.page = self.browser.new_page(viewport={"width": 1280, "height": 800})
        self.page.set_default_timeout(20000)
        self.counter = itertools.count(1)

    def element(self, element_id):
        if element_id is None:
            raise ValueError("element_id is required")
        loc = self.page.locator(f'[data-agent-id="{int(element_id)}"]')
        if loc.count() == 0:
            raise ValueError(f"No element {element_id}. Use the numbers from the latest result.")
        return loc.first

    def run(self, cmd):
        action = cmd.get("action")
        page = self.page
        if action == "goto":
            url = cmd.get("url") or ""
            if not url:
                raise ValueError("url is required")
            if "://" not in url:
                url = "http://" + url
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
        elif action == "click":
            self.element(cmd.get("element_id")).click()
        elif action == "type":
            el = self.element(cmd.get("element_id"))
            el.fill(cmd.get("text") or "")
            if cmd.get("submit"):
                el.press("Enter")
        elif action == "press":
            page.keyboard.press(cmd.get("key") or "Enter")
        elif action == "scroll":
            page.mouse.wheel(0, -700 if cmd.get("direction") == "up" else 700)
        elif action == "back":
            page.go_back(wait_until="domcontentloaded")
        elif action != "read":
            raise ValueError(f"Unknown action '{action}'")
        try:
            page.wait_for_load_state("networkidle", timeout=4000)
        except Exception:
            pass
        shot = os.path.join(SHOTS, f"shot-{next(self.counter):04d}.png")
        page.screenshot(path=shot)
        return {
            "ok": True,
            "url": page.url,
            "title": page.title(),
            "text": page.inner_text("body")[:20000] if page.locator("body").count() else "",
            "elements": page.evaluate(TAG_JS),
            "screenshot": shot,
        }


browser = None


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        global browser
        length = int(self.headers.get("Content-Length", 0))
        try:
            cmd = json.loads(self.rfile.read(length) or b"{}")
            if browser is None:
                browser = Browser()
            result = browser.run(cmd)
        except Exception as exc:
            result = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:600]}"}
        body = json.dumps(result).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
