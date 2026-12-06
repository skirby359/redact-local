"""Local AI review: a language model running on this machine reads the redacted output and
points at personal data the detectors missed (OCR-garbled addresses and phones, account
numbers, a name in a form block).

The model runs in Ollama (https://ollama.com) on this computer. The only connection made is
to 127.0.0.1, by number (no name lookup), through ``netguard.open_loopback``: the network
guard stays on for everything else, and nothing leaves the machine. When Ollama isn't
running, or the model isn't installed, the review is skipped and the run says so.

The model's answers are suggestions. Each item must be found in the text it was given, or it
is dropped, so a made-up value never becomes a finding. Answers are cached by model, prompt
and text in ``_redact/cache/ai`` (values stay inside the matter's private folder), so a rerun
only asks about pages whose text changed.

Settings (profiles.toml, or the REDACT_LOCAL_AI environment variable for on/off):
    local_ai = "off"             # "auto": use it when Ollama answers; "on": say so loudly when
                                 # it can't run; "off": never
    local_ai_model = "qwen3.5:9b"
    local_ai_port = 11434
"""

from __future__ import annotations

import hashlib
import http.client
import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from redact_local import netguard

log = logging.getLogger("redact_local.localai")

PROMPT_VERSION = 2
KINDS = ("name", "address", "phone", "email", "birthdate", "id_number", "account_number")
# Model kind -> the category a finding is filed under.
CATEGORY = {"name": "PERSON", "address": "ADDRESS", "phone": "PHONE", "email": "EMAIL", "birthdate": "DOB",
            "id_number": "ID-NUMBER", "account_number": "ACCOUNT"}

SYSTEM = (
    "You review text from a lawyer's files after names and contact details were replaced by placeholders "
    "in square brackets, such as [CLIENT], [PERSON-3] or [ADDRESS-2]. Find personal data about private "
    "individuals that is still in the text. Much of it was read by OCR from scanned forms, so values can be "
    "garbled (0 for O, S for 5, letters for digits, words run together): copy each item exactly as it is "
    "written, garbling included, and never correct or complete it.\n"
    "List: names of private people (customers, buyers, co-buyers, staff, salespeople, witnesses); street "
    "addresses and PO boxes of people; phone numbers; email addresses; dates of birth; driver's licence, "
    "Social Security and other ID numbers; account numbers of any kind, often printed as bare digits after a "
    "label such as Account, Acct, Loan, Loan No, CIF, Member or Customer No. Not deal, stock, contract, "
    "invoice, form or page numbers.\n"
    "Do not list: anything inside square brackets; businesses, dealers, lenders, insurers, employers and "
    "their addresses; vehicles, VINs already bracketed, prices, payments, incomes, rates, fees; ordinary "
    "dates; form labels; judges, courts and public officials.\n"
    'Answer in JSON: {"items": [{"text": "...", "kind": "name|address|phone|email|birthdate|id_number|'
    'account_number"}]}. Use {"items": []} when there is nothing.'
)
SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object",
        "properties": {"text": {"type": "string"}, "kind": {"type": "string", "enum": list(KINDS)}},
        "required": ["text", "kind"]}}},
    "required": ["items"],
}
CHUNK = 3500            # characters of text per question
_PAGE = re.compile(r"^--- page \d+ ---$", re.M)


@dataclass
class Settings:
    mode: str = "off"              # auto | on | off
    model: str = "qwen3.5:9b"
    port: int = 11434
    timeout: float = 300.0


@dataclass
class Status:
    """What the review did, for the console (counts only)."""
    mode: str = "off"
    ran: bool = False
    reason: str = ""                # why it didn't run, without values
    model: str = ""
    chunks: int = 0
    asked: int = 0                  # chunks sent to the model (the rest came from the cache)
    items: int = 0                  # items the model gave
    dropped: int = 0                # items not found in the text (made up or paraphrased)
    failed: int = 0                 # chunks whose answer couldn't be read
    errors: list[str] = field(default_factory=list)


