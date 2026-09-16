"""
The deterministic browser execution layer.

The AI never writes raw Playwright code during reproduction. It emits structured
actions (open_url, click, type, ...) and this class executes them reliably,
capturing evidence as it goes. This is the "actions before code" split from the
design: the model decides *what* to try; this class decides *how* to do it and
records *what happened*.

Uses the Playwright sync API so it composes with a synchronous reasoning loop.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from playwright.sync_api import sync_playwright, Page, ConsoleMessage, Response

from .signature import BodyStore, MAX_BODY_BYTES, RunSignature, is_textual


@dataclass
class RecordedAction:
    tool: str
    args: dict


class BrowserAgent:
    def __init__(self, run_dir: str, base_url: str, headless: bool = True) -> None:
        self.run_dir = run_dir
        self.base_url = base_url.rstrip("/")
        self.headless = headless
        os.makedirs(run_dir, exist_ok=True)

        self._pw = None
        self._browser = None
        self._context = None
        self.page: Optional[Page] = None

        self.console_log: list[dict] = []
        self.network_log: list[dict] = []
        self.actions: list[RecordedAction] = []
        self._shot_seq = 0
        # Every textual response is cached by content hash, so a run can be
        # retraced payload-by-payload afterwards and two runs can be diffed for
        # real rather than by status code alone.
        self.bodies = BodyStore(os.path.join(run_dir, "bodies"))

    # ── lifecycle ───────────────────────────────────────────────────────
    def __enter__(self) -> "BrowserAgent":
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=self.headless)
        self._context = self._browser.new_context()
        self._context.tracing.start(screenshots=True, snapshots=True, sources=True)
        self.page = self._context.new_page()
        self.page.on("console", self._on_console)
        self.page.on("response", self._on_response)
        return self

    def __exit__(self, *exc: Any) -> None:
        try:
            trace_path = os.path.join(self.run_dir, "trace.zip")
            self._context.tracing.stop(path=trace_path)
        except Exception:
            pass
        self.bodies.write_manifest()
        for closer in (self._context, self._browser):
            try:
                if closer:
                    closer.close()
            except Exception:
                pass
        if self._pw:
            self._pw.stop()

    # ── evidence listeners ──────────────────────────────────────────────
    def _on_console(self, msg: ConsoleMessage) -> None:
        self.console_log.append({"type": msg.type, "text": msg.text})

    def _on_response(self, resp: Response) -> None:
        try:
            entry = {
                "url": resp.url,
                "status": resp.status,
                "ok": resp.ok,
                "method": resp.request.method,
            }
        except Exception:
            return

        # Cache the payload. This is what lets a run be retraced afterwards and
        # lets two runs be compared on content rather than status: the bugs that
        # matter to a merge gate (wrong total, missing row) return 200 on both
        # sides and differ only in the body.
        try:
            content_type = (resp.header_value("content-type") or "")
            entry["content_type"] = content_type.split(";")[0].strip()
            if is_textual(content_type):
                body = resp.body()
                entry["bytes"] = len(body)
                if len(body) <= MAX_BODY_BYTES:
                    entry["body_sha256"] = self.bodies.put(
                        body, url=resp.url, content_type=entry["content_type"]
                    )
                else:
                    entry["body_truncated"] = True
        except Exception:
            # Bodies are unavailable for redirects, aborted requests, and
            # responses the browser has already discarded. Never fail a run for
            # missing evidence - the status line is still recorded above.
            pass

        self.network_log.append(entry)

    # ── helpers ─────────────────────────────────────────────────────────
    def _abs(self, url: str) -> str:
        if url.startswith("http://") or url.startswith("https://"):
            return url
        if not url.startswith("/"):
            url = "/" + url
        return self.base_url + url

    def _record(self, tool: str, args: dict) -> None:
        self.actions.append(RecordedAction(tool=tool, args=args))

    def _last_status_for(self, url_contains: Optional[str] = None) -> Optional[dict]:
        for entry in reversed(self.network_log):
            if url_contains is None or url_contains in entry["url"]:
                return entry
        return None

    # ── tools (each returns a JSON-serializable result) ─────────────────
    def open_url(self, url: str) -> dict:
        target = self._abs(url)
        self._record("open_url", {"url": url})
        resp = self.page.goto(target, wait_until="load")
        status = resp.status if resp else None
        return {
            "ok": True,
            "navigated_to": self.page.url,
            "http_status": status,
            "title": self.page.title(),
        }

    def click(self, selector: str) -> dict:
        self._record("click", {"selector": selector})
        try:
            self.page.click(selector, timeout=5000)
            return {"ok": True, "clicked": selector, "url_now": self.page.url,
                    "last_response": self._last_status_for()}
        except Exception as e:
            return {"ok": False, "error": str(e), "selector": selector}

    def type(self, selector: str, text: str) -> dict:
        self._record("type", {"selector": selector, "text": text})
        try:
            self.page.fill(selector, text, timeout=5000)
            return {"ok": True, "filled": selector, "value": text}
        except Exception as e:
            return {"ok": False, "error": str(e), "selector": selector}

    def select(self, selector: str, value: str) -> dict:
        self._record("select", {"selector": selector, "value": value})
        try:
            self.page.select_option(selector, value, timeout=5000)
            return {"ok": True, "selected": value}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def upload_file(self, selector: str, file_path: str) -> dict:
        self._record("upload_file", {"selector": selector, "file_path": file_path})
        try:
            self.page.set_input_files(selector, file_path, timeout=5000)
            return {"ok": True, "uploaded": file_path}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def wait(self, ms: int) -> dict:
        ms = max(0, min(int(ms), 10000))
        self._record("wait", {"ms": ms})
        time.sleep(ms / 1000.0)
        return {"ok": True, "waited_ms": ms}

    def inspect_dom(self, selector: Optional[str] = None) -> dict:
        # Return a trimmed snapshot so the model sees structure without a flood.
        try:
            if selector:
                el = self.page.query_selector(selector)
                text = el.inner_text() if el else None
                return {"ok": True, "selector": selector, "text": (text or "")[:2000]}
            body = self.page.inner_text("body")
            # also surface interactive elements to help the model pick selectors
            controls = self.page.eval_on_selector_all(
                "a, button, input, select",
                """els => els.slice(0, 40).map(e => ({
                    tag: e.tagName.toLowerCase(),
                    id: e.id || null,
                    name: e.getAttribute('name'),
                    type: e.getAttribute('type'),
                    text: (e.innerText || e.value || '').slice(0, 40)
                }))""",
            )
            return {"ok": True, "body_text": body[:2500], "controls": controls,
                    "url": self.page.url}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def read_console(self) -> dict:
        return {"ok": True, "console": self.console_log[-30:]}

    def read_network(self) -> dict:
        return {"ok": True, "network": self.network_log[-30:],
                "server_errors": [e for e in self.network_log if e["status"] >= 500]}

    def take_screenshot(self, note: str = "") -> dict:
        self._shot_seq += 1
        path = os.path.join(self.run_dir, f"screenshot_{self._shot_seq:02d}.png")
        self._record("take_screenshot", {"note": note})
        try:
            self.page.screenshot(path=path, full_page=True)
            return {"ok": True, "path": path, "note": note}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ── signature ───────────────────────────────────────────────────────
    def signature(self) -> RunSignature:
        """Fingerprint this execution. Called after the driving actions have
        run, while the page is still open, so the final DOM is included."""
        dom_text, final_url = "", ""
        try:
            final_url = self.page.url
            dom_text = self.page.inner_text("body")
        except Exception:
            pass
        return RunSignature.build(
            network_log=self.network_log,
            console_log=self.console_log,
            final_url=final_url,
            dom_text=dom_text,
        )

    # dispatch a tool by name (used by the reasoning loop)
    def dispatch(self, tool: str, args: dict) -> dict:
        fn = getattr(self, tool, None)
        if fn is None or tool.startswith("_"):
            return {"ok": False, "error": f"unknown tool: {tool}"}
        return fn(**args)
