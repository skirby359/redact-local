"""Regex detectors for things Presidio doesn't cover (or covers loosely).

Each detector yields (start, end, category, detector_name). Where only part of
a match is the identifier (the username in github.com/<user>, the date after
"DOB:"), the span covers that part only, so the context stays readable.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

# ── @handles and profile URLs ──────────────────────────────────────────────

HANDLE_RE = re.compile(
    r"(?<![\w.@＠/])[@＠](?P<h>[A-Za-z0-9](?:[A-Za-z0-9_]|[-.](?=[A-Za-z0-9])){0,38})(?![\w@＠])"
)

# host (with any fixed path prefix) -> the next path segment is a username
_PROFILE_HOSTS = [
    r"github\.com", r"gist\.github\.com", r"gitlab\.com", r"bitbucket\.org", r"codeberg\.org",
    r"twitter\.com", r"x\.com", r"facebook\.com", r"fb\.com", r"instagram\.com",
    r"threads\.net", r"tiktok\.com", r"youtube\.com", r"medium\.com", r"linkedin\.com/in",
    r"reddit\.com/u(?:ser)?", r"bsky\.app/profile", r"keybase\.io", r"npmjs\.com/~",
    r"hub\.docker\.com/u", r"pypi\.org/user", r"news\.ycombinator\.com/user\?id=",
]
PROFILE_RE = re.compile(
    r"(?i)(?<![\w.-])(?:https?://)?(?:www\.|m\.|mobile\.)?(?:" + "|".join(_PROFILE_HOSTS) + r")"
    r"(?:/|(?<==))@?(?P<u>[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,38}[A-Za-z0-9_])?)(?![\w-])"
)
# First path segments that are site pages, not users.
RESERVED_PATHS = {
    "about", "account", "accounts", "api", "apps", "blog", "careers", "collections",
    "community", "company", "contact", "copilot", "customer-stories", "dashboard",
    "developer", "developers", "discussions", "docs", "download", "downloads",
    "education", "enterprise", "enterprises", "events", "explore", "features", "gist",
    "github", "groups", "hashtag", "help", "home", "i", "in", "intent", "issues", "jobs",
    "join", "legal", "login", "logout", "marketplace", "messages", "mobile", "new",
    "newsroom", "nonprofit", "notifications", "open-source", "orgs", "organizations",
    "pages", "partners", "password", "password_reset", "policies", "policy", "pricing",
    "privacy", "premium-support", "press", "pulls", "r", "raw", "readme", "resources",
    "search", "security", "sessions", "settings", "share", "sharer", "shop", "signup",
    "site", "sitemap", "skills", "solutions", "sponsors", "stars", "status", "store",
    "support", "team", "teams", "terms", "topics", "tos", "trending", "u", "user",
    "users", "watch", "watching", "why-github", "codespaces", "en", "en-us",
}


def handles(text: str) -> Iterator[tuple[int, int, str, str]]:
    for m in HANDLE_RE.finditer(text):
        yield m.start(), m.end(), "HANDLE", "regex:handle"
    for m in PROFILE_RE.finditer(text):
        if m.group("u").lower() in RESERVED_PATHS:
            continue
        yield m.start("u"), m.end("u"), "HANDLE", "regex:profile-url"


# ── Street addresses (Presidio has no US street-address recognizer) ───────

_SUFFIXES = [
    "Street", "St", "Avenue", "Ave", "Av", "Boulevard", "Blvd", "Road", "Rd", "Drive", "Dr",
    "Lane", "Ln", "Way", "Court", "Ct", "Place", "Pl", "Terrace", "Ter", "Parkway", "Pkwy",
    "Highway", "Hwy", "Circle", "Cir", "Loop", "Trail", "Trl", "Square", "Sq", "Alley",
    "Plaza", "Plz", "Crescent", "Point", "Pt", "Row", "Walk", "Crossing", "Path", "Pike",
]
_SUFFIX_ALTS = "|".join(sorted(_SUFFIXES, key=len, reverse=True))
_SUFFIX = "(?:" + "|".join(sorted({*_SUFFIXES, *(s.upper() for s in _SUFFIXES)}, key=len, reverse=True)) + r")\b\.?"
# Handwritten and OCR'd forms write "1234 N Example lane": any case, but only after a
# capitalized street name, so "a 4 way stop" isn't an address.
_SUFFIX_ANY_CASE = rf"(?i:{_SUFFIX_ALTS})\b\.?"
_DIR = r"(?:N|S|E|W|NE|NW|SE|SW|North|South|East|West|Northeast|Northwest|Southeast|Southwest|NORTH|SOUTH|EAST|WEST)\.?"
# Any case: people write "apartment 4B" as often as "Apt 4B" (the lowercase form was missed).
_UNIT = r"(?:,?\s*(?:(?i:apt|apartment|suite|ste|unit|rm|room|bldg|building|fl|floor)|#)\.?\s*#?\s*[A-Za-z0-9-]{1,6}\b)"
_STREET_WORD = r"[A-Z0-9][A-Za-z0-9.'-]*\s+"
ADDRESS_RE = re.compile(
    rf"(?<![\w.#-])\d{{1,6}}(?:-\d{{1,4}})?[A-Z]?\s+(?:{_DIR}\s+)?"
    rf"(?:(?:{_STREET_WORD}){{0,4}}?{_SUFFIX}|(?:{_STREET_WORD}){{1,4}}?{_SUFFIX_ANY_CASE})"
    rf"(?:\s+{_DIR}(?![A-Za-z]))?{_UNIT}?"
)
# OCR of a phone screenshot can run an address together, sometimes into the word before
# it: "1234NExampleDr", "Home1234ExampleLn>". Capitalized street words and suffix only.
GLUED_ADDRESS_RE = re.compile(
    rf"(?<!\d)\d{{2,6}}(?:NE|NW|SE|SW|[NSEW])?(?:[A-Z][a-z]+){{1,3}}?(?:{_SUFFIX_ALTS})(?![a-z])"
)
PO_BOX_RE = re.compile(r"(?i)\bP\.?\s?O\.?\s?Box\s+\d+\b")
# OCR of a form or an ID card: "POBOX132", "P0 B0X 77002", "PO 8OX 132".
OCR_PO_BOX_RE = re.compile(r"(?<![A-Za-z])P\.?\s?[O0]\.?\s?[B8][O0]X\s?\d{1,6}\b", re.I)
_COURT_WORDS = {"superior", "district", "supreme", "municipal", "appeals", "bankruptcy", "circuit", "county", "juvenile", "tax"}


# ZIP+4 after a state: "Seattle, WA 98105-4321". Nine digits narrow it to a block or a
# building, so it goes; the city, state and plain five-digit ZIP stay, as the profile says.
_STATE = (r"(?:A[LKZR]|C[AOT]|D[EC]|FL|GA|HI|I[ADLN]|K[SY]|LA|M[EDAINSOT]|N[EVHJMYCD]|O[HKR]|PA|RI|S[CD]"
          r"|T[NX]|UT|V[TA]|W[AVIY]|PR|GU|VI|Wash(?:ington)?|WASH(?:INGTON)?)")
ZIP4_RE = re.compile(rf"(?<![A-Za-z]){_STATE}\.?,?[ \t]*(?P<zip>\d{{5}}-\d{{4}})(?![\d-])")

# What the line an address starts on looks like: a house number and a word with a letter in it.
_HOUSE_AND_STREET = re.compile(r"\d{1,6}(?:-\d{1,4})?[A-Z]?[^\S\n]+\S*[A-Za-z]")
_NUMBER_AND_SUFFIX = re.compile(rf"\d+[A-Z]?\s+{_SUFFIX}(?:\s+{_DIR})?{_UNIT}?")
_PLAIN_NUMBER = re.compile(r"\d{1,4}")
_ENDS_ITS_LINE = re.compile(r"\d+(?:-\d+)?[^\S\n]*(?:\n|\Z)")


def _may_show(text: str, start: int) -> int:
    """The end of the number at ``start`` if it is one that may show again above an address,
    else 0: a page number, the year of a date, or the ZIP that ends the entry above in a list
    of addresses (a ZIP+4 there is redacted by ZIP4_RE). It must end its line. Any other number
    can be a unit, an account or part of a phone number, and a date in digits 14 or more years
    back a date of birth without its label (as in ``dates_of_birth``)."""
    import datetime

    if not _ENDS_ITS_LINE.match(text, start):
        return 0
    line = text.rfind("\n", 0, start) + 1
    end = text.find("\n", start)
    m = _NUMBER_ABOVE.fullmatch(text, line, len(text) if end < 0 else end)
    if m is None or m.start(m.lastgroup) != start:
        return 0
    if m.lastgroup == "short" and int(m.group("short")) <= datetime.date.today().year - 14:
        return 0
    return m.end(m.lastgroup)


def address_start(text: str, start: int, end: int) -> int:
    """Where the address in ``text[start:end]``, a match of ADDRESS_RE, starts.

    An address can wrap ("1234 Fakewood\\nAve NE"), so the pattern crosses line breaks. It then
    takes a number that only stood above the address (a page number, the year of a letter's
    date) for its house number, and every line between for part of the street. The address
    starts on the last line that holds a whole one by itself. Without such a line the match
    stays as it is, and so does one whose number may not show (``_may_show``)."""
    if not _may_show(text, start):
        return start
    for i in range(end - 1, start, -1):
        if text[i - 1] != "\n" or not text[i].isdigit():
            continue
        m = ADDRESS_RE.match(text, i)
        if m and m.end() >= end and _HOUSE_AND_STREET.match(text, i) and not _NUMBER_AND_SUFFIX.fullmatch(m.group(0)):
            return i
    return start


def _above_addresses(text: str) -> Iterator[tuple[int, int, list[tuple[int, int]]]]:
    """What ``address_start`` lets go of, per match: its start and end, and the lines in it
    that hold more than a plain number."""
    for m in ADDRESS_RE.finditer(text):
        start = address_start(text, m.start(), m.end())
        if start > m.start():
            first = _may_show(text, m.start())      # after the number itself
            lines = [(first + ln.start(), first + ln.start() + len(ln.group(0).rstrip()))
                     for ln in re.finditer(r"\S[^\n]*", text[first:start])]
            yield m.start(), start, [(a, b) for a, b in lines if not _PLAIN_NUMBER.fullmatch(text, a, b)]


def lines_above_addresses(text: str) -> Iterator[tuple[int, int, str, str]]:
    """The lines between such a number and the address, whole: the recipient's name in a
    letter. A model misses many names that stand on their own like that, so they stay
    redacted, as a person. Only the number shows again (``numbers_above_addresses``)."""
    for _start, _end, lines in _above_addresses(text):
        for a, b in lines:
            yield a, b, "PERSON", "regex:line above an address"


def numbers_above_addresses(text: str) -> list[tuple[int, int]]:
    """The page numbers, years and ZIPs above an address that versions before this one took
    into it, with the space round them, and the punctuation at the edges of the names between.
    A cleared file that shows one again stays cleared (ledger.py)."""
    out = []
    for start, end, lines in _above_addresses(text):
        for a, b in lines:
            out.append((start, a))
            out.extend((a + p.start(), a + p.end()) for p in re.finditer(r"[\W_]+", text[a:b]))
            start = b
        out.append((start, end))
    return [(a, b) for a, b in out if b > a]


def addresses(text: str) -> Iterator[tuple[int, int, str, str]]:
    for m in ADDRESS_RE.finditer(text):
        words = m.group(0).split()
        # "500 Superior Court" is a court, not an address.
        if len(words) >= 2 and words[-1].rstrip(".").lower() in {"court", "ct"} and words[-2].lower() in _COURT_WORDS:
            continue
        yield address_start(text, m.start(), m.end()), m.end(), "ADDRESS", "regex:street-address"
    for m in GLUED_ADDRESS_RE.finditer(text):
        yield m.start(), m.end(), "ADDRESS", "regex:street-address (run together)"
    for m in PO_BOX_RE.finditer(text):
        yield m.start(), m.end(), "ADDRESS", "regex:po-box"
    for m in OCR_PO_BOX_RE.finditer(text):
        if not PO_BOX_RE.match(text, m.start()):
            yield m.start(), m.end(), "ADDRESS", "regex:po-box (OCR)"
    for m in ZIP4_RE.finditer(text):
        yield m.start("zip"), m.end("zip"), "ADDRESS", "regex:zip+4"


# ── Dates of birth ─────────────────────────────────────────────────────────

_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?"
    r"|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
)
_DATE = (
    rf"(?:\d{{1,2}}[/.-]\d{{1,2}}[/.-]\d{{2,4}}|\d{{4}}-\d{{1,2}}-\d{{1,2}}"
    rf"|{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}|\d{{1,2}}\s+{_MONTH},?\s+\d{{4}})"
)
# A whole line above an address whose last number may show (_may_show): a page number alone on
# its line or after "Page" or "2 of", the year that ends a date, the ZIP after a state.
_NUMBER_ABOVE = re.compile(
    r"\s*(?i:page|pg\.?|p\.)?\s*(?:\d+\s+(?i:of)\s+)?(?P<page>\d{1,4})\s*"
    rf"|.*(?<![A-Za-z])(?i:{_MONTH})(?:\s+\d{{1,2}}(?:st|nd|rd|th)?)?,?\s+(?P<year>(?:19|20)\d\d)\s*"
    r"|.*(?<!\d)\d{1,2}/\d{1,2}/(?P<short>(?:19|20)\d\d)\s*"
    rf"|.*(?<![A-Za-z]){_STATE}\.?,?\s*(?P<zip>\d{{5}}(?:-\d{{4}})?)\s*"
)
DOB_RE = re.compile(
    rf"(?i)(?<![a-z])(?:d\.?\s?[o0]\.?\s?b\.?|date\s+of\s+birth|birth\s*date|birthday|born(?:\s+on)?)"
    rf"\s*[:\-–]?\s*(?P<date>{_DATE})"
)


# A form's "Birth Date" column: the date can sit a line or two below its label, after other
# fields. Within reach of a birth label, a numeric date whose year is at least 14 years back.
_BIRTH_LABEL = re.compile(r"(?i)(?<![a-z])(?:b[il1]rth|d[o0]b(?![a-z]))")
_NUMERIC_DATE = re.compile(
    r"(?<![\d/])(?:0?[1-9]|1[0-2])[/.-](?:0?[1-9]|[12]\d|3[01])[/.-](?P<y>(?:19|20)\d{2})(?![\d/])"
)
_BIRTH_REACH = 250


def dates_of_birth(text: str) -> Iterator[tuple[int, int, str, str]]:
    import datetime

    for m in DOB_RE.finditer(text):
        yield m.start("date"), m.end("date"), "DOB", "regex:date-of-birth"
    latest = datetime.date.today().year - 14
    for lab in _BIRTH_LABEL.finditer(text):
        window = text[lab.end():lab.end() + _BIRTH_REACH]
        for d in _NUMERIC_DATE.finditer(window):
            if int(d.group("y")) <= latest:
                yield lab.end() + d.start(), lab.end() + d.end(), "DOB", "regex:date-of-birth (near a birth label)"


# ── Ticket, case and account numbers ───────────────────────────────────────

_TICKET_WORDS = (
    r"(?:ticket|case|request|reference|ref|account|acct|order|claim|incident|confirmation"
    r"|invoice|member|customer|support|report|appeal|submission|tracking|transaction|user)"
)
TICKET_RE = re.compile(
    rf"(?i)\b{_TICKET_WORDS}\s*(?:no\.?|number|num\.?|id|#)?(?:\s+(?:is|was))?\s*[:#]?\s*"
    rf"(?P<id>[A-Z0-9](?:[A-Z0-9-]{{2,}})[A-Z0-9])\b"
)
HASH_NUMBER_RE = re.compile(r"(?<![\w&])#\s?(?P<id>\d{5,})\b")
_YEAR = re.compile(r"^(?:19|20)\d{2}$")


def tickets(text: str) -> Iterator[tuple[int, int, str, str]]:
    for m in TICKET_RE.finditer(text):
        ident = m.group("id")
        digits = sum(c.isdigit() for c in ident)
        if digits >= 5 or (digits >= 4 and not _YEAR.match(ident)):
            yield m.start("id"), m.end("id"), "TICKET", "regex:ticket-number"
    for m in HASH_NUMBER_RE.finditer(text):
        yield m.start("id"), m.end("id"), "TICKET", "regex:hash-number"


# ── Backups for Presidio ───────────────────────────────────────────────────

# US phone numbers, as a backstop to Presidio's phonenumbers-based recognizer.
PHONE_RE = re.compile(
    r"(?<![\w.-])(?:\+?1[\s.-]?)?(?:\(\d{3}\)\s?|\d{3}[\s.-])\d{3}[\s.-]\d{4}(?![\w-])"
)
# Washington's current driver licence format.
WA_DL_RE = re.compile(r"\bWDL[A-Z0-9]{9}\b")
# OCR of a licence card runs the number into its label or into the barcode digits after it
# ("4dLICWDLA12BC345D6X", "DDWDLA12BC345D6X0811..."): WDL and nine or more letters and digits,
# anywhere in a word.
WA_DL_GLUED_RE = re.compile(r"WDL[A-Z0-9]{9,}", re.I)
# OCR of a form reads the closing parenthesis as 1, l or |: "(5551555-0100".
OCR_PHONE_RE = re.compile(r"(?<![\w(])\(\d{3}[1l|I]\s?\d{3}-\d{4}(?![\w-])")
# An email address OCR ran together, losing the @ and the dot: "JANEEXAMPLEGMAILCOM".
_MAIL_HOSTS = r"(?:GMAIL|YAHOO|HOTMAIL|OUTLOOK|ICLOUD|AOL|COMCAST|MSN|LIVE|PROTONMAIL)"
GLUED_EMAIL_RE = re.compile(rf"(?<![\w@.])[A-Z0-9._%+-]{{3,40}}{_MAIL_HOSTS}\.?(?:COM|NET)(?!\w)", re.I)
# "Last 4: 1234" after a card or account.
LAST_FOUR_RE = re.compile(r"(?i)\blast[\s-]?(?:4|four)(?:\s+digits)?\s*[:#]?\s*(?P<d>\d{4})\b")


# Emails, as a backstop to Presidio's recognizer, which only accepts public
# domains (so "jane@corp.local" or "jane@intranet.internal" would get through).
EMAIL_RE = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?![\w-])")


# An address written with spaces it doesn't have ("jane @ example. com"), as a mail
# client's preview line or OCR can leave it. Only before a common lowercase ending, so
# "see you @ noon. We left" is not one.
_SP = r"[ \t]{0,3}"
_SPACED_ENDINGS = "com|net|org|edu|gov|mil|law|info|biz|us"
SPACED_EMAIL_RE = re.compile(
    rf"(?<![\w.+-])[A-Za-z0-9._%+-]+{_SP}@{_SP}(?P<domain>[A-Za-z0-9-]+(?:{_SP}\.{_SP}[A-Za-z0-9-]+)*?"
    rf"{_SP}\.{_SP}(?:{_SPACED_ENDINGS}))(?![\w-])"
)
# The start of an address that the edge of a picture or page cut off: "jane.example@exa"
# or "jane.example@" at the end of a line, and "<jane.exa" where the angle bracket never
# closes.
CUT_EMAIL_RE = re.compile(r"(?m)(?<![\w.+-])[A-Za-z0-9._%+-]{2,}@[A-Za-z0-9.-]*(?=[ \t]*$)")
CUT_BRACKET_RE = re.compile(r"(?m)(?<=<)(?=[0-9._%+-]*[A-Za-z])[A-Za-z0-9._%+-]{4,}(?=[ \t]*$)")


def emails(text: str) -> Iterator[tuple[int, int, str, str]]:
    for m in EMAIL_RE.finditer(text):
        yield m.start(), m.end(), "EMAIL", "regex:email"
    for m in SPACED_EMAIL_RE.finditer(text):
        if any(c in " \t" for c in m.group(0)):
            yield m.start(), m.end(), "EMAIL", "regex:email (spaced out)"
            # If a names.txt handle takes the part before the "@", the whole address loses
            # to it: the rest is offered on its own so it doesn't stay in.
            yield m.start("domain"), m.end("domain"), "EMAIL", "regex:email (spaced out, after the @)"
    for m in CUT_EMAIL_RE.finditer(text):
        if not EMAIL_RE.match(text, m.start()):   # a whole address is the plain detector's
            yield m.start(), m.end(), "EMAIL", "regex:email (cut off)"
    for m in CUT_BRACKET_RE.finditer(text):
        yield m.start(), m.end(), "EMAIL", "regex:email (cut off)"


def phones(text: str) -> Iterator[tuple[int, int, str, str]]:
    for m in PHONE_RE.finditer(text):
        yield m.start(), m.end(), "PHONE", "regex:us-phone"
    for m in OCR_PHONE_RE.finditer(text):
        yield m.start(), m.end(), "PHONE", "regex:us-phone (OCR)"


def driver_licenses(text: str) -> Iterator[tuple[int, int, str, str]]:
    for m in WA_DL_RE.finditer(text):
        yield m.start(), m.end(), "DRIVER-LICENSE", "regex:wa-driver-license"
    for m in WA_DL_GLUED_RE.finditer(text):
        if not WA_DL_RE.fullmatch(m.group(0)):
            yield m.start(), m.end(), "DRIVER-LICENSE", "regex:wa-driver-license (run together)"


# A driver's licence number beside its label on a DOL form ("Driver license/ID card number",
# a power of attorney or a name affidavit). OCR misreads the label ("Drivar Iicense/lD card
# rumber", "licanbe or (D card numbe!") and the number ("QXL|-12-3456"), which is then not in
# WA's WDL format. "D card" counts only after I, l, 1, |, (, [, /, t, f or a space, so "and
# card" is not one; "license number" alone is not one either (a dealer's licence).
_DL_LABEL = re.compile(
    r"(?i)(?<![^\sil1|(\[/tf])D\s*card\b"
    r"|driv[ea]r'?s?\W{0,3}[li1|][il1|]?[cs][ea]n[cs]e"
    r"|(?<![A-Za-z])D\.?\s?L\.?\s*(?:#|no\.?(?![a-z])|num)")
_DL_LIKE = re.compile(r"(?<![A-Za-z0-9|\-\[])[A-Za-z0-9][A-Za-z0-9|\-]{4,20}(?![A-Za-z0-9|\-\]])")
_DOL_FORM_CODE = re.compile(r"(?i)T[DO0][-.]?\d{3}[-.]\d{3}")
_RULE_CITE = re.compile(r"(?i)(?:\b(?:WAC|RCW|CFR|USC|U\.S\.C\.)|§)\s*$")


def driver_licenses_near_label(text: str) -> Iterator[tuple[int, int, str, str]]:
    """A number beside a driver's licence label: on the label's line or the line just above or
    below it, 6 to 16 letters and digits, at least one letter and five digits. Not a DOL form
    code, a rule citation, a phone, a VIN (17), or a WDL number (``driver_licenses`` has it).
    An all-digit licence (some states issue them) is not taken here: beside the phone column
    it can't be told from a phone."""
    seen: set[tuple[int, int]] = set()
    for lab in _DL_LABEL.finditer(text):
        line_start, end = _label_window(text, lab.start(), lab.end())
        start = text.rfind("\n", 0, line_start - 1) + 1 if line_start else 0    # the line above it
        window = text[start:end]
        phones_at = [(m.start(), m.end()) for rx in (PHONE_RE, OCR_PHONE_RE) for m in rx.finditer(window)]
        for m in _DL_LIKE.finditer(window):
            tok = m.group(0)
            chars = re.sub(r"[^A-Za-z0-9]", "", tok)
            if not (6 <= len(chars) <= 16) or sum(c.isdigit() for c in chars) < 5 or not any(c.isalpha() for c in chars):
                continue
            if _DOL_FORM_CODE.fullmatch(tok) or WA_DL_GLUED_RE.search(tok) or _RULE_CITE.search(window[:m.start()]):
                continue
            if any(m.start() < b and a < m.end() for a, b in phones_at):
                continue
            span = (start + m.start(), start + m.end())
            if span not in seen:
                seen.add(span)
                yield span[0], span[1], "DRIVER-LICENSE", "regex:driver-license-near-label"


