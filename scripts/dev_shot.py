#!/usr/bin/env python
"""Headless check of a dashboard page: screenshot, console errors, DOM dump.

    python scripts/dev_shot.py "http://127.0.0.1:8765/#/titolo/NVDA" out.png
    python scripts/dev_shot.py URL out.png --width 1280 --height 2400 --wait 8000 --dom out.html
    python scripts/dev_shot.py URL out.png --width 390                      # a real phone viewport
    python scripts/dev_shot.py URL out.png --click "#run" --eval "document.title"

Drives the Chrome installed on the machine (no Node.js, no extra package).
Prints console warnings and errors and exits with status 1 when the page
logged an error or an uncaught exception, so it can be used as a gate.
``--dom`` also saves the rendered DOM, which is what to grep when checking
that a page really drew its content.

Two engines. The plain one (the default for desktop widths) uses Chrome's
own ``--screenshot`` with a virtual time budget: fast, but Chrome on Windows
will not go below a window of about 500 px. The DevTools one (chosen
automatically for widths under 500 px, for ``--click`` and ``--eval``, or with
``--cdp``) emulates the exact viewport, waits for the network to go quiet,
can click and evaluate JavaScript before the shot, captures the full page,
and also fails when the page scrolls sideways at a phone width.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import json
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

CHROME_CANDIDATES = (
    r"C:/Program Files/Google/Chrome/Application/chrome.exe",
    r"C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
    r"C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    r"C:/Program Files/Microsoft/Edge/Application/msedge.exe",
)
CONSOLE_RE = re.compile(r":(INFO|WARNING|ERROR):CONSOLE(?::\d+|\(\d+\))?\]\s*(.*)")
BAD = ("Uncaught", "SyntaxError", "TypeError", "ReferenceError", "is not defined", "ERR_")
# An API answering 4xx for a ticker without data is a designed state, not a page error.
EXPECTED_NETWORK = re.compile(r"Failed to load resource: the server responded with a status of 4\d\d")
PHONE_WIDTH = 500
MAX_SHOT_HEIGHT = 12000


def find_browser() -> str:
    for candidate in CHROME_CANDIDATES:
        if Path(candidate).exists():
            return candidate
    raise SystemExit("No Chrome or Edge found in the usual places.")


# --------------------------------------------------------------------------
# Plain engine: Chrome's own --screenshot / --dump-dom
# --------------------------------------------------------------------------


def run_flags(browser: str, url: str, args: list[str], timeout: float) -> str:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        cmd = [
            browser, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
            "--disable-extensions", f"--user-data-dir={profile}", "--enable-logging=stderr", "--v=0",
            *args, url,
        ]
        done = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    return done.stdout.decode("utf-8", "replace") + "\n" + done.stderr.decode("utf-8", "replace")


def plain(args: argparse.Namespace, browser: str, png: Path) -> int:
    common = [f"--window-size={args.width},{args.height}", f"--virtual-time-budget={args.wait}"]
    if args.dark:
        common += ["--force-dark-mode", "--enable-features=WebContentsForceDark"]
    log = run_flags(browser, args.url, [*common, f"--screenshot={png}"], args.timeout)
    messages: list[tuple[str, str]] = []
    for line in log.splitlines():
        match = CONSOLE_RE.search(line)
        if match:
            messages.append((match.group(1), match.group(2).strip()))
    errors = [
        text for level, text in messages
        if (level == "ERROR" or any(bad in text for bad in BAD)) and not EXPECTED_NETWORK.search(text)
    ]
    for level, text in messages:
        if level != "INFO" or any(bad in text for bad in BAD):
            print(f"[console {level.lower()}] {text[:400]}")
    if args.dom:
        dom = run_flags(browser, args.url, [*common, "--dump-dom"], args.timeout)
        start, end = dom.find("<html"), dom.rfind("</html>")
        Path(args.dom).write_text(
            dom[start:end + 7] if start >= 0 and end > start else dom, encoding="utf-8"
        )
        print(f"dom: {args.dom}")
    if not png.exists() or png.stat().st_size < 1000:
        print("screenshot missing or empty")
        return 1
    print(f"screenshot: {png} ({png.stat().st_size} bytes), console errors: {len(errors)}")
    return 1 if errors else 0


# --------------------------------------------------------------------------
# DevTools engine: a minimal WebSocket client for the Chrome DevTools protocol
# --------------------------------------------------------------------------


class DevTools:
    """One page target driven over the DevTools protocol (standard library only)."""

    def __init__(self, ws_url: str) -> None:
        rest = ws_url.split("://", 1)[1]
        hostport, path = rest.split("/", 1)
        host, port = hostport.rsplit(":", 1)
        self.sock = socket.create_connection((host, int(port)), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((
            f"GET /{path} HTTP/1.1\r\nHost: {hostport}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        ).encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("DevTools closed the connection during the handshake")
            buf += chunk
        self._extra = buf.split(b"\r\n\r\n", 1)[1]
        self._next_id = 0
        self.events: list[dict] = []
        self.inflight: set[str] = set()
        self.last_activity = time.monotonic()

    def _recv_exact(self, n: int) -> bytes:
        out = self._extra[:n]
        self._extra = self._extra[n:]
        while len(out) < n:
            chunk = self.sock.recv(n - len(out))
            if not chunk:
                raise ConnectionError("DevTools closed the connection")
            out += chunk
        return out

    def _recv(self) -> dict | None:
        data = b""
        while True:
            b1, b2 = self._recv_exact(2)
            opcode, fin, length = b1 & 0x0F, b1 & 0x80, b2 & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._recv_exact(8))[0]
            payload = self._recv_exact(length)
            if opcode == 0x8:
                raise ConnectionError("DevTools closed the connection")
            if opcode in (0x9, 0xA):          # ping / pong carry nothing we need
                continue
            data += payload
            if fin:
                return json.loads(data.decode("utf-8", "replace"))

    def _note(self, event: dict) -> None:
        method, params = event.get("method"), event.get("params", {})
        if method == "Network.requestWillBeSent":
            self.inflight.add(params.get("requestId", ""))
            self.last_activity = time.monotonic()
        elif method in ("Network.loadingFinished", "Network.loadingFailed"):
            self.inflight.discard(params.get("requestId", ""))
            self.last_activity = time.monotonic()
        self.events.append(event)

    def send(self, method: str, params: dict | None = None) -> dict:
        self._next_id += 1
        want = self._next_id
        msg = json.dumps({"id": want, "method": method, "params": params or {}}).encode()
        header = bytearray([0x81])
        n = len(msg)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", n)
        mask = os.urandom(4)
        header += mask
        self.sock.settimeout(60)
        self.sock.sendall(bytes(header) + bytes(b ^ mask[i % 4] for i, b in enumerate(msg)))
        while True:
            reply = self._recv()
            if reply is None:
                continue
            if reply.get("id") == want:
                return reply
            self._note(reply)

    def pump(self, seconds: float) -> None:
        """Read events for up to ``seconds`` (keeps the in-flight request count current)."""
        deadline = time.monotonic() + seconds
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return
            self.sock.settimeout(max(left, 0.01))
            try:
                event = self._recv()
            except TimeoutError:
                return
            if event is not None:
                self._note(event)

    def settle(self, budget: float, quiet: float = 0.7) -> None:
        """Wait until no request has been in flight for ``quiet`` seconds, at most ``budget``."""
        deadline = time.monotonic() + budget
        self.last_activity = time.monotonic()
        while time.monotonic() < deadline:
            self.pump(0.15)
            if not self.inflight and time.monotonic() - self.last_activity >= quiet:
                return

    def evaluate(self, expression: str):
        reply = self.send("Runtime.evaluate", {
            "expression": expression, "returnByValue": True, "awaitPromise": True, "userGesture": True,
        })
        result = reply.get("result", {})
        if "exceptionDetails" in result:
            details = result["exceptionDetails"]
            text = details.get("exception", {}).get("description") or details.get("text", "")
            raise RuntimeError(f"evaluate failed: {text[:300]}")
        return result.get("result", {}).get("value")

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.sock.close()


MEASURE = r"""
(() => {
  const vw = document.documentElement.clientWidth;
  const sw = document.documentElement.scrollWidth;
  const wide = [];
  for (const el of document.querySelectorAll('body *')) {
    const r = el.getBoundingClientRect();
    if (r.right > vw + 1 && r.width > 0) {
      let p = el.parentElement, clipped = false;
      while (p) {
        if (/(auto|scroll|hidden|clip)/.test(getComputedStyle(p).overflowX)) { clipped = true; break; }
        p = p.parentElement;
      }
      if (!clipped) wide.push((el.tagName + '.' + (el.className && el.className.baseVal === undefined ? el.className : '')).slice(0, 70) + ' right=' + Math.round(r.right));
    }
  }
  return JSON.stringify({ vw, sw, height: document.documentElement.scrollHeight, overflow: wide.slice(0, 8) });
})()
"""


def devtools(args: argparse.Namespace, browser: str, png: Path) -> int:
    wait = max(args.wait, 500) / 1000.0
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        proc = subprocess.Popen(
            [browser, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
             "--disable-extensions", "--remote-debugging-port=0", f"--user-data-dir={profile}", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        page = None
        try:
            port_file = Path(profile) / "DevToolsActivePort"
            deadline = time.monotonic() + 20
            port = None
            while time.monotonic() < deadline and port is None:
                if port_file.exists():
                    lines = port_file.read_text(encoding="utf-8", errors="replace").splitlines()
                    if lines and lines[0].strip().isdigit():
                        port = int(lines[0].strip())
                        break
                time.sleep(0.1)
            if port is None:
                print("Chrome did not open its DevTools port")
                return 1
            targets = []
            for _ in range(50):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5) as resp:
                        targets = json.load(resp)
                    if any(t.get("type") == "page" for t in targets):
                        break
                except OSError:
                    pass
                time.sleep(0.1)
            target = next((t for t in targets if t.get("type") == "page"), None)
            if target is None:
                print("No page target found in Chrome")
                return 1
            page = DevTools(target["webSocketDebuggerUrl"])
            for domain in ("Runtime", "Log", "Network", "Page"):
                page.send(f"{domain}.enable")
            mobile = args.width < PHONE_WIDTH
            metrics = {"width": args.width, "height": args.height, "deviceScaleFactor": 1, "mobile": mobile}
            page.send("Emulation.setDeviceMetricsOverride", metrics)
            page.send("Emulation.setEmulatedMedia", {"features": [
                {"name": "prefers-color-scheme", "value": "dark" if args.dark else "light"},
            ]})
            page.send("Page.navigate", {"url": args.url})
            page.settle(wait)
            if args.until:
                deadline = time.monotonic() + max(args.wait, 500) / 1000.0
                probe = f"!!document.querySelector({json.dumps(args.until)})"
                while time.monotonic() < deadline and not page.evaluate(probe):
                    page.pump(0.3)
                page.settle(min(wait, 3.0))
            failures: list[str] = []
            for kind, value in args.actions:
                try:
                    if kind == "click":
                        found = page.evaluate(
                            f"(() => {{ const el = document.querySelector({json.dumps(value)}); "
                            "if (!el) return false; el.scrollIntoView({block: 'center'}); el.click(); return true; })()"
                        )
                        if not found:
                            failures.append(f"click: nothing matches {value}")
                    else:
                        result = page.evaluate(value)
                        print(f"eval: {json.dumps(result, ensure_ascii=False)[:1500]}")
                except RuntimeError as exc:
                    failures.append(str(exc))
                page.settle(min(wait, 6.0))
            info = json.loads(page.evaluate(MEASURE))
            if args.dom:
                Path(args.dom).write_text(
                    page.evaluate("document.documentElement.outerHTML") or "", encoding="utf-8"
                )
                print(f"dom: {args.dom}")
            full = int(min(max(info["height"], args.height), MAX_SHOT_HEIGHT)) if not args.viewport else args.height
            page.send("Emulation.setDeviceMetricsOverride", {**metrics, "height": full})
            page.pump(0.6)
            shot = page.send("Page.captureScreenshot", {"format": "png"})
            data = shot.get("result", {}).get("data")
            if not data:
                print("screenshot failed")
                return 1
            png.write_bytes(base64.b64decode(data))

            errors: list[str] = list(failures)
            for event in page.events:
                method, params = event.get("method"), event.get("params", {})
                if method == "Runtime.exceptionThrown":
                    details = params.get("exceptionDetails", {})
                    text = details.get("exception", {}).get("description") or details.get("text", "")
                    errors.append(f"exception: {text[:400]}")
                elif method == "Runtime.consoleAPICalled" and params.get("type") in ("error", "warning", "assert"):
                    text = " ".join(str(a.get("value", a.get("description", ""))) for a in params.get("args", []))
                    if params["type"] == "warning":
                        print(f"[console warning] {text[:400]}")
                    else:
                        errors.append(f"console error: {text[:400]}")
                elif method == "Log.entryAdded":
                    entry = params.get("entry", {})
                    text = entry.get("text", "")
                    if entry.get("level") == "error" and not EXPECTED_NETWORK.search(text):
                        errors.append(f"log error: {text[:300]} {entry.get('url', '')[:120]}")
                    elif entry.get("level") in ("error", "warning"):
                        print(f"[log {entry.get('level')}] {text[:300]} {entry.get('url', '')[:120]}")
            sideways = mobile and info["sw"] > info["vw"] + 1
            if sideways:
                errors.append(
                    f"the page scrolls sideways at {args.width}px: content is {info['sw']}px wide; "
                    f"widest elements: {info['overflow']}"
                )
            for text in errors:
                print(f"[error] {text}")
            print(
                f"screenshot: {png} ({png.stat().st_size} bytes, {args.width}x{full}), "
                f"viewport {info['vw']}px, content {info['sw']}px, console errors: {len(errors)}"
            )
            return 1 if errors else 0
        finally:
            if page is not None:
                page.close()
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()


class _Action(argparse.Action):
    """Keep --click and --eval in the order they were given."""

    def __call__(self, parser, namespace, values, option_string=None):
        namespace.actions.append(("click" if option_string == "--click" else "eval", values))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("url")
    parser.add_argument("png", help="where to write the screenshot")
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=2000)
    parser.add_argument("--wait", type=int, default=8000,
                        help="ms: virtual time budget (plain engine) or the longest wait for the network "
                             "to go quiet (DevTools engine); default 8000")
    parser.add_argument("--dom", help="also save the rendered DOM to this file")
    parser.add_argument("--dark", action="store_true", help="render with the dark colour scheme")
    parser.add_argument("--cdp", action="store_true", help="force the DevTools engine")
    parser.add_argument("--viewport", action="store_true",
                        help="DevTools engine: capture only the viewport, not the full page")
    parser.add_argument("--click", action=_Action, metavar="SELECTOR",
                        help="DevTools engine: click the first element matching a CSS selector (repeatable)")
    parser.add_argument("--eval", action=_Action, metavar="JS",
                        help="DevTools engine: evaluate JavaScript and print its value (repeatable)")
    parser.add_argument("--until", metavar="SELECTOR",
                        help="DevTools engine: keep waiting (up to --wait) until this selector exists")
    parser.add_argument("--timeout", type=float, default=90.0)
    parser.set_defaults(actions=[])
    args = parser.parse_args(argv)

    # Page text can hold characters the Windows console code page cannot print.
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, ValueError):
            stream.reconfigure(encoding="utf-8", errors="replace")

    browser = find_browser()
    png = Path(args.png).resolve()
    png.parent.mkdir(parents=True, exist_ok=True)
    if args.cdp or args.actions or args.until or args.width < PHONE_WIDTH:
        return devtools(args, browser, png)
    return plain(args, browser, png)


if __name__ == "__main__":
    sys.exit(main())