def settings(profile) -> Settings:
    s = Settings(mode=str(getattr(profile, "local_ai", "off")).lower(),
                 model=str(getattr(profile, "local_ai_model", "qwen3.5:9b")),
                 port=int(getattr(profile, "local_ai_port", 11434)))
    env = os.environ.get("REDACT_LOCAL_AI", "").strip().lower()
    if env in {"off", "on", "auto"}:
        s.mode = env
    if s.mode not in {"auto", "on", "off"}:
        s.mode = "auto"
    port = os.environ.get("REDACT_LOCAL_AI_PORT", "").strip()
    if port.isdigit():
        s.port = int(port)
    return s


class Unavailable(Exception):
    """Ollama isn't running, or the model isn't installed. The message holds no values."""


class _LoopbackConnection(http.client.HTTPConnection):
    def __init__(self, port: int, timeout: float):
        super().__init__("127.0.0.1", port, timeout=timeout)

    def connect(self):
        self.sock = netguard.open_loopback(self.port, self.timeout)


def _post(s: Settings, path: str, body: dict) -> dict:
    conn = _LoopbackConnection(s.port, s.timeout)
    try:
        conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        resp = conn.getresponse()
        data = resp.read()
    except OSError as exc:
        raise Unavailable(f"Ollama is not answering on 127.0.0.1:{s.port} ({type(exc).__name__})") from None
    finally:
        conn.close()
    if resp.status == 404:
        raise Unavailable(f"the model '{s.model}' is not installed in Ollama (ollama pull {s.model})")
    if resp.status != 200:
        raise Unavailable(f"Ollama answered HTTP {resp.status}")
    return json.loads(data.decode("utf-8"))


def ask(s: Settings, text: str) -> list[dict]:
    """The model's items for one piece of text. Raises Unavailable."""
    out = _post(s, "/api/chat", {
        "model": s.model, "stream": False, "think": False, "format": SCHEMA,
        "options": {"temperature": 0, "num_ctx": 8192},
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}],
    })
    content = (out.get("message") or {}).get("content") or "{}"
    items = json.loads(content).get("items", [])
    return [{"text": str(i.get("text", "")), "kind": str(i.get("kind", ""))}
            for i in items if isinstance(i, dict) and i.get("kind") in KINDS and str(i.get("text", "")).strip()]


def chunks(text: str, start: int = 0) -> list[tuple[int, int]]:
    """(start, end) pieces of ``text`` of at most about CHUNK characters, cut at page markers
    first, then at line ends."""
    bounds = [m.start() for m in _PAGE.finditer(text) if m.start() > start] + [len(text)]
    pieces, a = [], start
    for b in bounds:
        while b - a > CHUNK:
            cut = text.rfind("\n", a + CHUNK // 2, a + CHUNK)
            cut = cut + 1 if cut > a else a + CHUNK
            pieces.append((a, cut))
            a = cut
        if b > a:
            pieces.append((a, b))
        a = b
    return [(x, y) for x, y in pieces if text[x:y].strip()]


def _cache_key(s: Settings, text: str) -> str:
    return hashlib.sha256(f"{PROMPT_VERSION}\0{s.model}\0{text}".encode("utf-8")).hexdigest()


class Reviewer:
    """Asks the model about each piece of text once, with a cache in ``cache_dir``."""

    def __init__(self, s: Settings, cache_dir: Path):
        self.s, self.cache_dir = s, cache_dir
        self.status = Status(mode=s.mode, model=s.model)
        self._down = s.mode == "off"
        if self._down:
            self.status.reason = "turned off"

    def items(self, text: str) -> list[dict] | None:
        """The model's items for ``text``, or None when the model can't be asked."""
        if not text.strip():
            return []
        self.status.chunks += 1
        path = self.cache_dir / f"{_cache_key(self.s, text)}.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        if self._down:
            return None
        try:
            got = ask(self.s, text)
        except Unavailable as exc:
            self._down = True
            self.status.reason = str(exc)
            return None
        except (ValueError, KeyError, TypeError, AttributeError):
            self.status.failed += 1
            log.exception("a local AI answer could not be read")
            return []
        self.status.asked += 1
        self.status.ran = True
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(got), encoding="utf-8")
        return got
