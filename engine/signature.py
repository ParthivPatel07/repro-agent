"""
Run signatures and the content-addressed body cache.

A *run signature* is the deterministic fingerprint of one execution of a driving
action sequence: which requests fired, what they returned, what the page ended
up saying, and what the console complained about. It is the thing the verifier
compares — first against itself (did the same run reproduce N times?) and, for
the merge gate, across two builds (did base and head behave differently?).

Why this replaces the old "was there a 5xx?" oracle:

  A status-only oracle cannot see the bugs that matter most — a wrong total, a
  row that vanished, a button that silently does nothing. Those return 200 on
  both sides. Comparing full signatures catches them, and comparing two
  *executions* rather than asking a model "is this wrong?" keeps the verdict a
  structural diff computed in Python. No model judgment enters the pass/fail
  path.

The body cache is what makes a differing signature actionable. Every text
response is stored once under its sha256, so when base and head disagree you can
retrieve both payloads and show the real diff instead of "the hashes differed".
Identical payloads across replays and builds dedupe to a single file.

Normalization is the whole game. Two executions of the same flow are never
byte-identical — ids, timestamps, and hashed asset filenames all move. What is
normalized here is *incidental* variation only; numbers inside page text are
deliberately preserved, because "$412.55 vs $0.00" is the bug.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, asdict
from typing import Any, Iterable, Optional
from urllib.parse import urlsplit

# Path segments that are incidental identity rather than route structure.
_NUMERIC = re.compile(r"^\d+$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_LONG_HEX = re.compile(r"^[0-9a-f]{16,}$", re.I)
# main.a1b2c3d4.js / chunk-7F3A1B.css — the content hash moves on every build,
# so without this every PR would look like it changed every asset.
_HASHED_ASSET = re.compile(r"^(?P<stem>.+?)[.\-_][0-9a-fA-F]{6,}(?P<ext>\.[A-Za-z0-9]+)$")

# Responses whose payload we store. Anything else records type + length only:
# fonts and images are large, opaque, and never the thing that broke.
_TEXTUAL = ("text/", "application/json", "application/javascript", "application/xml",
            "application/x-www-form-urlencoded", "+json", "+xml")

MAX_BODY_BYTES = 256 * 1024

# Volatile page text that would otherwise defeat every comparison.
_VOLATILE_TEXT = [
    (re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?\b"), "{timestamp}"),
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), "{uuid}"),
]


def normalize_path(url: str) -> str:
    """Strip a URL to a comparable route: origin dropped, volatile segments and
    content-hashed filenames replaced. Query keys are kept (sorted) but values
    dropped — which params were sent is structural, what was in them usually is
    not."""
    try:
        parts = urlsplit(url)
    except Exception:
        return url

    segments = []
    for seg in parts.path.split("/"):
        if not seg:
            segments.append(seg)
        elif _NUMERIC.match(seg):
            segments.append("{n}")
        elif _UUID.match(seg):
            segments.append("{uuid}")
        elif _LONG_HEX.match(seg):
            segments.append("{hex}")
        else:
            m = _HASHED_ASSET.match(seg)
            segments.append(f"{m.group('stem')}.{{hash}}{m.group('ext')}" if m else seg)
    path = "/".join(segments) or "/"

    if parts.query:
        keys = sorted({kv.split("=", 1)[0] for kv in parts.query.split("&") if kv})
        if keys:
            path += "?" + "&".join(keys)
    return path


def normalize_text(text: str) -> str:
    """Collapse whitespace and mask timestamps/uuids. Numbers survive on
    purpose — a changed total is the signal, not noise."""
    if not text:
        return ""
    out = text
    for pattern, repl in _VOLATILE_TEXT:
        out = pattern.sub(repl, out)
    return re.sub(r"\s+", " ", out).strip()


def is_textual(content_type: Optional[str]) -> bool:
    if not content_type:
        return False
    ct = content_type.lower()
    return any(marker in ct for marker in _TEXTUAL)


class BodyStore:
    """Content-addressed cache of response payloads for one run.

    put() returns the sha256 of the content and writes it exactly once, so N
    replays of a stable flow cost one copy per distinct payload rather than N.
    The manifest records what each digest was, so a stored blob can be traced
    back to the request that produced it."""

    def __init__(self, root: str) -> None:
        self.root = root
        self._manifest: dict[str, dict] = {}
        os.makedirs(self.root, exist_ok=True)

    def put(self, content: bytes, *, url: str = "", content_type: str = "") -> str:
        digest = hashlib.sha256(content).hexdigest()
        path = os.path.join(self.root, digest)
        if not os.path.exists(path):
            try:
                with open(path, "wb") as f:
                    f.write(content)
            except OSError:
                return digest  # cache is best-effort; never fail a run over it
        entry = self._manifest.setdefault(
            digest, {"bytes": len(content), "content_type": content_type, "urls": []}
        )
        norm = normalize_path(url)
        if norm and norm not in entry["urls"]:
            entry["urls"].append(norm)
        return digest

    def get(self, digest: str) -> Optional[bytes]:
        path = os.path.join(self.root, digest)
        try:
            with open(path, "rb") as f:
                return f.read()
        except OSError:
            return None

    def text(self, digest: str) -> Optional[str]:
        raw = self.get(digest)
        if raw is None:
            return None
        return raw.decode("utf-8", errors="replace")

    @property
    def manifest(self) -> dict:
        return dict(self._manifest)

    def write_manifest(self) -> str:
        path = os.path.join(self.root, "manifest.json")
        try:
            with open(path, "w") as f:
                json.dump(self._manifest, f, indent=2, sort_keys=True)
        except OSError:
            pass
        return path


@dataclass(frozen=True)
class RunSignature:
    """Everything observable about one execution, in comparable form."""

    requests: tuple           # ((method, normalized_path, status), ...)
    bodies: tuple             # ((normalized_path, sha256[:12]), ...) textual only
    final_url: str
    console_errors: tuple     # (normalized message, ...)
    dom_text: str             # normalized visible body text

    # ── construction ────────────────────────────────────────────────────
    @staticmethod
    def build(
        network_log: Iterable[dict],
        console_log: Iterable[dict],
        final_url: str = "",
        dom_text: str = "",
    ) -> "RunSignature":
        requests, bodies = [], []
        for entry in network_log:
            path = normalize_path(entry.get("url", ""))
            requests.append((entry.get("method", ""), path, int(entry.get("status", 0))))
            digest = entry.get("body_sha256")
            if digest:
                bodies.append((path, digest[:12]))
        errors = [
            normalize_text(c.get("text", ""))
            for c in console_log
            if c.get("type") == "error"
        ]
        return RunSignature(
            requests=tuple(requests),
            bodies=tuple(bodies),
            final_url=normalize_path(final_url),
            console_errors=tuple(errors),
            dom_text=normalize_text(dom_text),
        )

    # ── comparison ──────────────────────────────────────────────────────
    def digest(self) -> str:
        blob = json.dumps(self.to_dict(), sort_keys=True).encode()
        return hashlib.sha256(blob).hexdigest()[:16]

    def server_errors(self) -> list[tuple]:
        return [r for r in self.requests if r[2] >= 500]

    def diff(self, other: "RunSignature") -> dict:
        """Structural difference between two signatures. Empty dict means the
        two executions were observably identical."""
        out: dict[str, Any] = {}
        if self.requests != other.requests:
            mine, theirs = set(self.requests), set(other.requests)
            out["requests"] = {
                "only_in_base": sorted(mine - theirs),
                "only_in_head": sorted(theirs - mine),
            }
        if self.bodies != other.bodies:
            mine, theirs = dict(self.bodies), dict(other.bodies)
            changed = [
                {"path": p, "base": mine.get(p), "head": theirs.get(p)}
                for p in sorted(set(mine) | set(theirs))
                if mine.get(p) != theirs.get(p)
            ]
            out["bodies"] = changed
        if self.final_url != other.final_url:
            out["final_url"] = {"base": self.final_url, "head": other.final_url}
        if self.console_errors != other.console_errors:
            out["console_errors"] = {
                "only_in_base": sorted(set(self.console_errors) - set(other.console_errors)),
                "only_in_head": sorted(set(other.console_errors) - set(self.console_errors)),
            }
        if self.dom_text != other.dom_text:
            out["dom_text"] = {
                "base": self.dom_text[:400],
                "head": other.dom_text[:400],
            }
        return out

    # ── serialization ───────────────────────────────────────────────────
    def to_dict(self) -> dict:
        d = asdict(self)
        d["requests"] = [list(r) for r in self.requests]
        d["bodies"] = [list(b) for b in self.bodies]
        d["console_errors"] = list(self.console_errors)
        return d

    @staticmethod
    def from_dict(d: dict) -> "RunSignature":
        return RunSignature(
            requests=tuple(tuple(r) for r in d.get("requests", [])),
            bodies=tuple(tuple(b) for b in d.get("bodies", [])),
            final_url=d.get("final_url", ""),
            console_errors=tuple(d.get("console_errors", [])),
            dom_text=d.get("dom_text", ""),
        )


def stable(signatures: list[RunSignature]) -> bool:
    """True when every execution produced the identical signature. This is the
    determinism gate: a flow that is not stable against itself cannot be used to
    judge anything about a code change."""
    if not signatures:
        return False
    first = signatures[0].digest()
    return all(s.digest() == first for s in signatures)