def ocr_identifiers(text: str) -> Iterator[tuple[int, int, str, str]]:
    """Emails OCR ran together without their @, and a card's last four digits."""
    for m in GLUED_EMAIL_RE.finditer(text):
        yield m.start(), m.end(), "EMAIL", "regex:email (OCR, run together)"
    for m in LAST_FOUR_RE.finditer(text):
        yield m.start("d"), m.end("d"), "CARD", "regex:card last four"


# ── Vehicle identification numbers ─────────────────────────────────────────

# 17 characters, no I, O or Q. Position 9 is a check digit on North American VINs; a
# VIN that fails it is still taken when "VIN" is written just before it.
VIN_RE = re.compile(r"(?<![A-Za-z0-9])(?=[A-HJ-NPR-Z0-9]*\d)(?=[A-HJ-NPR-Z0-9]*[A-HJ-NPR-Z])[A-HJ-NPR-Z0-9]{17}(?![A-Za-z0-9])")
_VIN_LABEL = re.compile(r"(?i)\bV\.?I\.?N\.?\s*(?:no\.?|number|#)?\s*[:#]?\s*$")
_VIN_VALUES = {**{str(d): d for d in range(10)},
               **dict(zip("ABCDEFGH", range(1, 9))), **dict(zip("JKLMN", range(1, 6))), "P": 7, "R": 9,
               **dict(zip("STUVWXYZ", range(2, 10)))}
