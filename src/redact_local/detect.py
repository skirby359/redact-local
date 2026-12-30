"""Find what to redact in a piece of text.

Sources, from highest priority to lowest when two overlap:

1. names.txt emails, handles and phone numbers
2. structured identifiers: Presidio (email, phone, SSN, driver licence, card,
   IBAN, IP) and our regexes (handles, profile URLs, addresses, DOB, tickets)
3. names.txt names and their variants
4. person names from spaCy (via Presidio)

Then, for everything except names.txt matches:
- anything inside a keep-list term is dropped (and reported as kept);
- anything inside a protected citation or case number is dropped;
- in court-records, a name right after "Judge"/"Hon."... or on a WSBA line is kept.
Inside a protected citation, even names.txt matches are left alone, because
the profile says citations are never redacted.

Organizations, places, dates and nationalities are found too but kept unless
the profile's ``redact`` list includes them. They are listed in review.html.
"""

from __future__ import annotations

from redact_local import netguard

netguard.install()

import bisect  # noqa: E402
import hashlib  # noqa: E402
import json  # noqa: E402
import logging  # noqa: E402
import re  # noqa: E402
from dataclasses import dataclass, field  # noqa: E402
from pathlib import Path  # noqa: E402

from redact_local import citations, names, patterns  # noqa: E402
from redact_local.config import (  # noqa: E402
    Profile, flexible_term_body, flexible_term_regex, normalize_term, term_is_case_sensitive,
)
from redact_local.errors import SafeError  # noqa: E402
from redact_local.extract import PICTURE_END, PICTURE_HEAD  # noqa: E402

for _name in ("presidio-analyzer", "presidio-anonymizer", "spacy", "decision_process"):
    logging.getLogger(_name).setLevel(logging.ERROR)

log = logging.getLogger("redact_local.detect")   # the pipeline sends this to the private run.log

# What the model pass yields for a text (``Engine._model_pass``): the spaCy/Presidio
# detections, the names in capitals the model finds once they are recased, and the tokens
# "possible misses" are built from. A run keeps it per text in ``_redact\cache\model\``
# (``Engine._model``), keyed by this number, the text, the model and library versions, the
# score threshold, the keep list and the common-words list. names.txt is NOT in the key and
# nothing in the model pass may read it: a new name must reach every file on the next run,
# and it does, because everything that reads names.txt runs on every text, every time.
#
# BUMP IT ON PURPOSE, in the same commit, whenever a change makes the model pass yield
# something else for the same text and settings: ``_model_pass``, ``_capitals_names``,
# ``_chunks``, ``_analyzer`` (the recognizers, the label mapping), ``english_words``,
# ``PRESIDIO_ENTITIES``, or what ``_ordinary`` and ``on_keep_list`` answer for the same
# lists. A stale entry could hide a detection the new code would make. Every matter then
# runs the model over its files again, once. tests/test_reuse.py pins the source of those
# functions to this number, so a change to one of them fails a test until this is looked at.
#
# 1: the model pass as first split out of ``Engine.analyze``.
DETECT_SCHEMA = 1

PRESIDIO_ENTITIES = {
    "PERSON": "PERSON",
    "EMAIL_ADDRESS": "EMAIL",
    "PHONE_NUMBER": "PHONE",
    "US_SSN": "SSN",
    "US_DRIVER_LICENSE": "DRIVER-LICENSE",
    "CREDIT_CARD": "CARD",
    "IBAN_CODE": "IBAN",
    "IP_ADDRESS": "IP",
    "LOCATION": "LOCATION",
    "ORGANIZATION": "ORG",
    "DATE_TIME": "DATE",
    "NRP": "NRP",
}
POLICY_CATEGORIES = {"LOCATION", "ORG", "DATE", "NRP"}
# Categories a keep-list term can shield (emails and phones are added where it's
# used). Government and payment IDs are removed even inside a keep-list term.
# What a citation shields is decided by _shields().
SHIELDABLE = {"PERSON", "NAME", "ADDRESS", "TICKET", "DRIVER-LICENSE", "HANDLE", *POLICY_CATEGORIES}

P_NAMES_STRUCT, P_STRUCT, P_NAMES, P_PERSON, P_ABOVE_ADDRESS, P_POLICY = 100, 80, 70, 50, 40, 10

_NER_MAPPING = {
    "PERSON": "PERSON", "PER": "PERSON", "NORP": "NRP", "FAC": "LOCATION", "LOC": "LOCATION",
    "GPE": "LOCATION", "ORG": "ORGANIZATION", "DATE": "DATE_TIME", "TIME": "DATE_TIME",
}
_CHUNK = 100_000
# "Jane's", "Mary-Kate's": a capitalized word with a possessive 's.
_POSSESSIVE = re.compile(r"(?<![^\W\d_])([A-Z][^\W\d_]+(?:-[A-Z][^\W\d_]+)?)['’]s(?![^\W\d_])")
_IRREGULAR_PLURALS = {"children": "child", "women": "woman", "men": "man", "people": "person"}
_OCR_MARK = re.compile(r"^\[OCR\]\n", re.M)
# Text OCR'd from a picture on a PDF text page or in a Word file, and where it can end: its end
# marker (a Word file goes on with typed text), the next picture, PDF page or attached file (a
# PDF page's pictures come after its text layer), or the end. The end marker comes first.
_PICTURE_MARK = re.compile("^" + re.escape(PICTURE_HEAD) + r"\n", re.M)
_PICTURE_ENDS = ("\n" + PICTURE_END, "\n" + PICTURE_HEAD, "\n--- page ", "\n--- attached file ")
_WORD = re.compile(r"[^\W\d_]+")
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")
# A word in capitals, three letters or more ("EXAMPLE", "O'BRIEN"): not "WA", "LLC" is fine.
_CAPS_WORD = re.compile(r"(?<![^\W_])[A-Z][A-Z'’-]*[A-Z](?![^\W_])(?<=[A-Z'’-]{3})")

# First names that are also ordinary English words. The model often reads them as the word
# ("Will" the verb, "Hope" the noun), and "Possible misses" skips ordinary words, so a lone
# "Will" could be left in without a flag. These get position rules (_word_name_position).
# Left out on purpose: months and weekdays, and names that here usually mean a place or a
# company (Chase, Pierce, Mason, King).
WORD_NAMES = frozenset("""
    amber art autumn barb belle bill bob bonnie brook bud buddy candy carol carter charity chip
    chuck clay cliff colt daisy dale dawn dean destiny don drew duke earl ed eve faith fern flora
    frank gale gene ginger glen grace grant guy hank harmony hazel heather herb holly hope hunter
    iris ivy jack jade jasmine jay jean joe joy lark laurel lily mark max melody mercy miles misty
    nan nick olive opal pat patience pearl peg penny piper randy raven ray reed rex rich rob robin
    rod rose rowan ruby rusty ruth sage sally sandy sue summer sunny ted terry tom victor violet
    wade warren will willow woody wren
""".split())
_WORD_NAME_RE = re.compile(r"(?<![^\W\d_])[A-Z][a-z]+(?![^\W\d_])")
# Words that make an email display name a business, not a person ("Example Auto Repair").
_BUSINESS_WORDS = frozenset("""
    inc llc pllc lllp llp ltd lp co corp corporation company group services service support team
    notifications notification noreply reply news newsletter digital media law legal office offices
    department dept auto automotive repair brake brakes bank credit union store shop customer care
    sales billing info admin help desk center centre clinic hospital school university college
    county city state court clerk agency the of and
""".split())
# The word, not the name: "the Bill", "a Grant Deed", "Last Will and Testament".
_NOT_NAME_BEFORE = {
    "the", "a", "an", "this", "that", "these", "those", "any", "each", "every", "no", "some",
    "our", "your", "his", "her", "their", "its", "my", "last",
}
_NOT_NAME_AFTER = re.compile(
    r"[ \t]*(?:\d|of\b|(?:County|City|Street|St|Avenue|Ave|Road|Rd|Drive|Dr|Lane|Ln|Way|Boulevard|Blvd"
    r"|Court|Ct|Park|River|Creek|Lake|Mountain|Valley|Bay|Island|Bank|Hall|School|College|University"
    r"|Hospital|Center|Centre|Deed|Garden|Gardens|Program|Fund|Act|Agreement|Foundation|Group|Inc|LLC"
    r"|Corp|Company)\b)"
)
# A count right before it: "60,000 Miles", "3 Grant Deeds". Not a list number ("1. Will").
_COUNT_BEFORE = re.compile(r"\d(?:[\d,.]*\d)?[ \t]+$")
_SPEECH_AFTER = re.compile(
    r"[ \t]+(?:said|says|wrote|writes|called|calls|asked|asks|told|tells|replied|replies|emailed|texted"
    r"|mentioned|agreed|confirmed|explained|noted)\b"
)
_LINE_START = re.compile(r"^[ \t>]*(?:(?:[-*•–]|\d+[.)])[ \t]*)?$")
_CLOSING = re.compile(
    r"^[ \t>]*(?:thanks|thank you|many thanks|best|best regards|regards|kind regards|warm regards"
    r"|sincerely|yours(?: truly| sincerely)?|cheers|cordially|respectfully|take care|all the best)[ \t,.!]*$",
    re.I,
)


