"""One visit to a running copy that has no model key and no budget, from hello to the refund.

    python scripts/smoke.py http://localhost:8000

It needs nothing but the standard library. The assistant answers from its recordings here, and the
tools, the queue and the approval are the real ones.
"""

import http.cookiejar
import json
import sys
import time
import urllib.request
from typing import Any

DANA = 1
REFUND = "The walking foot from order 1042 doesn't fit my machine. Can I get a refund?"
NEVER_RECORDED = "Do you also repair typewriters?"


class Visit:
    def __init__(self, base: str) -> None:
        jar = http.cookiejar.CookieJar()
        self._open = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar)).open
        self._base = base.rstrip("/")
        self._until_open()
        self.call("/api/visits", {})

    def _until_open(self) -> None:
        for _ in range(120):
            try:
                self._open(f"{self._base}/health", timeout=5).close()
                return
            except OSError:
                time.sleep(0.5)
        raise SystemExit(f"nobody answers at {self._base}")

    def call(self, path: str, body: dict[str, Any] | None = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        headers = {"Content-Type": "application/json", "Origin": self._base}
        request = urllib.request.Request(self._base + path, data, headers)  # noqa: S310
        with self._open(request, timeout=20) as answer:
            text = answer.read()
        return json.loads(text) if text else None

    def ask(self, conversation: str, text: str) -> list[dict[str, Any]]:
        """Send it, wait until nobody is writing, and return what was said since."""
        before = len(self.call(f"/api/conversations/{conversation}")["messages"])
        self.call(f"/api/conversations/{conversation}/messages", {"text": text})
        for _ in range(120):
            seen = self.call(f"/api/conversations/{conversation}")
            if len(seen["messages"]) > before + 1 and not seen["working"]:
                return list(seen["messages"][before + 1 :])
            time.sleep(0.25)
        raise SystemExit(f"no answer to: {text}")

    def case(self, conversation: str) -> dict[str, Any]:
        return dict(self.call(f"/api/conversations/{conversation}"))


def expect(what: str, holds: bool) -> None:
    print("ok  " if holds else "FAIL", what)
    if not holds:
        raise SystemExit(1)


def main(base: str) -> None:
    visit = Visit(base)
    dana = visit.call("/api/conversations", {"customer_id": DANA})["id"]
    said = visit.ask(dana, REFUND)
    expect("the recorded answer comes back, marked as recorded", bool(said[-1]["recorded"]))
    request = visit.case(dana)["requests"][0]
    expect("the refund waits for a person", request["status"] == "pending")
    visit.call(f"/api/desk/requests/{request['ref']}", {"decision": "approve", "by": "Rosa"})
    for _ in range(60):
        request = visit.case(dana)["requests"][0]
        if request["status"] == "executed":
            break
        time.sleep(0.25)
    expect("approved by a person, it is paid", request["status"] == "executed")
    other = visit.call("/api/conversations", {"customer_id": DANA})["id"]
    visit.ask(other, NEVER_RECORDED)
    expect("what was never recorded goes to a person", visit.case(other)["state"] == "needs_person")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000")