_VIN_WEIGHTS = (8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2)


def vin_check_digit_ok(vin: str) -> bool:
    total = sum(_VIN_VALUES[c] * w for c, w in zip(vin.upper(), _VIN_WEIGHTS))
    expected = total % 11
    return vin[8].upper() == ("X" if expected == 10 else str(expected))


def vins(text: str) -> Iterator[tuple[int, int, str, str]]:
    for m in VIN_RE.finditer(text):
        if vin_check_digit_ok(m.group(0)) or _VIN_LABEL.search(text[max(0, m.start() - 20):m.start()]):
            yield m.start(), m.end(), "VIN", "regex:vin"


# A VIN that OCR garbled (a letter misread, one character dropped, a space inserted) is no
# longer 17 clean characters, so VIN_RE misses it. Next to a "VIN" label it is still a VIN:
# repair orders print the label in a header row with the value under it, or after it.
_VIN_WORD = re.compile(r"(?<![A-Za-z])V\.?I\.?N(?![A-Za-z])\.?(?:\s*(?:no\.?|number|#))?\s*[:#]?", re.I)
_VIN_LIKE = re.compile(r"(?<![A-Za-z0-9])[A-Z0-9]{5,}(?: [A-Z0-9]{1,6})?(?![A-Za-z0-9])")


