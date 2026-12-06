"""The local AI review in check, against a fake model server on 127.0.0.1. Synthetic data only."""

from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import CONFIG, cli, outputs, run

from redact_local import autofix, check, localai, netguard

GARBLED_ADDRESS = "S234 FAKRWOOD AV"
GARBLED_PHONE = "tsosl ss5-0142"
ACCOUNT = "88812345"
SALESPERSON = "jonqil sampelton"
FORM = (
    "--- page 1 ---\n[OCR]\nRETAIL INSTALLMENT SALE CONTRACT\n"
    f"Buyer Quentin Fakerton Address {GARBLED_ADDRESS} SPRINGFIELD\n"
    f"Phone {GARBLED_PHONE} Seller Example Motors LLC\n"
    f"Member acct {ACCOUNT}\nnotes: spoke w {SALESPERSON} re warranty\n"
    "Cash price 12000.00 Documentary service fee 200.00\n"
)
# What the fake model answers, when the text it gets holds the item. One item is made up.
ANSWERS = [(GARBLED_ADDRESS, "address"), (GARBLED_PHONE, "phone"), (ACCOUNT, "account_number"),
           (SALESPERSON, "name"), ("[CLIENT]", "name")]
INVENTED = ("Zed Nowhere-Person", "name")


class _Fake(BaseHTTPRequestHandler):
    calls: list[str] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        text = body["messages"][-1]["content"]
        _Fake.calls.append(text)
        items = [{"text": t, "kind": k} for t, k in ANSWERS if t in text] + [{"text": INVENTED[0], "kind": INVENTED[1]}]
        out = json.dumps({"message": {"role": "assistant", "content": json.dumps({"items": items})}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


@pytest.fixture
def fake_model(monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Fake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _Fake.calls = []
    monkeypatch.setenv("REDACT_LOCAL_AI", "on")
    monkeypatch.setenv("REDACT_LOCAL_AI_PORT", str(server.server_address[1]))
    yield _Fake
    server.shutdown()
    server.server_close()


def _matter(tmp_path, name="Matter 051"):
    m = tmp_path / name
    m.mkdir()
    (m / "contract.txt").write_text(FORM, encoding="utf-8")
    (m / "_redact").mkdir()
    (m / "_redact" / "names.txt").write_text("Quentin Fakerton => CLIENT\n", encoding="utf-8")
    run(m)
    return m


def test_chunks_cut_at_pages_then_lines():
    text = "--- page 1 ---\nshort\n--- page 2 ---\n" + ("x" * 100 + "\n") * 80
    pieces = localai.chunks(text)
    assert text[pieces[0][0]:pieces[0][1]].startswith("--- page 1 ---") and "page 2" not in text[slice(*pieces[0])]
    assert all(b - a <= localai.CHUNK for a, b in pieces)
    assert "".join(text[a:b] for a, b in pieces) == text


def test_the_guard_still_blocks_everything_but_the_loopback_door():
    assert netguard.is_installed()
    with pytest.raises(netguard.NetworkBlockedError):
        socket.create_connection(("127.0.0.1", 9))


def test_ai_findings_are_checked_against_the_text_then_go_into_names_txt(tmp_path, fake_model):
    m = _matter(tmp_path)
    res = check.run_check(m, CONFIG)
    ai = [f for f in res.findings if f.kind == "ai"]
    # The salesperson was already redacted by the detectors, so the fake model never sees it.
    # The made-up name and the placeholder alone are not in the text: both dropped.
    assert {f.value for f in ai} == {GARBLED_ADDRESS, GARBLED_PHONE, ACCOUNT}
    assert res.ai.ran and res.ai.dropped == 2
    assert all(f in res.open for f in ai)            # publish waits on them

    fix = autofix.apply(m, res)
    assert fix.from_ai == 3 and fix.people == 0
    names_txt = (m / "_redact" / "names.txt").read_text(encoding="utf-8")
    assert f"VALUE: {GARBLED_PHONE}" in names_txt and f"VALUE: {ACCOUNT}" in names_txt
    run(m)
    out = "\n".join(outputs(m).values())
    for v in (GARBLED_ADDRESS, GARBLED_PHONE, ACCOUNT, "sampelton"):
        assert v not in out
    assert "Example Motors LLC" in out and "12000.00" in out

    asked = len(fake_model.calls)
    again = check.run_check(m, CONFIG)
    assert not [f for f in again.findings if f.kind == "ai"]
    check.run_check(m, CONFIG)
    assert len(fake_model.calls) == asked + 1       # the redacted page was new; then the cache answered


def test_a_value_left_in_is_not_a_finding(tmp_path, fake_model):
    m = _matter(tmp_path, "Matter 052")
    names_txt = m / "_redact" / "names.txt"
    names_txt.write_text(names_txt.read_text(encoding="utf-8") + f"# VALUE: {ACCOUNT}\n", encoding="utf-8")
    res = check.run_check(m, CONFIG)
    assert ACCOUNT not in {f.value for f in res.findings if f.kind == "ai"}


def test_no_model_running_is_a_note_not_a_failure(tmp_path, monkeypatch):
    m = _matter(tmp_path, "Matter 053")
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()                                         # nothing listens there now
    monkeypatch.setenv("REDACT_LOCAL_AI", "auto")
    monkeypatch.setenv("REDACT_LOCAL_AI_PORT", str(port))
    res = check.run_check(m, CONFIG)
    assert res.ai is not None and not res.ai.ran and "not answering" in res.ai.reason
    assert not [f for f in res.findings if f.kind == "ai"]


def test_the_console_never_shows_what_the_model_found(tmp_path, fake_model):
    m = _matter(tmp_path, "Matter 054")
    proc = cli("run", str(m), "--config", str(CONFIG))
    assert proc.returncode in (0, 5), proc.stderr
    assert "Local AI review" in proc.stdout and "came from the local AI review" in proc.stdout
    for v in (GARBLED_ADDRESS, GARBLED_PHONE, ACCOUNT, SALESPERSON, "sampelton", "tsosl"):
        assert v not in proc.stdout
    out = "\n".join(outputs(m).values())
    assert ACCOUNT not in out and GARBLED_PHONE not in out


def test_a_name_the_model_found_becomes_a_value_line(tmp_path):
    from redact_local.check import CheckResult, Finding, Hit

    m = _matter(tmp_path, "Matter 055")
    hit = [Hit("contract.txt.txt", 6, "")]
    found = CheckResult(m, 1, [Finding("F1", "ai", category="PERSON", value="Quillby Nameson", hits=hit)],
                        0, m / "_redact" / "check.txt", m / "_redact" / "check.json")
    fix = autofix.apply(m, found)
    assert (fix.identifiers, fix.from_ai) == (1, 1)
    line = next(ln for ln in (m / "_redact" / "names.txt").read_text(encoding="utf-8").splitlines()
                if "Quillby Nameson" in ln)
    assert line.startswith("VALUE: ") and "name, found by local AI" in line


def test_a_name_line_the_ai_wrote_is_matched_whole_never_word_by_word(tmp_path):
    from redact_local import names

    p = tmp_path / "names.txt"
    p.write_text("Fakerton Widget Works =>                 # [PERSON-9], name, found by local AI\n"
                 "Quentin Fakerton => CLIENT\n", encoding="utf-8")
    nf = names.parse(p)
    assert [v.forms for v in nf.values] == [["Fakerton Widget Works"]]
    assert [e.canonical for e in nf.entries] == ["Quentin Fakerton"]