# Words a name field never holds: with one of these, what follows a form label is a sentence
# ("CUSTOMER SIGNATURE itemized in this invoice", "NAME OF YOUR BANK"), not a name.
_FUNCTION_WORDS = frozenset("""
    a an the of to and or for in on by is are was be if it as at with from not no any all this that
    these those you your yours we us our i my me he she they them their his her its may must shall
    will can do does did has have had per via
""".split())
_FORM_NAME_MAX_WORDS = 5
_TOKEN = re.compile(r"\S+")


def form_name_span(text: str, start: int, end: int, ordinary, on_keep_list) -> tuple[int, int] | None:
    """The name in what follows a NAME or CUSTOMER label (``patterns.form_fields``), or None.

    The label only says a name may follow. On a scanned invoice the rest of the line can be a
    paragraph of terms, and all of it used to be redacted as one "person". Taken now: the
    words from the start that can be a name, five at most. A word ends the name when it has a
    digit, is a function word ("of", "your"), is a keep-list term, ends in a colon (the next
    label), or starts in lower case. An ordinary word alone ("SIGNATURE", "Page")
    is no name; two or more are kept ("MARK PRICE"), since some names are made of them.

    ``ordinary(word)`` and ``on_keep_list(word)`` are the engine's word tests."""
    words: list[tuple[int, int, str]] = []
    for m in _TOKEN.finditer(text, start, end):
        tok = m.group(0)
        core = tok.strip(".,;:'’\"()")
        if (not core or tok.endswith(":") or not all(c.isalpha() or c in "'’-." for c in core)
                or not core[0].isalpha() or core.lower() in _FUNCTION_WORDS or on_keep_list(core)
                or not core[0].isupper()):
            break
        words.append((m.start(), m.end(), core))
        if len(words) == _FORM_NAME_MAX_WORDS or tok.endswith((";", ".")) and len(core) > 2:
            break
    if not words:
        return None
    if len(words) == 1 and ordinary(words[0][2]):
        return None
    a, b = _trim(text, words[0][0], words[-1][1])
    return (a, b) if b > a else None


def ocr_person_core(text: str, start: int, end: int) -> tuple[int, int]:
    """A name the model found in OCR'd text, without what the OCR ran into its ends: a number
    or a timestamp ("Fakerton on2031-01-0209:15:00PST" -> "Fakerton"), or a stray letter or
    two in lower case ("Fakerton e"). Only whole words at the ends go, and only these: all
    digits and punctuation, four or more digits, or one or two lower-case letters. The span
    may come back empty."""
    toks = [m.span() for m in _TOKEN.finditer(text, start, end)]

    def noise(a: int, b: int) -> bool:
        tok = text[a:b]
        digits = sum(c.isdigit() for c in tok)
        if digits >= 4 or not any(c.isalpha() for c in tok):
            return True
        core = tok.strip(".,;:'’\"()")
        return core.isalpha() and core.islower() and len(core) <= 2

    while toks and noise(*toks[-1]):
        toks.pop()
    while toks and noise(*toks[0]):
        toks.pop(0)
    if not toks:
        return start, start
    return _trim(text, toks[0][0], toks[-1][1])


def typed_person_core(text: str, start: int, end: int) -> tuple[int, int]:
    """A name the model found in typed text, without a number run into its ends ("Fakerton
    2031-01-02" -> "Fakerton"); empty if it is only scraps of one or two lower-case letters
    ("de", "la el"), which is what a text layer that splits its words apart gives the model.

    Less than ``ocr_person_core`` takes off: typed text is read as written, so a stray
    lower-case letter or a name typed in lower case ("lily wu") stays."""
    toks = [m.span() for m in _TOKEN.finditer(text, start, end)]

    def number(a: int, b: int) -> bool:
        tok = text[a:b]
        return sum(c.isdigit() for c in tok) >= 4 or not any(c.isalpha() for c in tok)

    def scrap(a: int, b: int) -> bool:
        core = text[a:b].strip(".,;:'’\"()")
        return core.isalpha() and core.islower() and len(core) <= 2

    while toks and number(*toks[-1]):
        toks.pop()
    while toks and number(*toks[0]):
        toks.pop(0)
    if not toks or all(scrap(*t) for t in toks):
        return start, start
    return _trim(text, toks[0][0], toks[-1][1])


# Words that label a party or a field on a form, which the model sweeps into the name beside
# them ("Quentin Fakerton Co-Buyer", "Purchaser QUENTIN FAKERTON Phone"). Left out: labels that
# are also surnames often enough to matter (Sellers, Lender, Street).
PERSON_LABELS = frozenset("""
    buyer buyers co-buyer co-buyers cobuyer purchaser purchasers co-purchaser seller dealer creditor
    seller-creditor lienholder lessee lessor borrower co-borrower cosigner co-signer applicant
    co-applicant guarantor owner owners co-owner salesperson salesman customer witness notary
    name address phone telephone tel cell mobile fax email e-mail signature signatures sign signs
    signed initials date dated title printed
""".split())


def _is_label(token: str) -> bool:
    t = token.strip(".,;:*#()[]\"'“”").lower()
    for end in ("'s", "’s"):
        if t.endswith(end):
            t = t[: -len(end)]
    parts = [p for p in t.split("/") if p]
    return bool(parts) and all(p in PERSON_LABELS for p in parts)


def person_label_core(text: str, start: int, end: int) -> tuple[int, int]:
    """A name the model found, without the form labels at its ends ("Buyer Quentin Fakerton
    Co-Buyer" -> "Quentin Fakerton"), so it gets the same placeholder and names.txt line as
    the name alone. A label comes off only while two words of the name are left ("Kimiko
    Date" stays whole). Empty if the span is only labels ("Purchaser's Signature")."""
    toks = [m.span() for m in _TOKEN.finditer(text, start, end)]
    if toks and all(_is_label(text[a:b]) for a, b in toks):
        return start, start
    while len(toks) > 2 and _is_label(text[slice(*toks[-1])]):
        toks.pop()
    while len(toks) > 2 and _is_label(text[slice(*toks[0])]):
        toks.pop(0)
    return _trim(text, toks[0][0], toks[-1][1]) if toks else (start, start)


def _word_name_position(text: str, a: int, b: int) -> bool | None:
    """Whether the capitalized word at text[a:b] sits where a name goes.

    True: after a greeting or header label ("Hi Will,", "From: Will"), mid-sentence
    ("Bill and Will said"), at a sentence start when a comma or a "said"-type verb follows
    ("Will, please...", "Hope wrote..."), or alone on the line after a closing ("Best,\\nHope").
    False: the ordinary word ("Will you...", "Hope this helps", "the Bill of Sale",
    "Grant County"). None: alone on a line with no closing above, so it can't be told.
    """
    line_start = text.rfind("\n", 0, a) + 1
    line_end = text.find("\n", b)
    line_end = len(text) if line_end < 0 else line_end
    before, after = text[line_start:a], text[b:line_end]
    if _LINE_START.match(before) and not after.strip(" \t.,!"):
        return True if _CLOSING.match(_line_above(text, line_start)) else None
    if _COUNT_BEFORE.search(before):
        return False
    if _NOT_NAME_AFTER.match(after):
        return False
    prev_word = re.search(r"([^\W\d_]+)[^\w\n]*$", before)
    if prev_word and prev_word.group(1).lower() in _NOT_NAME_BEFORE:
        return False
    stripped = before.rstrip(" \t\"'“‘(")
    if _LINE_START.match(before) or stripped.endswith((".", "!", "?")):
        return after.startswith(",") or bool(_SPEECH_AFTER.match(after))
    return True


# ── Cyrillic names ─────────────────────────────────────────────────────────
# The English model doesn't find names in Russian, Ukrainian or Belarusian text. In those
# languages only proper nouns are capitalized mid-sentence, so capitalization does most of
# the work: two or more capitalized words together, a common first name in any case form,
# or a surname or patronymic ending. Places caught this way are cosmetic over-redaction.

# Common first names and short forms. Left out on purpose: names that are ordinary words
# (Вера, Надежда, Любовь, Роман, Лев, Слава, Роза, Лилия, Мила, Люба, Майя, Тёма).
_CYR_GIVEN = """
    александр алексей анатолий андрей антон аркадий арсений артём артур богдан борис вадим валентин
    валерий василий вениамин виктор виталий владимир владислав всеволод вячеслав геннадий георгий
    герман глеб григорий давид даниил данила денис дмитрий евгений егор елисей ефим захар иван игорь
    илья иннокентий кирилл константин леонид максим марат марк матвей мирон михаил никита николай
    олег павел пётр платон родион ростислав руслан рустам савелий святослав семён сергей станислав
    степан тимофей тимур тихон фёдор филипп эдуард эльдар юрий яков ян ярослав альберт камиль ринат
    александра алёна алина алиса алла анастасия ангелина анна антонина арина валентина валерия
    варвара василиса вероника виктория галина дарья диана дина ева евгения екатерина елена
    елизавета жанна зинаида злата зоя инна ирина карина кира кристина ксения лариса лидия людмила
    маргарита марина мария милана нина оксана олеся ольга полина раиса светлана снежана софия софья
    стефания таисия тамара татьяна ульяна эвелина эльвира юлия яна
    саша лёша андрюша боря вадик валера вася витя вова володя влад гена гоша гриша дима женя жора
    ваня костя лёня макс миша коля паша петя рома серёжа стас стёпа федя юра яша настя аня катя
    лена лиза маша наташа оля света соня таня юля ира даша ксюша люда галя варя вика валя надя даня
    олександр олексій андрій анатолій василь віктор віталій володимир дмитро євген ігор микола
    михайло остап павло петро сергій тарас юрій олена ірина наталія наталя тетяна ганна катерина
    світлана леся соломія христина аляксандр аляксей уладзімір сяргей мікола святлана
"""
# Case endings, so "Тимофею", "Анны", "Сергею" match "Тимофей", "Анна", "Сергей".
_CYR_ENDINGS = ("", "а", "я", "у", "ю", "ом", "ем", "е", "ы", "и", "і", "ой", "ей", "ою", "ею")
_CYR_STEM_EXTRA = {"павел": "павл", "пётр": "петр"}  # the vowel drops: Павла, Петра