def _label_window(text: str, a: int, b: int) -> tuple[int, int]:
    """From the start of the label's line to the end of the line after it."""
    start = text.rfind("\n", 0, a) + 1
    end = text.find("\n", b)
    if end < 0:
        return start, len(text)
    nxt = text.find("\n", end + 1)
    return start, len(text) if nxt < 0 else nxt


def vins_near_label(text: str) -> Iterator[tuple[int, int, str, str]]:
    for lab in _VIN_WORD.finditer(text):
        start, end = _label_window(text, lab.start(), lab.end())
        for m in _VIN_LIKE.finditer(text, start, end):
            chars = m.group(0).replace(" ", "")
            # A title prints the owner's address beside the VIN; run together by OCR it has a
            # VIN's length ("1234FAKEWOODPLUNIT5", "SEATTLEWA98105"). That is an address.
            if CAPS_GLUED_ADDRESS_RE.fullmatch(chars) or _GLUED_CITY_ZIP.fullmatch(chars):
                continue
            if (13 <= len(chars) <= 18 and any(c.isdigit() for c in chars)
                    and sum(c.isalpha() for c in chars) >= 4 and not lab.start() <= m.start() < lab.end()):
                yield m.start(), m.end(), "VIN", "regex:vin-near-label"


# ── Licence plates ─────────────────────────────────────────────────────────