def _cyr_norm(word: str) -> str:
    return word.lower().replace("ё", "е")


def _cyr_given_forms() -> frozenset[str]:
    forms = set()
    for name in _CYR_GIVEN.split():
        n = _cyr_norm(name)
        stems = {n[:-1] if n[-1] in "аяйьоі" else n, _cyr_norm(_CYR_STEM_EXTRA.get(name, n))}
        forms.add(n)
        forms.update(s + e for s in stems for e in _CYR_ENDINGS)
    return frozenset(forms)


CYR_GIVEN_FORMS = _cyr_given_forms()
_CYR_UP = "А-ЯЁЄІЇҐЎ"
_CYR_LOW = "а-яёєіїґў"
_CYR_CAP_WORD = re.compile(rf"(?<![^\W\d_])[{_CYR_UP}][{_CYR_LOW}ʼ'’]+(?:-[{_CYR_UP}][{_CYR_LOW}ʼ'’]+)?(?![^\W\d_])")
_CYR_PATRONYMIC = re.compile(r"(?:ович|евич|ьич|инич)(?:а|у|ем|е)?$|(?:овн|евн|ичн)(?:а|ы|е|у|ой)$")
_CYR_SURNAME = re.compile(
    r"(?:ов|ев|ин|ын)(?:а|у|ым|ой|е|ых|ыми|ы)?$|(?:ск|цк)(?:ий|ая|ого|ому|им|ом|ой|ую|ие|их)$|(?:енко|чук|юк|ук)$"
)
# Places with a surname ending that come up often enough to spare.
_CYR_PLACES = frozenset("киев ростов саратов берлин пекин харьков чернигов псков тамбов кишинев иваново".split())


def _cyr_initial(text: str, a: int) -> bool:
    """True if a sentence (or line) starts at text[a]."""
    i = a - 1
    while i >= 0 and text[i] in " \t«»\"'„“”(—–-":
        i -= 1
    return i < 0 or text[i] in "\n.!?…"


def _cyr_name_like(word: str, initial: bool) -> bool:
    w = _cyr_norm(word)
    if w in CYR_GIVEN_FORMS or _CYR_PATRONYMIC.search(w):
        return True
    head = w.split("-")[0]
    place = any(head.startswith(p) and len(head) - len(p) <= 2 for p in _CYR_PLACES)  # "Киеве", "Ростова"
    return not initial and bool(_CYR_SURNAME.search(w)) and not place


_CYR_LETTER = re.compile(rf"[{_CYR_UP}{_CYR_LOW}]")
_ANY_WORD = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)*")


def model_person_parts(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """A name the English model found in Cyrillic text, cut down to what can be a name.

    The model can't read Cyrillic and tags lowercase words too ("ответил Тимофею"). Kept:
    capitalized words, except one that starts a sentence without looking like a name
    ("Привет"); a surname ending counts there, since the model agrees it is a name.
    """
    keep = []
    for m in _ANY_WORD.finditer(text, start, end):
        w = m.group(0)
        if not w[0].isupper() or (w.isupper() and len(w) > 1):
            continue
        if _CYR_LETTER.search(w) and _cyr_initial(text, m.start()) and not _cyr_name_like(w, False):
            continue
        if keep and text[keep[-1][1]:m.start()] == " ":
            keep[-1] = (keep[-1][0], m.end())
        else:
            keep.append(m.span())
    return keep


def cyrillic_names(text: str) -> list[tuple[int, int]]:
    """Spans of likely personal names in Cyrillic text."""
    words = list(_CYR_CAP_WORD.finditer(text))
    runs: list[list[re.Match]] = []
    for m in words:
        if runs and text[runs[-1][-1].end():m.start()] == " ":
            runs[-1].append(m)
        else:
            runs.append([m])
    out = []
    for run in runs:
        first = run[0]
        initial = _cyr_initial(text, first.start())
        if len(run) >= 2:
            ls = text.rfind("\n", 0, first.start()) + 1
            le = text.find("\n", run[-1].end())
            line = text[ls:len(text) if le < 0 else le].strip(" \t.,;:!?«»\"'()—–-")
            whole_line = line == text[first.start():run[-1].end()]
            if initial and not whole_line and not _cyr_name_like(first.group(0), True):
                run = run[1:]     # "Привет Тимофей": the greeting starts the sentence
                initial = False
        if len(run) >= 2:
            out.append((run[0].start(), run[-1].end()))
        elif run and _cyr_name_like(run[0].group(0), initial):
            out.append(run[0].span())
    return out


def ocr_ranges(text: str) -> list[tuple[int, int]]:
    """Where the OCR'd text is, in order: from each "[OCR]" line to the next page break or the
    end, and from each line that heads a picture's text (``extract.PICTURE_HEAD``) to the first
    of ``_PICTURE_ENDS`` after it.

    A picture's text counts only where its end is known: it ends at its end marker, or it sits
    on a PDF page. Otherwise it stays typed text, as it was before the end marker existed: a
    Word file's output written by an older version (which ``check`` may read) has no end
    marker, and its typed text goes on after the picture."""
    out = []
    for m in _OCR_MARK.finditer(text):
        nxt = text.find("\n--- page ", m.end())
        out.append((m.end(), len(text) if nxt < 0 else nxt))
    for m in _PICTURE_MARK.finditer(text):
        ends = [(e, k) for k, s in enumerate(_PICTURE_ENDS) if (e := text.find(s, m.end())) >= 0]
        end, k = min(ends, default=(len(text), -1))
        if k == 0 or text.rfind("--- page ", 0, m.start()) >= 0:
            out.append((m.end(), end))
    # A PDF's last scanned page runs on over its attached files, which can hold pictures: one range.
    merged: list[tuple[int, int]] = []
    for a, b in sorted(out):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def _edit_distance(a: str, b: str, limit: int) -> int:
    """Levenshtein distance with adjacent transpositions, stopping early past ``limit``."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev2, prev = None, list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            if prev2 is not None and i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        if min(cur) > limit:
            return limit + 1
        prev2, prev = prev, cur
    return prev[-1]


# Span.detector of a listed name found misspelled: by OCR (anywhere in OCR'd text), or right
# beside a match of a listed name (any text).
OCR_MISSPELLING = "names.txt (OCR misspelling)"
BESIDE_MISSPELLING = "names.txt (misspelling beside a name)"
MISSPELLINGS = (OCR_MISSPELLING, BESIDE_MISSPELLING)
# The word before or after a name: on the same line, up to three separator characters away.
_WORD_BEFORE = re.compile(r"([^\W\d_]+)[ \t,\"(]{0,3}$")
_WORD_AFTER = re.compile(r"[ \t,\"'’(]{0,3}([^\W\d_]+)")


def name_word_match(w: str, tokens, ordinary, on_keep_list, glued: bool = False,
                    whole_word_only: bool = False, exact: bool = False):
    """What ``w`` is a misspelling of: the second item of the first ``(name word, owner)``
    pair in ``tokens`` it matches, or None. Name words are lower case, four letters or more.

    - A word that isn't an ordinary word: one edit from a name word (two for 7+
      letters; 5 letters or fewer must keep the first letter), or starting with one
      when the OCR ran it into more letters ("Grntstilowed"; not with ``whole_word_only``).
    - An ordinary word ("grant", "bill", "will") only when it is exactly the name and
      the OCR shows it: run into the next word ("grantPed", ``glued``) or oddly
      capitalized ("GrAnt"). A plain "bill" on an invoice stays.
    - ``exact``: only the name word itself counts, no edits.

    ``ordinary(word)`` and ``on_keep_list(word)`` are the caller's word tests. A keep-list
    term never matches."""
    low = w.lower()
    if len(low) < 3 or on_keep_list(w):
        return None
    plain = ordinary(low)
    odd_case = not (w.islower() or w.isupper() or w.istitle())
    for tok, owner in tokens:
        if low == tok:
            if not plain or glued or odd_case:
                return owner
            continue
        if exact or plain or (len(tok) <= 5 and low[0] != tok[0]):
            continue
        limit = 2 if len(tok) >= 7 else 1
        if _edit_distance(low, tok, limit) <= limit:
            return owner
        if not whole_word_only and len(low) > len(tok) + 1 and low[0] == tok[0]:
            if any(_edit_distance(low[:n], tok, 1) <= 1 for n in (len(tok) - 1, len(tok), len(tok) + 1)):
                return owner
    return None


_WSBA = r"WSBA\s*(?:No\.?|#|Number)?\s*:?\s*\d{3,6}\b"
_WSBA_AFTER = re.compile(rf"[ \t]*,?[ \t]*(?:\(\s*)?{_WSBA}")
_WSBA_NEXT_LINE = re.compile(rf"[^\n]{{0,40}}\n[ \t]*{_WSBA}")


@dataclass
class Span:
    start: int
    end: int
    category: str          # PERSON, EMAIL, ..., or NAME for names.txt
    detector: str
    ident: str             # identity used to pick a placeholder
    fixed: str | None = None    # names.txt placeholder (without brackets), e.g. CLIENT-EMAIL
    primary: str | None = None  # value restore should put back (names.txt canonical)
    priority: int = 0
    value: str = ""
    placeholder: str = ""       # set by the pipeline, without brackets
    kind: str = ""              # names.txt alias kind: name | email | handle | phone


@dataclass
class Kept:
    start: int
    end: int
    value: str
    category: str
    reason: str
    detector: str


@dataclass
class Analysis:
    text: str
    spans: list[Span] = field(default_factory=list)
    kept: list[Kept] = field(default_factory=list)
    keep_hits: list[tuple[int, int, str]] = field(default_factory=list)
    protected: list[tuple[int, int, str]] = field(default_factory=list)
    misses: list[tuple[int, int, str, str, str]] = field(default_factory=list)   # a, b, text, why, level


@dataclass
class ModelChunk:
    """What the model found in one chunk of a text (``_chunks``). Offsets and labels only:
    no word of the text."""
    offset: int
    # Presidio's results, in the order it gave them: (entity type, start, end, recognizer),
    # positions inside the chunk, untrimmed.
    found: list[tuple[str, int, int, str]] = field(default_factory=list)
    capitals: list[tuple[int, int]] = field(default_factory=list)      # ``_capitals_names``, inside the chunk
    # The tokens a possible miss can be made of: (index in the chunk's tokens, start, length,
    # tagged a proper noun). Left out: every token that could never be one whatever names.txt
    # says (lower case, one character, no letter, a URL, an email, an English word the model
    # didn't tag a proper noun). Two entries with consecutive indexes stood side by side.
    tokens: list[tuple[int, int, int, bool]] = field(default_factory=list)


# ── Identity keys: two mentions with the same key share a placeholder ──────

def ident_for(category: str, value: str) -> str:
    v = value.strip()
    if category in {"PHONE", "SSN", "CARD"}:
        digits = re.sub(r"\D", "", v)
        if category == "PHONE" and len(digits) == 11 and digits.startswith("1"):
            digits = digits[1:]
        return f"{category}|{digits}"
    if category == "HANDLE":
        return f"HANDLE|{v.lstrip('@＠').casefold()}"
    if category in {"EMAIL", "IBAN", "IP", "TICKET", "DRIVER-LICENSE", "VIN", "PLATE"}:
        return category + "|" + re.sub(r"\s+", "", v).casefold()
    # Names and free text: ignore case, punctuation and spacing.
    return category + "|" + " ".join(re.findall(r"[^\W_]+", v.casefold()))


# ── Engine construction (spaCy load is cached per process) ─────────────────

_ANALYZERS: dict[str, object] = {}
_ENGLISH: dict[str, set[str]] = {}


def _analyzer(model: str):
    if model in _ANALYZERS:
        return _ANALYZERS[model]
    import spacy

    if not spacy.util.is_package(model):
        # Presidio would try to download it; the network guard would stop that.
        raise SafeError(
            f"spaCy model '{model}' is not installed in this venv. "
            f"See README.md, 'Installing', to install it once."
        )
    from presidio_analyzer import AnalyzerEngine, RecognizerRegistry
    from presidio_analyzer.nlp_engine import NlpEngineProvider
    from presidio_analyzer.predefined_recognizers import (
        CreditCardRecognizer, EmailRecognizer, IbanRecognizer, IpRecognizer, PhoneRecognizer,
        SpacyRecognizer, UsLicenseRecognizer, UsSsnRecognizer,
    )

    nlp_engine = NlpEngineProvider(nlp_configuration={
        "nlp_engine_name": "spacy",
        "models": [{"lang_code": "en", "model_name": model}],
        "ner_model_configuration": {
            "model_to_presidio_entity_mapping": _NER_MAPPING,
            "low_confidence_score_multiplier": 0.4,
            "low_score_entity_names": [],
            "labels_to_ignore": ["CARDINAL", "EVENT", "LANGUAGE", "LAW", "MONEY", "ORDINAL",
                                 "PERCENT", "PRODUCT", "QUANTITY", "WORK_OF_ART"],
        },
    }).create_engine()
    registry = RecognizerRegistry(
        recognizers=[
            SpacyRecognizer(supported_entities=["PERSON", "LOCATION", "ORGANIZATION", "DATE_TIME", "NRP"]),
            EmailRecognizer(), PhoneRecognizer(), UsSsnRecognizer(), UsLicenseRecognizer(),
            CreditCardRecognizer(), IbanRecognizer(), IpRecognizer(),
        ],
        supported_languages=["en"],
    )
    analyzer = AnalyzerEngine(nlp_engine=nlp_engine, registry=registry, supported_languages=["en"])
    _ANALYZERS[model] = analyzer
    return analyzer


def english_words(analyzer, model: str) -> set[str]:
    """spaCy's English word list (WordNet lemmas from the lemmatizer tables) plus stop words."""
    if model in _ENGLISH:
        return _ENGLISH[model]
    from spacy.lang.en.stop_words import STOP_WORDS

    words = set(STOP_WORDS)
    nlp = analyzer.nlp_engine.nlp["en"]
    if "lemmatizer" in nlp.pipe_names:
        lookups = nlp.get_pipe("lemmatizer").lookups
        if lookups.has_table("lemma_index"):
            for wordlist in lookups.get_table("lemma_index").values():
                words.update(w.lower() for w in wordlist)
    _ENGLISH[model] = words
    return words