# A plate identifies the registered owner as surely as a VIN. Only taken next to a label:
# on the label's line, or first on the next line when the label ends its line. "License
# No." right after "driver('s)" is a driver's licence, which other detectors handle.
_PLATE_LABEL = re.compile(
    r"(?i)(?<![A-Za-z])(?:license\s*plate(?:\s*(?:no\.?|number|#))?|lic(?:ense)?\.?\s*(?:no\.?|number|#)"
    r"|plate\s*(?:no\.?|number|#)?|tag\s*(?:no\.?|number|#))(?:(?<=[#.])|(?![A-Za-z]))\s*[:#]?"
)
_PLATE_LIKE = re.compile(r"(?<![A-Za-z0-9-])(?=[A-Z0-9 -]*\d)(?=[A-Z0-9 -]*[A-Z])[A-Z0-9]{1,4}[- ]?[A-Z0-9]{2,5}(?![A-Za-z0-9-])")


def plates(text: str) -> Iterator[tuple[int, int, str, str]]:
    for lab in _PLATE_LABEL.finditer(text):
        if re.search(r"(?i)driver'?s?\W{0,3}$", text[max(0, lab.start() - 12):lab.start()]):
            continue
        line_end = text.find("\n", lab.end())
        line_end = len(text) if line_end < 0 else line_end
        m = _PLATE_LIKE.match(text, lab.end() + (len(text[lab.end():line_end]) - len(text[lab.end():line_end].lstrip())))
        if m is None and not text[lab.end():line_end].strip() and line_end < len(text):
            nxt = line_end + 1
            nxt += len(text[nxt:]) - len(text[nxt:].lstrip(" \t"))
            m = _PLATE_LIKE.match(text, nxt)
        chars = m.group(0).replace(" ", "").replace("-", "") if m else ""
        if 5 <= len(chars) <= 8 and any(c.isdigit() for c in chars) and any(c.isalpha() for c in chars):
            yield m.start(), m.end(), "PLATE", "regex:licence-plate"