def _overlaps(a0: int, a1: int, b0: int, b1: int) -> bool:
    return a0 < b1 and b0 < a1


def _inside(a0: int, a1: int, spans) -> tuple | None:
    for s in spans:
        if s[0] <= a0 and a1 <= s[1]:
            return s
    return None


def _shields(kind: str, s: Span) -> bool:
    """Whether a protected span of this kind leaves this detection alone."""
    if kind == "citation (case name)":
        # Published case names are public record (court-records profile only).
        return s.category in {"PERSON", *POLICY_CATEGORIES} or (s.category == "NAME" and s.kind == "name")
    if kind == "citation":
        # Reporter/statute numbers: never shields a person, handle or contact detail.
        return s.category in {"ADDRESS", "TICKET", "DRIVER-LICENSE", "PHONE", *POLICY_CATEGORIES}
    if kind == "case or bar number":
        return s.category in {"TICKET", "DRIVER-LICENSE", "PHONE", *POLICY_CATEGORIES}
    return False


def _chunks(text: str) -> list[tuple[int, str]]:
    """Split long text so spaCy stays under its length limit.

    Cuts at a paragraph break, else a line break, else a space, so a token (an
    email, a name) is never split between chunks.
    """
    if len(text) <= _CHUNK:
        return [(0, text)]
    out, start = [], 0
    while start < len(text):
        end = min(len(text), start + _CHUNK)
        if end < len(text):
            for sep in ("\n\n", "\n", " ", "\t"):
                cut = text.rfind(sep, start + _CHUNK // 2, end)
                if cut > start:
                    end = cut + len(sep)
                    break
        out.append((start, text[start:end]))
        start = end
    return out


class Engine:
    """One engine per run: profile, keep list, names.txt and the loaded model."""

    def __init__(self, profile: Profile, keep_terms: list[str], common_words: set[str], names_file: names.NamesFile,
                 model_cache: Path | None = None, focused: bool | None = None):
        """``model_cache``: the folder the model pass of each text is kept in and reused from
        (``_model``); None to run the model every time. ``focused``: grade possible misses
        the focused way (``_miss_level``); by default as the profile's ``review`` says."""
        self.profile = profile
        self.analyzer = _analyzer(profile.spacy_model)
        self.english = english_words(self.analyzer, profile.spacy_model)
        self.common = common_words
        self.keep_terms = keep_terms
        self.focused = (getattr(profile, "review", "full") == "focused") if focused is None else focused
        self.model_cache = model_cache
        self.model_used: set[str] = set()     # cache keys of the texts this engine analyzed
        self.model_runs = self.model_reused = 0
        self._model_id: str | None = None
        # Exact-term lookups. All-caps terms compare case-sensitively ("US" is not "us").
        self._keep_ci = {normalize_term(t) for t in keep_terms if not term_is_case_sensitive(t)}
        self._keep_cs = {" ".join(t.replace(".", "").split()) for t in keep_terms if term_is_case_sensitive(t)}
        self._keep_res = [(t, re.compile(flexible_term_regex(t), re.I)) for t in keep_terms]
        # Presidio's allow list, anchored so a keep term never hides a longer
        # value that merely contains it (an email at github.com, say).
        self.allow_list = [
            rf"\A\W*(?{'-i' if term_is_case_sensitive(t) else ''}:{flexible_term_body(t)})\W*\Z" for t in keep_terms
        ]
        self.names_file = names_file
        self.matchers = names.build_matchers(
            names_file, profile.name_variants, self.on_keep_list, self.english | common_words
        )
        # "VALUE:" lines: each form whole, any case, any punctuation between its words.
        self.value_matchers: list[tuple[re.Pattern, names.ValueEntry]] = []
        for entry in names_file.values:
            for form in sorted(entry.forms, key=len, reverse=True):
                rx = patterns.known_value_regex(form, "VALUE", min_chars=2)
                if rx is not None:
                    self.value_matchers.append((rx, entry))
        # Name words from names.txt (4+ letters) to look for misspelled in OCR'd text.
        self._fuzzy: list[tuple[str, names.NameEntry]] = []
        for entry in names_file.entries:
            for alias in entry.aliases:
                if alias.kind != "name":
                    continue
                for tok in names._name_tokens(alias.text):
                    t = tok.strip(".").lower()
                    if len(t) >= 4 and t.isalpha():
                        self._fuzzy.append((t, entry))
        self._titles = sorted(profile.official_titles, key=len, reverse=True)
        self._title_re = (
            re.compile(r"(?:" + "|".join(re.escape(t) for t in self._titles) + r")\s*$", re.I)
            if self._titles else None
        )

    # ── public ──

    def on_keep_list(self, value: str) -> bool:
        """True if ``value`` is exactly a keep-list term (ignoring case unless the term is all caps)."""
        return normalize_term(value) in self._keep_ci or " ".join(value.replace(".", "").split()) in self._keep_cs

    # ── the model pass: the slow part, kept per text ──

    def _model_settings(self) -> str:
        """Everything but the text that decides what the model pass yields, as one hash:
        ``DETECT_SCHEMA``, the model and the libraries that run it, the score threshold, the
        keep list (Presidio's allow list, and ``_capitals_names``) and the common-words list
        (``_capitals_names``). names.txt is not in it, except that its "=> KEEP" lines are on
        the keep list the pipeline hands over."""
        if self._model_id is None:
            import importlib.metadata

            def version(package: str) -> str:
                try:
                    return importlib.metadata.version(package)
                except importlib.metadata.PackageNotFoundError:
                    return "none"

            # The libraries a recognizer's answer comes from: Presidio and spaCy, and the two
            # Presidio leans on for phone numbers and email domains.
            libraries = [f"{p} {version(p)}" for p in ("presidio-analyzer", "spacy", "phonenumbers", "tldextract")]
            meta = self.analyzer.nlp_engine.nlp["en"].meta
            self._model_id = hashlib.sha256(json.dumps([
                "detect schema", DETECT_SCHEMA, self.profile.spacy_model, str(meta.get("version", "")),
                libraries, repr(float(self.profile.score_threshold)),
                list(self.keep_terms), sorted(self.common),
            ], ensure_ascii=False).encode("utf-8", "surrogatepass")).hexdigest()
        return self._model_id

    def _model_pass(self, text: str) -> list[ModelChunk]:
        """Run the model over ``text``. Nothing here reads names.txt, or anything of the
        profile but its model and score threshold (see ``DETECT_SCHEMA``)."""
        self.model_runs += 1
        out = []
        for offset, chunk in _chunks(text):
            artifacts = self.analyzer.nlp_engine.process_text(chunk, "en")
            found = self.analyzer.analyze(
                chunk, language="en", entities=list(PRESIDIO_ENTITIES),
                score_threshold=self.profile.score_threshold, allow_list=self.allow_list,
                allow_list_match="regex", nlp_artifacts=artifacts,
            )
            mc = ModelChunk(offset)
            for r in found:
                name = (r.recognition_metadata or {}).get("recognizer_name", "Presidio")
                mc.found.append((r.entity_type, int(r.start), int(r.end), str(name)))
            mc.capitals = [(int(a), int(b)) for a, b in self._capitals_names(chunk)]
            for i, tok in enumerate(artifacts.tokens):
                word = tok.text
                if (len(word) < 2 or not word[0].isupper() or not any(c.isalpha() for c in word)
                        or tok.like_url or tok.like_email):
                    continue
                propn = tok.pos_ == "PROPN"
                if not propn and (word.lower() in self.english or tok.lemma_.lower() in self.english):
                    continue
                mc.tokens.append((i, int(tok.idx), len(word), propn))
            out.append(mc)
        return out

    def _model(self, text: str) -> list[ModelChunk]:
        """``_model_pass(text)``, reusing the last result for the same text and settings when
        the engine has a cache folder. An entry that can't be read, or doesn't fit the text,
        is ignored and the model runs."""
        if self.model_cache is None:
            return self._model_pass(text)
        key = hashlib.sha256((self._model_settings() + "\0" + text).encode("utf-8", "surrogatepass")).hexdigest()
        self.model_used.add(key)
        path = self.model_cache / f"{key}.json"
        if path.is_file():
            try:
                chunks = _load_model_pass(json.loads(path.read_text(encoding="utf-8")), len(text))
                self.model_reused += 1
                return chunks
            except Exception:   # damaged or cut short: run the model again
                log.warning("cached model pass unreadable; running the model again")
        chunks = self._model_pass(text)
        try:
            self.model_cache.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({
                "schema": DETECT_SCHEMA, "chars": len(text),
                "chunks": [[c.offset, c.found, c.capitals, c.tokens] for c in chunks],
            }, separators=(",", ":")), encoding="utf-8")
            tmp.replace(path)
        except Exception:
            log.warning("could not cache a model pass (the run goes on)")
        return chunks

    def analyze(self, text: str, is_name: bool = False) -> Analysis:
        """``is_name``: the text is a file or folder name, not a sentence.

        Two parts. The model pass (``_model``) is the slow one and depends only on the text,
        the model and the keep and common-words lists, so a run keeps its result per text.
        Everything else runs every time, on every text: the names.txt and VALUE matchers,
        the misspelling passes, the pattern detectors, ``_filter`` (keep list, citations,
        the profile's categories) and ``_misses``."""
        result = Analysis(text=text)
        candidates: list[Span] = []
        name_hits: list[tuple[int, int, object]] = []
        docs = []

        # names.txt
        for m in self.matchers:
            for hit in m.regex.finditer(text):
                if hit.end() <= hit.start():
                    continue
                if m.accept and not m.accept(text, hit.start(), hit.end()):
                    continue
                entry = m.entry
                if m.kind == "name":
                    cat, prio = "NAME", P_NAMES
                    fixed = entry.placeholder_base
                    ident = f"NAMES|{fixed}" if fixed else ident_for("PERSON", entry.canonical)
                    if not fixed:
                        cat = "PERSON"
                    primary = entry.canonical
                else:
                    kind_cat = {"email": "EMAIL", "handle": "HANDLE", "phone": "PHONE"}[m.kind]
                    prio = P_NAMES_STRUCT
                    if entry.placeholder_base:
                        cat = "NAME"
                        suffix = kind_cat if m.index == 1 else f"{kind_cat}-{m.index}"
                        fixed = f"{entry.placeholder_base}-{suffix}"
                        ident = f"NAMES|{fixed}"
                        primary = m.alias
                    else:
                        cat, fixed, primary = kind_cat, None, None
                        ident = ident_for(kind_cat, hit.group(0))
                candidates.append(Span(hit.start(), hit.end(), cat, f"names.txt ({m.variant})", ident,
                                       fixed=fixed, primary=primary, priority=prio, kind=m.kind))
                if m.kind == "name":
                    name_hits.append((hit.start(), hit.end(), entry))
        # A listed name misspelled right beside one of those matches, typed text included.
        candidates.extend(self._misspelled_beside(text, name_hits))
        for rx, entry in self.value_matchers:
            fixed = entry.placeholder_base
            ident = f"NAMES|{fixed}" if fixed else ident_for("VALUE", entry.canonical)
            for hit in rx.finditer(text):
                if hit.end() > hit.start():
                    candidates.append(Span(hit.start(), hit.end(), "VALUE", "names.txt (value)", ident,
                                           fixed=fixed, primary=entry.canonical, priority=P_NAMES_STRUCT,
                                           kind="value"))

        ocr = ocr_ranges(text)
        # Presidio + spaCy, chunked: the model pass, from the cache when the text was seen before.
        for mc in self._model(text):
            offset = mc.offset
            docs.append((offset, mc.tokens))
            for entity_type, r_start, r_end, name in mc.found:
                cat = PRESIDIO_ENTITIES[entity_type]
                start, end = offset + r_start, offset + r_end
                start, end = _trim(text, start, end)
                if end <= start:
                    continue
                detector = "spaCy NER" if name == "SpacyRecognizer" else f"Presidio {name}"
                prio = P_PERSON if cat == "PERSON" else (P_POLICY if cat in POLICY_CATEGORIES else P_STRUCT)
                if cat == "PERSON" and _CYR_LETTER.search(text[start:end]):
                    for a, b in model_person_parts(text, start, end):
                        candidates.append(Span(a, b, cat, detector, ident_for(cat, text[a:b]), priority=prio))
                    continue
                if cat == "PERSON" and name == "SpacyRecognizer":
                    if any(a <= start < b for a, b in ocr):
                        start, end = ocr_person_core(text, start, end)
                    else:
                        start, end = typed_person_core(text, start, end)
                    if end > start:
                        start, end = person_label_core(text, start, end)
                    if end <= start:
                        continue
                candidates.append(Span(start, end, cat, detector, ident_for(cat, text[start:end]), priority=prio))
            for a, b in mc.capitals:
                a, b = person_label_core(text, offset + a, offset + b)
                if b > a:
                    candidates.append(Span(a, b, "PERSON", "spaCy NER (capitals)",
                                           ident_for("PERSON", text[a:b]), priority=P_PERSON))

        # Our regexes
        for detector in patterns.ALL:
            for start, end, cat, name in detector(text):
                candidates.append(Span(start, end, cat, name, ident_for(cat, text[start:end]), priority=P_STRUCT))

        # Below the model's own names, which know better where a name ends: what they leave of the line goes too.
        for start, end, cat, name in patterns.lines_above_addresses(text):
            candidates.append(Span(start, end, cat, name, ident_for(cat, text[start:end]), priority=P_ABOVE_ADDRESS))

        # A display name in an email header ('From: "Example, Jane (J.)" <jane@x.com>'), whole:
        # the model often takes only one half of a "Last, First" name.
        for start, end, raw in patterns.header_display_names(text):
            if self._display_name_is_person(raw):
                candidates.append(Span(start, end, "PERSON", "email header name", ident_for("PERSON", raw),
                                       priority=P_PERSON))

        if self.profile.redact_possessive_names:
            candidates.extend(self._possessive_names(text, candidates, is_name))
        candidates.extend(self._word_names(text))

        # OCR'd text: labelled form fields, and names.txt names the OCR misspelled.
        for start, end, cat, name in [*patterns.form_fields(text, ocr), *patterns.capitals_addresses(text, ocr)]:
            prio = P_PERSON if cat == "PERSON" else P_STRUCT
            if cat == "PERSON" and name.startswith("form label"):
                # The label says a name may follow, not that the whole line is one.
                part = form_name_span(text, start, end, self._ordinary, self.on_keep_list)
                if part is None:
                    continue
                start, end = part
            candidates.append(Span(start, end, cat, name, ident_for(cat, text[start:end]), priority=prio))
        if ocr and self._fuzzy:
            candidates.extend(self._ocr_misspellings(text, ocr))

        self._filter(text, candidates, result)
        self._misses(text, docs, result)
        for s in result.spans:
            s.value = text[s.start:s.end]
        return result

    # ── internals ──

    def _capitals_names(self, chunk: str) -> list[tuple[int, int]]:
        """People written in capitals ("JANE EXAMPLE" on an invoice or a title), which the
        model doesn't tag: it reads capitals as headings.

        The chunk is read again with its all-capitals words recased, same length so the
        positions carry over: a word that isn't an ordinary English word gets a capital
        ("Jane Example"), and so does an ordinary one right beside it ("Mark Example");
        the rest go lowercase, so a paragraph of capitals reads as a sentence and is not
        mistaken for names. A hit counts when it is two to four all-capitals words and one
        of them is not an ordinary word or a keep-list term. One word alone is left to
        names.txt, which matches a listed person's surname in any case.
        """
        words = list(_CAPS_WORD.finditer(chunk))
        if not words:
            return []
        plain = [self._ordinary(m.group(0)) or self.on_keep_list(m.group(0)) for m in words]
        if all(plain):
            return []
        out = list(chunk)
        for i, m in enumerate(words):
            beside = any(
                0 <= j < len(words) and not plain[j]
                and chunk[min(m.end(), words[j].end()):max(m.start(), words[j].start())] == " "
                for j in (i - 1, i + 1)
            )
            w = m.group(0)
            out[m.start():m.end()] = (w[0] + w[1:].lower()) if (not plain[i] or beside) else w.lower()
        doc = self.analyzer.nlp_engine.nlp["en"]("".join(out))
        spans = []
        for ent in doc.ents:
            if ent.label_ != "PERSON":
                continue
            a, b = _trim(chunk, ent.start_char, ent.end_char)
            toks = chunk[a:b].split()
            if not 2 <= len(toks) <= 4 or not all(_CAPS_WORD.fullmatch(t.strip(".,")) for t in toks):
                continue
            if all(self._ordinary(t.strip(".,")) or self.on_keep_list(t.strip(".,")) for t in toks):
                continue
            if self.on_keep_list(chunk[a:b]):
                continue
            spans.append((a, b))
        return spans

    def _display_name_is_person(self, raw: str) -> bool:
        """Two to five name-like words, not all ordinary words, and none that marks a business."""
        toks = [t for t in re.findall(r"[^\W\d_]+", raw) if len(t) > 1]
        if not 2 <= len(toks) <= 5 or any(t.lower() in _BUSINESS_WORDS for t in toks):
            return False
        if self.on_keep_list(raw) or any(self.on_keep_list(t) for t in toks):
            return False
        return not all(self._ordinary(t) for t in toks)

    def _ordinary(self, word: str) -> bool:
        low = word.lower()
        forms = {low, _IRREGULAR_PLURALS.get(low, low)}
        if low.endswith("s"):
            forms.add(low[:-1])
        return any(f in self.english or f in self.common for f in forms)

    def _ocr_misspellings(self, text: str, ocr: list[tuple[int, int]]) -> list[Span]:
        """names.txt names as OCR misreads them: "Qventin", "Exampel", "QuentinExample", "Exam ple".

        Only inside OCR'd text. Words are also split where OCR ran them together
        ("toJaneExampel" -> "Jane", "Exampel"), and two pieces split by one space are
        tried joined. What counts as a match is ``_ocr_name_match``. Keep-list terms
        never match. A match takes the person's placeholder.
        """
        out = []
        for start, end in ocr:
            pieces, cands = [], []
            for m in _WORD.finditer(text, start, end):
                word, off, prev = m.group(0), m.start(), 0
                cuts = [c.start() for c in _CAMEL.finditer(word)]
                if cuts:
                    cands.append((off, off + len(word), word, False))   # the whole run too: "GrAnt"
                for cut in cuts + [len(word)]:
                    if cut > prev:
                        pieces.append((off + prev, off + cut, word[prev:cut], bool(cuts)))
                    prev = cut
            cands += pieces
            pairs = [(a1, b2, w1, w2) for (a1, b1, w1, _), (a2, b2, w2, _) in zip(pieces, pieces[1:])
                     if text[b1:a2] == " "]
            for a, b, w, glued in cands:
                entry = self._ocr_name_match(w, glued)
                if entry is not None:
                    fixed = entry.placeholder_base
                    ident = f"NAMES|{fixed}" if fixed else ident_for("PERSON", entry.canonical)
                    out.append(Span(a, b, "NAME" if fixed else "PERSON", OCR_MISSPELLING, ident,
                                    fixed=fixed, primary=entry.canonical, priority=P_NAMES, kind="name"))
            # One name split by a space ("Exam ple"): the joined pieces, edit distance only.
            # Two ordinary words ("new man" beside a listed Newman) are a phrase far more often
            # than a split name: they count only as the name exactly, with a capital first
            # ("New man"). Otherwise the phrase would be redacted wherever OCR'd text has it,
            # and recorded as that person's spelling.
            for a, b, w1, w2 in pairs:
                both = self._ordinary(w1) and self._ordinary(w2)
                if both and not w1[:1].isupper():
                    continue
                entry = self._ocr_name_match(w1 + w2, False, whole_word_only=True, exact=both)
                if entry is not None:
                    fixed = entry.placeholder_base
                    ident = f"NAMES|{fixed}" if fixed else ident_for("PERSON", entry.canonical)
                    out.append(Span(a, b, "NAME" if fixed else "PERSON", OCR_MISSPELLING, ident,
                                    fixed=fixed, primary=entry.canonical, priority=P_NAMES, kind="name"))
        return out

    def _ocr_name_match(self, w: str, glued: bool, whole_word_only: bool = False, tokens=None,
                        exact: bool = False):
        """The names.txt entry a word is a misreading of, or None (see ``name_word_match``).
        ``tokens``: the (name word, entry) pairs to try, in order; every listed person's
        by default."""
        return name_word_match(w, self._fuzzy if tokens is None else tokens, self._ordinary, self.on_keep_list,
                               glued=glued, whole_word_only=whole_word_only, exact=exact)

    def _misspelled_beside(self, text: str, hits: list[tuple[int, int, object]]) -> list[Span]:
        """A listed name misspelled right beside a match of a listed name, in any text, typed
        or OCR'd: "Quentin Fakertn", "Fakertn, Quentin".

        ``hits``: (start, end, entry) of each names.txt name match. The word before and the
        word after each one (same line, up to three separator characters away) is tried when
        it is capitalized and not an ordinary word: against that person's own name words
        first, then every listed person's. Whole words and edit distance only, so a longer
        word that merely starts like a name stays. A match takes the placeholder of the
        person whose name it is."""
        if not hits or not self._fuzzy:
            return []
        import bisect

        # The name matches, merged, to skip a word one of them already covers.
        merged: list[list[int]] = []
        for a, b in sorted((h[0], h[1]) for h in hits):
            if merged and a <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        starts = [m[0] for m in merged]

        def covered(a: int, b: int) -> bool:
            i = bisect.bisect_right(starts, a)
            return (i > 0 and merged[i - 1][1] > a) or (i < len(merged) and merged[i][0] < b)

        out, seen = [], set()
        for start, end, entry in hits:
            ls = text.rfind("\n", 0, start) + 1
            le = text.find("\n", end)
            le = len(text) if le < 0 else le
            before = _WORD_BEFORE.search(text[ls:start])
            after = _WORD_AFTER.match(text[end:le])
            beside = [(ls + before.start(1), ls + before.end(1))] if before else []
            beside += [(end + after.start(1), end + after.end(1))] if after else []
            for a, b in beside:
                if (a, b) in seen:
                    continue
                seen.add((a, b))
                w = text[a:b]
                if not w[0].isupper() or self._ordinary(w) or covered(a, b):
                    continue
                own = [(tok, e) for tok, e in self._fuzzy if e is entry]
                found = self._ocr_name_match(w, False, whole_word_only=True, tokens=own + self._fuzzy)
                if found is not None:
                    fixed = found.placeholder_base
                    ident = f"NAMES|{fixed}" if fixed else ident_for("PERSON", found.canonical)
                    out.append(Span(a, b, "NAME" if fixed else "PERSON", BESIDE_MISSPELLING, ident,
                                    fixed=fixed, primary=found.canonical, priority=P_NAMES, kind="name"))
        return out

    def _possessive_names(self, text: str, candidates: list[Span], is_name: bool) -> list[Span]:
        """The person in "Quentin's Truck Repair", which the model keeps as an organization.

        In text, only inside an ORG or LOCATION detection: the model already judged the rest.
        In a file or folder name, any capitalized possessive, since there's no sentence to go on.
        Ordinary words ("Driver's", "Children's") and keep-list terms are left alone; the
        filter that follows applies the keep list and citations as for any other name.
        """
        ranges = [(0, len(text))] if is_name else [
            (c.start, c.end) for c in candidates if c.category in {"ORG", "LOCATION"}]
        out, seen = [], set()
        for start, end in ranges:
            for m in _POSSESSIVE.finditer(text, start, min(len(text), end + 2)):  # the 's may sit past the span
                a, b = m.span(1)
                word = m.group(1)
                if a < start or (a, b) in seen or self._ordinary(word) or self.on_keep_list(word):
                    continue
                seen.add((a, b))
                out.append(Span(a, b, "PERSON", "possessive in a name", ident_for("PERSON", word), priority=P_PERSON))
        return out

    def _word_names(self, text: str) -> list[Span]:
        """First names that are also ordinary words, where they sit in a name position.

        Treated like any model detection afterwards: the keep list, citations and
        names.txt still win.
        """
        out = []
        for m in _WORD_NAME_RE.finditer(text):
            word = m.group(0)
            if word.lower() in WORD_NAMES and _word_name_position(text, m.start(), m.end()):
                out.append(Span(m.start(), m.end(), "PERSON", "first name that is also a word",
                                ident_for("PERSON", word), priority=P_PERSON))
        for a, b in cyrillic_names(text):
            out.append(Span(a, b, "PERSON", "Cyrillic name", ident_for("PERSON", text[a:b]), priority=P_PERSON))
        return out

    def _protected_spans(self, text: str) -> list[tuple[int, int, str]]:
        name_spans, number_spans = citations.citation_spans(text)
        out = [(a, b, "citation") for a, b in number_spans]
        if self.profile.protect_citation_names:
            out += [(a, b, "citation (case name)") for a, b in name_spans]
        if self.profile.protect_case_numbers:
            out += [(a, b, "case or bar number") for a, b in citations.case_number_spans(text)]
        return out

    def _official_reason(self, text: str, s: Span) -> str | None:
        if not self.profile.keep_titled_officials or s.category != "PERSON":
            return None
        before = text[max(0, s.start - 40):s.start]
        if self._title_re and self._title_re.search(before):
            return "titled official"
        # Counsel: "Jane Example, WSBA No. 12345" or a signature block whose
        # next line starts with the WSBA number.
        after = text[s.end:s.end + 60]
        if _WSBA_AFTER.match(after) or _WSBA_NEXT_LINE.match(after):
            return "counsel (WSBA number)"
        return None

    def _filter(self, text: str, candidates: list[Span], result: Analysis) -> None:
        keep_hits = []
        for term, rx in self._keep_res:
            keep_hits.extend((m.start(), m.end(), term) for m in rx.finditer(text))
        result.keep_hits = keep_hits
        protected = self._protected_spans(text)
        result.protected = protected
        redact = self.profile.redact

        survivors: list[Span] = []
        for s in candidates:
            value = text[s.start:s.end]
            from_names = s.detector.startswith("names.txt")
            shield = next((p for p in protected if p[0] <= s.start and s.end <= p[1] and _shields(p[2], s)), None)
            if shield:
                result.kept.append(Kept(s.start, s.end, value, s.category, f"protected {shield[2]}", s.detector))
                continue
            if not from_names:
                hit = _inside(s.start, s.end, keep_hits)
                if hit and s.category in SHIELDABLE | {"EMAIL", "PHONE"}:
                    result.kept.append(Kept(s.start, s.end, value, s.category, f"keep list: {hit[2]}", s.detector))
                    continue
                if s.category == "PERSON" and self.on_keep_list(value):
                    result.kept.append(Kept(s.start, s.end, value, s.category, "keep list", s.detector))
                    continue
                reason = self._official_reason(text, s)
                if reason:
                    result.kept.append(Kept(s.start, s.end, value, s.category, reason, s.detector))
                    continue
                if s.category not in redact:
                    result.kept.append(Kept(s.start, s.end, value, s.category, "policy (not redacted by this profile)", s.detector))
                    continue
            survivors.append(s)

        # Resolve overlaps: higher priority first, then longer.
        survivors.sort(key=lambda s: (-s.priority, -(s.end - s.start), s.start))
        claimed: list[tuple[int, int]] = []
        final: list[Span] = []
        for s in survivors:
            clashes = [c for c in claimed if _overlaps(s.start, s.end, *c)]
            if not clashes:
                final.append(s)
                claimed.append((s.start, s.end))
                continue
            if s.category != "PERSON":
                continue  # structured values are all-or-nothing
            # A person name partly covered by something stronger: redact the rest, unless
            # the rest is a keep-list term ("Qty Description" swept in after a name), the
            # same rule a whole detection gets above.
            for a, b in _subtract((s.start, s.end), clashes):
                a, b = _trim(text, a, b)
                if b - a >= 2 and re.search(r"[^\W\d_]{2}", text[a:b]):
                    piece = text[a:b]
                    hit = _inside(a, b, keep_hits)
                    if hit or self.on_keep_list(piece):
                        result.kept.append(Kept(a, b, piece, s.category,
                                                f"keep list: {hit[2]}" if hit else "keep list", s.detector))
                        continue
                    # What is left is ordinary words, none capitalized ("said hello" after a
                    # name the model ran on past): not part of anyone's name. Redacted, the
                    # phrase would go into the key as that person's spelling.
                    rest = _WORD.findall(piece)
                    if rest and all(not w[0].isupper() and self._ordinary(w) for w in rest):
                        continue
                    final.append(Span(a, b, s.category, s.detector, ident_for("PERSON", piece), priority=s.priority))
                    claimed.append((a, b))
        final.sort(key=lambda s: s.start)
        result.spans = final
        # A place/date the profile keeps but that sits inside something we did
        # redact (a date of birth, an address) was not actually kept.
        result.kept = [
            k for k in result.kept
            if not (k.reason.startswith("policy") and any(_overlaps(k.start, k.end, s.start, s.end) for s in final))
        ]

    def _misses(self, text: str, docs, result: Analysis) -> None:
        """Capitalized words left in the output that no list explains."""
        # Organizations and places the profile keeps are NOT treated as explained:
        # a person the model mislabeled as a place is exactly what to catch here.
        looks_named = [(k.start, k.end, k.category) for k in result.kept
                       if k.reason.startswith("policy") and k.category in {"LOCATION", "ORG", "NRP"}]
        covered = [(s.start, s.end) for s in result.spans]
        covered += [(k.start, k.end) for k in result.kept
                    if not (k.reason.startswith("policy") and k.category in {"LOCATION", "ORG", "NRP"})]
        covered += [(a, b) for a, b, _ in result.keep_hits]
        covered += [(a, b) for a, b, _ in result.protected]
        is_covered = _Cover(covered).overlaps

        def reason(a: int, b: int, propn: bool) -> str:
            for c0, c1, cat in looks_named:
                if _overlaps(a, b, c0, c1):
                    kind = {"LOCATION": "a place", "ORG": "an organization", "NRP": "a group"}[cat]
                    return f"kept: the model called it {kind}; check it isn't a person"
            return "proper noun not on any list" if propn else "not in the English word list"

        misses: list[tuple[int, int, str, str]] = []
        # ``docs``: per chunk, the tokens the model pass kept (ModelChunk.tokens): capitalized
        # words that are no URL or email and that the model either tagged a proper noun or
        # doesn't know as an English word. A run is such tokens side by side (consecutive
        # indexes), each one not covered, not a common word and not a keep-list term.
        for offset, tokens in docs:
            run: list = []
            for tok in [*tokens, None]:
                flag = False
                if tok is not None:
                    index, idx, length, _propn = tok
                    if run and index != run[-1][0] + 1:
                        # A token the model pass left out stood between the two: the run ends.
                        a = offset + run[0][1]
                        b = offset + run[-1][1] + run[-1][2]
                        misses.append((a, b, text[a:b], reason(a, b, any(t[3] for t in run))))
                        run = []
                    a, b = offset + idx, offset + idx + length
                    word = text[a:b]
                    flag = (not is_covered(a, b) and word.lower() not in self.common
                            and not self.on_keep_list(word))
                if flag:
                    run.append(tok)
                    continue
                if run:
                    a = offset + run[0][1]
                    b = offset + run[-1][1] + run[-1][2]
                    misses.append((a, b, text[a:b], reason(a, b, any(t[3] for t in run))))
                    run = []
        # A name-like ordinary word alone on a line ("Grace" in a contact list) is not
        # redacted, since it can't be told from a heading, but it is listed.
        for m in _WORD_NAME_RE.finditer(text):
            a, b = m.span()
            if (m.group(0).lower() in WORD_NAMES and _word_name_position(text, a, b) is None
                    and not is_covered(a, b) and not self.on_keep_list(m.group(0))
                    and not any(_overlaps(a, b, x[0], x[1]) for x in misses)):
                misses.append((a, b, m.group(0), "a first name that is also an ordinary word, alone on a line"))
        # spaCy often calls a bare number a DATE, so policy-kept spans don't explain numbers.
        numbers_covered = [(s.start, s.end) for s in result.spans]
        numbers_covered += [(k.start, k.end) for k in result.kept if not k.reason.startswith("policy")]
        numbers_covered += [(a, b) for a, b, _ in (*result.keep_hits, *result.protected)]
        number_covered = _Cover(numbers_covered).overlaps
        for a, b in patterns.long_numbers(text):
            if not number_covered(a, b) and not re.fullmatch(r"\d{4}[-/ ]\d{1,2}[-/ ]\d{1,2}|\d{1,2}[-/ ]\d{1,2}[-/ ]\d{4}", text[a:b]):
                misses.append((a, b, text[a:b], "long number left in"))
        ocr = ocr_ranges(text)
        result.misses = [(a, b, v, why, _miss_level(text, a, b, why, result.spans, ocr, focused=self.focused,
                                                    ordinary=self._ordinary))
                         for a, b, v, why in misses]


# How likely a possible miss is to be personal data, so the review sheet can list the
# likely ones first: hundreds of capitalized leftovers are too many to read one by one.
MISS_LEVELS = ("likely", "check", "low")
_NAME_LINE = re.compile(r"(?i)^[ \t>*]*(?:from|to|cc|bcc|sender|reply-to|attn|name|customer|signed)\b")
# Focused review: the label must be followed by a colon ("From: ...", "Signed: ..."), so a
# sentence that starts "To ..." or "Customer ..." is not taken for a name line. Or the line
# has the shape of a field on an OCR'd paper form, as ``patterns.form_fields`` takes it: the
# label in capitals, inside OCR'd text (forms print labels in capitals; OCR drops the colon),
# and then at most five words.
_NAME_LINE_COLON = re.compile(
    r"(?i)^[ \t>*]*(?:from|to|cc|bcc|sender|reply-to|attn|name|customer|signed)[ \t]*:")
_NAME_LINE_FORM = re.compile(
    r"^[ \t]*(?:FROM|TO|CC|BCC|SENDER|REPLY-TO|ATTN|NAME|CUSTOMER|SIGNED)[ \t]+\S+(?:[ \t]+\S+){0,4}[ \t]*$")
_PRONOUN_LINE = re.compile(r"(?i)\b(?:she|he|they)\b\W{0,4}\b(?:her|him|them)\b")
_BESIDE = re.compile(r"[ \t,'’\"(]{0,3}")