ALL = (handles, addresses, dates_of_birth, tickets, emails, phones, driver_licenses, driver_licenses_near_label, vins,
       vins_near_label, plates, ocr_identifiers)


# ── Display names in email headers ─────────────────────────────────────────

# 'From: "Example, Jane (J.)" <jane@x.com>': the model often takes only one half of a
# "Last, First" name. The display name is a person unless it reads as a business; the
# detector decides that, since it needs the English word list.
_HEADER_LINE = re.compile(r"(?im)^[ \t>*]*(?:from|to|cc|bcc|reply-to|sender|on behalf of)[ \t]*:[ \t]*(?P<rest>[^\n]+)")
_DISPLAY_NAME = re.compile(
    r'"(?P<q>[^"\n]{2,80})"[ \t]*<[^<>\n]*@[^<>\n]*>|(?P<u>[^"<>,;:\n@]{2,60}?)[ \t]*<[^<>\n]*@[^<>\n]*>'
)


def header_display_names(text: str) -> Iterator[tuple[int, int, str]]:
    for h in _HEADER_LINE.finditer(text):
        for m in _DISPLAY_NAME.finditer(text, h.start("rest"), h.end("rest")):
            group = "q" if m.group("q") else "u"
            a, b = m.span(group)
            while a < b and not text[a].isalnum():
                a += 1
            while b > a and not (text[b - 1].isalnum() or text[b - 1] in ".)"):
                b -= 1
            if b - a >= 2:
                yield a, b, text[a:b]


# ── Form fields on OCR'd paper forms ───────────────────────────────────────

# "NAME  Jane Exampel" on a sales slip: the model can't read a misspelled name, but the
# label says what it is. Taken when the label has a colon, or is in capitals inside
# OCR'd text (forms print labels in capitals; OCR drops the colon).
FORM_LABEL_RE = re.compile(
    r"(?m)^[ \t]*(?P<label>(?i:customer[ \t]*name|customer|name|street[ \t]*address|address|street))"
    r"(?P<sep>[ \t]*:|[ \t]+)[ \t]*(?P<rest>[^\n]*[^\s])"
)


def form_fields(text: str, ocr: list[tuple[int, int]]) -> Iterator[tuple[int, int, str, str]]:
    for m in FORM_LABEL_RE.finditer(text):
        label = m.group("label")
        in_ocr = any(a <= m.start() < b for a, b in ocr)
        if ":" not in m.group("sep") and not (label.isupper() and in_ocr):
            continue
        rest = m.group("rest")
        if not re.search(r"[^\W\d_]{2}", rest) or re.fullmatch(r"\[[^\]]*\]", rest.strip()):
            continue
        low = label.lower()
        category = "ADDRESS" if ("address" in low or low.startswith("street")) else "PERSON"
        yield m.start("rest"), m.end("rest"), category, f"form label ({' '.join(label.split())})"


# ── Addresses OCR ran together in capitals ─────────────────────────────────

# A printed title or registration, OCR'd, can lose every space: "1234FAKEWOODPLUNIT5
# SEATTLEWA98105-4321". In capitals there are no word breaks to go by, so this is only
# tried inside OCR'd text, the street name must be letters only, and the suffix must end
# the run (or be followed by a unit number).
_CAPS_SUFFIX = "|".join(sorted({s.upper() for s in _SUFFIXES}, key=len, reverse=True))
CAPS_GLUED_ADDRESS_RE = re.compile(
    rf"(?<![A-Za-z0-9])\d{{2,6}}(?:NE|NW|SE|SW|[NSEW])??[A-Z]{{3,20}}?(?:{_CAPS_SUFFIX})"
    rf"(?:(?:NE|NW|SE|SW|[NSEW])(?![A-Za-z]))?"
    rf"(?:(?:UNIT|APT|APARTMENT|STE|SUITE|RM|ROOM|#)#?[A-Z0-9-]{{1,6}})?(?![A-Za-z0-9])"
)
_STATE2 = r"(?:A[LKZR]|C[AOT]|D[EC]|FL|GA|HI|I[ADLN]|K[SY]|LA|M[EDAINSOT]|N[EVHJMYCD]|O[HKR]|PA|RI|S[CD]|T[NX]|UT|V[TA]|W[AVIY])"
# "SEATTLEWA98105-4321": the city glued to the state and a ZIP+4. The ZIP+4 goes.
CAPS_GLUED_ZIP4_RE = re.compile(rf"(?<=[A-Z]{{3}}){_STATE2}(?P<zip>\d{{5}}-\d{{4}})(?![\d-])")
_GLUED_CITY_ZIP = re.compile(rf"[A-Z]{{3,}}{_STATE2}\d{{5}}")


# A licence card or a title application, OCR'd: the street runs on into the city, state and
# ZIP ("1234NFAKERSTFAKERTONWA98000"), the house number into the field label before it
# ("B1234NFAKERST"), or a leading 5 is read as S ("S234NFAKERST"). The street part goes; the
# city, state and five-digit ZIP stay, as everywhere else.
CAPS_STREET_RUN_ON_RE = re.compile(
    rf"(?<![0-9])[0-9S]\d{{2,5}}(?:NE|NW|SE|SW|[NSEW])?[A-Z]{{3,20}}?(?:{_CAPS_SUFFIX})"
    rf"(?=[A-Z]{{3,30}}?{_STATE2}\d{{5}}(?!\d)|[^A-Za-z0-9]|$)"
)


def capitals_addresses(text: str, ocr: list[tuple[int, int]]) -> Iterator[tuple[int, int, str, str]]:
    for start, end in ocr:
        seen = []
        for m in CAPS_GLUED_ADDRESS_RE.finditer(text, start, end):
            seen.append(m.span())
            yield m.start(), m.end(), "ADDRESS", "regex:street-address (capitals, run together)"
        for m in CAPS_STREET_RUN_ON_RE.finditer(text, start, end):
            if not any(a <= m.start() < b for a, b in seen):
                yield m.start(), m.end(), "ADDRESS", "regex:street-address (capitals, run on, OCR)"
        for m in CAPS_GLUED_ZIP4_RE.finditer(text, start, end):
            yield m.start("zip"), m.end("zip"), "ADDRESS", "regex:zip+4 (run together)"