def _miss_level(text: str, a: int, b: int, why: str, spans: list[Span],
                ocr: list[tuple[int, int]] | None = None, focused: bool = False, ordinary=None) -> str:
    """likely: right next to a redacted name (the half nobody listed), or on an email header,
    a name field or a signature line. low: a word the model didn't take for a proper noun,
    or a single "proper noun" inside OCR'd text, where the model calls most OCR noise and
    catalogue codes proper nouns. check: everything else (proper nouns, things the model
    called a place or a business, long numbers).

    ``focused`` (the profile's ``review``; a full review grades as it always did) changes two
    things. A header or name-field line needs a colon after its label, or the shape of a
    field on an OCR'd form (``_NAME_LINE_FORM``): a sentence that starts "To ..." no longer
    makes every capitalized word in it "likely". And a "proper noun" made only of ordinary
    words (``ordinary(word)``, the engine's word test) is "low": the model tags capitalized
    headings and labels that way. Neither applies to a word right beside a redacted name."""
    for s in spans:
        if s.category not in {"PERSON", "NAME"} or s.kind not in {"", "name"}:
            continue
        # Beside: at most three separator characters apart (_BESIDE), so a name farther off
        # than that is not looked at (the text between is not even sliced).
        if ((0 <= a - s.end <= 3 and _BESIDE.fullmatch(text[s.end:a]))
                or (0 <= s.start - b <= 3 and _BESIDE.fullmatch(text[b:s.start]))):
            return "likely"
    ls = text.rfind("\n", 0, a) + 1
    le = text.find("\n", b)
    le = len(text) if le < 0 else le
    line = text[ls:le]
    if focused:
        in_ocr = any(o0 <= ls < o1 for o0, o1 in (ocr or []))
        if _NAME_LINE_COLON.match(line) or (in_ocr and _NAME_LINE_FORM.match(line)):
            return "likely"
    elif _NAME_LINE.match(line):
        return "likely"
    prev = _line_above(text, ls)
    end = text.find("\n", le + 1) if le < len(text) else -1
    nxt = text[le + 1:len(text) if end < 0 else end] if le < len(text) else ""
    if _CLOSING.match(prev) or _PRONOUN_LINE.search(nxt):
        return "likely"
    if why.startswith("not in the English"):
        return "low"
    if (why.startswith("proper noun") and len(text[a:b].split()) == 1
            and any(o0 <= a < o1 for o0, o1 in (ocr or []))):
        return "low"
    if focused and ordinary is not None and why.startswith("proper noun"):
        words = _WORD.findall(text[a:b])
        if words and all(ordinary(w) for w in words):
            return "low"
    return "check"