# For check only (never redacted by a run on its own): a street OCR ran together and glued to
# what stood around it, with no city, state and ZIP after it to confirm it ("B1234NFAKERWAYCOLB").
# Looser than the patterns above, so it can catch a part number that ends in "RD" or "ST"; check
# lists what it finds in names.txt, where the user comments out what isn't an address.
_LOOSE_STREET_SUFFIX = (r"(?:STREET|AVENUE|DRIVE|COURT|PLACE|ROAD|LANE|LOOP|BLVD|PKWY|HWY|CIR|TER|TRL|"
                        r"WAY|AVE|ST|RD|LN|DR|CT|PL)")
GLUED_STREET_RE = re.compile(
    rf"(?<![^\s])[A-Z]?(?P<street>[0-9S]\d{{2,4}}(?:NE|NW|SE|SW|[NSEW])?[A-Z]{{3,20}}?{_LOOSE_STREET_SUFFIX})"
    rf"(?=[A-Z]{{0,8}}(?![A-Za-z0-9]))")


def glued_streets(text: str, ocr: list[tuple[int, int]]) -> Iterator[tuple[int, int, str, str]]:
    """A run-together street in OCR text, for check. Yields the street part only."""
    for start, end in ocr:
        for m in GLUED_STREET_RE.finditer(text, start, end):
            yield m.start("street"), m.end("street"), "ADDRESS", "regex:street (run together, glued, OCR; check only)"


# ── Leftover long numbers (for "possible misses", not redacted) ────────────

LONG_NUMBER_RE = re.compile(r"(?<![\w.])\d[\d -]{4,}\d(?![\w.])")


def long_numbers(text: str) -> Iterator[tuple[int, int]]:
    for m in LONG_NUMBER_RE.finditer(text):
        if sum(c.isdigit() for c in m.group(0)) >= 6:
            yield m.start(), m.end()


# ── A value already known, wherever and however it is written ──────────────

DIGIT_CATEGORIES = frozenset({"PHONE", "SSN", "CARD"})
# What OCR leaves inside a long identifier: one mark between two of its characters, never a
# line break (known_value_regex).
_BREAK = r"[ .,\-]?"


def _breakable(tokens: list[str]) -> bool:
    """A value of one word of ten or more characters with a digit in it: a VIN, an account or
    licence number. Its copies may be broken anywhere by a stray mark. A word without digits
    is a word, and a shorter value stays exact."""
    return len(tokens) == 1 and len(tokens[0]) >= 10 and any(c.isdigit() for c in tokens[0])


def known_value_regex(value: str, category: str, min_chars: int = 3) -> re.Pattern | None:
    """Every copy of a known value: any case, up to three punctuation or space characters
    between its words. "1234 Fakewood Ave NE" also finds "1234 FAKEWOOD AVE. NE" and
    "1234 fakewood ave ne". A phone, SSN or card number matches on its digits. A long
    identifier of one word with digits in it (a VIN) also matches with one space, period,
    comma or hyphen between two of its characters, as OCR breaks it. None for a value too
    short to look for: fewer than seven digits, or fewer than ``min_chars`` letters and
    digits."""
    if category in DIGIT_CATEGORIES:
        digits = re.sub(r"\D", "", value)
        if len(digits) < 7:
            return None
        return re.compile(r"(?<!\d)" + r"[\s().-]{0,3}".join(digits) + r"(?!\d)")
    tokens = re.findall(r"[^\W_]+", value)
    if not tokens or sum(len(t) for t in tokens) < min_chars:
        return None
    if _breakable(tokens):
        # A long identifier OCR broke with a stray mark ("1FAKE2345.6XY78901", a VIN read off a
        # title form): one space, period, comma or hyphen may stand between two of its characters.
        body = _BREAK.join(re.escape(c) for c in tokens[0])
    else:
        body = r"[\W_]{0,3}".join(re.escape(t) for t in tokens)
    if len(tokens) == 1 and len(tokens[0]) >= 8 and re.search(r"\d", value) and re.search(r"[^\W\d_]", value):
        # A run-together form with letters and digits ("1234NFAKERST") is how OCR leaves an
        # address on a form, glued to what stood beside it ("B1234NFAKERST"): look inside words.
        return re.compile(body, re.I)
    return re.compile(rf"(?<![^\W_]){body}(?![^\W_])", re.I)


# İ and ı match "i" under re.IGNORECASE but don't casefold to it; ſ and the Kelvin sign are
# here to say the same of "s" and "k" in one place (casefold handles those two already).
_FOLD_EXTRA = str.maketrans({"İ": "i", "ı": "i", "ſ": "s", "K": "k"})


def fold(text: str) -> str:
    """``text`` with case taken out the way ``re.IGNORECASE`` ignores it: two strings a
    case-insensitive pattern treats as the same fold to the same string (tests/test_reuse.py
    checks that against Python's own table). For a cheap "can this text hold that word at
    all" test before a regex is run over it. Lengths can change: not for offsets."""
    return text.translate(_FOLD_EXTRA).casefold()


def longest_word(value: str, category: str = "") -> str:
    """The longest word of a known value, folded: a text whose ``fold`` doesn't hold it has
    no match of ``known_value_regex(value, category)``, so the regex need not be run over it.
    "" for a value matched on its digits (a phone, SSN or card number), which has no such
    word: every text is searched."""
    if category in DIGIT_CATEGORIES:
        return ""
    words = re.findall(r"[^\W_]+", value)
    if _breakable(words):
        return ""          # a copy may be broken anywhere (known_value_regex): every text is searched
    return fold(max(words, key=len)) if words else ""