def _line_above(text: str, line_start: int) -> str:
    """The nearest line above the one that starts at ``line_start`` that isn't blank (or only
    quote marks), or "". Found by walking back line by line: this is asked once for every
    possible miss, and splitting everything above each time made a long text slow."""
    end = line_start - 1                    # the line break that ends the line above
    while end >= 0:
        start = text.rfind("\n", 0, end) + 1
        line = text[start:end]
        if line.strip(" \t>"):
            return line
        end = start - 1
    return ""


class _Cover:
    """Intervals, asked many times whether a range overlaps any of them (``_overlaps``):
    sorted by start, with the farthest end reached so far, so each question is one lookup."""

    def __init__(self, intervals):
        ordered = sorted(intervals)
        self.starts = [a for a, _b in ordered]
        self.reach: list[int] = []
        far = None
        for _a, b in ordered:
            far = b if far is None or b > far else far
            self.reach.append(far)

    def overlaps(self, a: int, b: int) -> bool:
        """True if some interval (c0, c1) has ``a < c1 and c0 < b``."""
        i = bisect.bisect_left(self.starts, b)       # the intervals that start before b
        return i > 0 and self.reach[i - 1] > a


def _load_model_pass(data, chars: int) -> list[ModelChunk]:
    """A cached model pass (``Engine._model``) back as chunks. Raises unless it has this
    schema, was made of a text of this length, and every position lies inside that text."""
    if data["schema"] != DETECT_SCHEMA or data["chars"] != chars:
        raise ValueError("not this text")
    out = []
    for offset, found, capitals, tokens in data["chunks"]:
        mc = ModelChunk(int(offset))
        mc.found = [(str(e), int(a), int(b), str(n)) for e, a, b, n in found]
        mc.capitals = [(int(a), int(b)) for a, b in capitals]
        mc.tokens = [(int(i), int(idx), int(n), bool(propn)) for i, idx, n, propn in tokens]
        ends = [b for _e, _a, b, _n in mc.found] + [b for _a, b in mc.capitals] + [idx + n for _i, idx, n, _p in mc.tokens]
        starts = [a for _e, a, _b, _n in mc.found] + [a for a, _b in mc.capitals] + [idx for _i, idx, _n, _p in mc.tokens]
        if mc.offset < 0 or any(x < 0 for x in starts) or any(mc.offset + x > chars for x in ends):
            raise ValueError("positions outside the text")
        if any(e not in PRESIDIO_ENTITIES for e, _a, _b, _n in mc.found):
            raise ValueError("unknown entity")
        out.append(mc)
    return out


def _trim(text: str, start: int, end: int) -> tuple[int, int]:
    while start < end and not text[start].isalnum() and text[start] not in "@＠+(":
        start += 1
    while end > start and not text[end - 1].isalnum():
        end -= 1
    return start, end


def _subtract(span: tuple[int, int], cuts: list[tuple[int, int]]) -> list[tuple[int, int]]:
    pieces = [span]
    for c0, c1 in cuts:
        nxt = []
        for a, b in pieces:
            if c1 <= a or b <= c0:
                nxt.append((a, b))
                continue
            if a < c0:
                nxt.append((a, c0))
            if c1 < b:
                nxt.append((c1, b))
        pieces = nxt
    return pieces
