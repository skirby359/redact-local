"""restore: placeholders back to real values, for .txt/.md and .docx drafts."""

from __future__ import annotations

import re
import shutil

import pytest
from conftest import CARD, CLIENT, CLIENT_EMAIL, CONFIG, LETTER, OTHER, SSN, STAFF, out_dir, outputs, run
from docfixtures import _add_footnote, docx_xml

from redact_local import restore
from redact_local.errors import UsageError

FAKE_DL = "WDLFAKE0X12Q"


def test_round_trip_txt(matter, tmp_path):
    (matter / "letter.txt").write_text(LETTER, encoding="utf-8")
    run(matter)
    redacted = next(iter(outputs(matter).values()))
    assert CLIENT not in redacted
    # A draft Claude might write, using only placeholders.
    draft = tmp_path / "draft.md"
    draft.write_text("Dear [CLIENT],\n\n[MANAGER] wrote to [CLIENT-EMAIL]. [PERSON-1] agreed. [NOPE-9] stays.\n",
                     encoding="utf-8")
    result = restore.restore(draft, matter)
    assert result.output == tmp_path / "draft - restored.md"
    text = result.output.read_text(encoding="utf-8")
    assert f"Dear {CLIENT}," in text and STAFF in text and CLIENT_EMAIL in text and OTHER in text
    assert "[NOPE-9]" in text
    assert (result.replaced, result.distinct, result.unknown) == (4, 4, 1)


def test_round_trip_of_the_redacted_output_itself(matter, tmp_path):
    (matter / "letter.txt").write_text(LETTER, encoding="utf-8")
    run(matter)
    draft = tmp_path / "copy.txt"
    draft.write_text(next(iter(outputs(matter).values())), encoding="utf-8")
    text = restore.restore(draft, matter).output.read_text(encoding="utf-8")
    assert CLIENT in text and OTHER in text and "(206) 555-0142" in text


def test_round_trip_docx_with_placeholder_split_across_runs(matter, tmp_path):
    import docx

    (matter / "letter.txt").write_text(LETTER, encoding="utf-8")
    run(matter)
    d = docx.Document()
    p = d.add_paragraph()
    p.add_run("Dear [CLI")
    p.add_run("ENT], thank you.")
    d.add_paragraph().add_run("Copy: [MANAGER]").bold = True
    draft = tmp_path / "draft.docx"
    d.save(str(draft))
    result = restore.restore(draft, matter)
    back = docx.Document(str(result.output))
    texts = [par.text for par in back.paragraphs]
    assert texts[0] == f"Dear {CLIENT}, thank you."
    assert texts[1] == f"Copy: {STAFF}" and back.paragraphs[1].runs[0].bold


@pytest.mark.parametrize("kind", ["header", "first_page_header", "even_page_header",
                                  "footer", "first_page_footer", "even_page_footer"])
def test_docx_restores_and_counts_every_kind_of_header_and_footer(matter, tmp_path, kind):
    import docx
    from docx.shared import Inches

    (matter / "letter.txt").write_text(LETTER, encoding="utf-8")
    run(matter)
    d = docx.Document()
    d.add_paragraph("Body without placeholders.")
    d.sections[0].different_first_page_header_footer = True
    d.settings.odd_and_even_pages_header_footer = True
    part = getattr(d.sections[0], kind)
    part.paragraphs[0].text = "For [CLIENT]"
    # A pleading's firm block sits in a table; one placeholder here is not in the key.
    part.add_table(1, 1, Inches(3)).cell(0, 0).text = "[MANAGER] [NOPE-9]"
    draft = tmp_path / "pleading.docx"
    d.save(str(draft))
    result = restore.restore(draft, matter)
    back = getattr(docx.Document(str(result.output)).sections[0], kind)
    assert back.paragraphs[0].text == f"For {CLIENT}"
    assert back.tables[0].cell(0, 0).text == f"{STAFF} [NOPE-9]"
    assert (result.replaced, result.distinct, result.unknown) == (2, 2, 1)


def test_docx_header_and_footer_inherited_by_later_sections_counts_once(matter, tmp_path):
    import docx

    (matter / "letter.txt").write_text(LETTER, encoding="utf-8")
    run(matter)
    d = docx.Document()
    d.sections[0].different_first_page_header_footer = True
    d.sections[0].footer.paragraphs[0].text = "[CLIENT] [NOPE-8]"
    d.sections[0].first_page_footer.paragraphs[0].text = "[CLIENT] [NOPE-9]"
    d.add_section()
    d.add_section()
    draft = tmp_path / "sections.docx"
    d.save(str(draft))
    result = restore.restore(draft, matter)
    assert (result.replaced, result.distinct, result.unknown) == (2, 1, 2)


def test_docx_restore_adds_no_header_or_footer_parts(matter, tmp_path):
    import zipfile

    import docx

    (matter / "letter.txt").write_text(LETTER, encoding="utf-8")
    run(matter)
    d = docx.Document()
    d.add_paragraph("Dear [CLIENT],")
    draft = tmp_path / "plain.docx"
    d.save(str(draft))
    out = restore.restore(draft, matter).output

    def parts(path):
        with zipfile.ZipFile(path) as z:
            return sorted(n for n in z.namelist() if re.match(r"word/(header|footer)", n))

    assert parts(draft) == parts(out) == []


def _para(text: str) -> str:
    return f'<w:p><w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>'


def _control(inner: str) -> str:
    """A content control filled from the document's properties (Word refills it on opening)."""
    return ('<w:sdt><w:sdtPr><w:dataBinding w:xpath="/a/b" w:storeItemID="{00000000-0000-0000-0000-000000000001}"/>'
            f"</w:sdtPr><w:sdtContent>{inner}</w:sdtContent></w:sdt>")


_HOLD = "[CLIENT] and [MANAGER], not [NOPE-9]"
_BOX = f"<v:shape><v:textbox><w:txbxContent>{_para(_HOLD)}</w:txbxContent></v:textbox></v:shape>"
# Body XML for each place a placeholder can sit that isn't a plain paragraph or table cell.
_PLACES = {
    "text box": f"<w:p><w:r><w:pict>{_BOX}</w:pict></w:r></w:p>",
    # Word stores a drawn text box twice, the second time for old versions: both change, one counts.
    "text box with its fallback copy":
        f"<w:p><w:r><mc:AlternateContent><mc:Choice Requires=\"wps\"><w:drawing><wps:txbx><w:txbxContent>{_para(_HOLD)}"
        f"</w:txbxContent></wps:txbx></w:drawing></mc:Choice><mc:Fallback><w:pict>{_BOX}</w:pict></mc:Fallback>"
        "</mc:AlternateContent></w:r></w:p>",
    "content control": _control(_para(_HOLD)),
    "content control inside a line": f"<w:p>{_control(f'<w:r><w:t>{_HOLD}</w:t></w:r>')}</w:p>",
    "table inside a content control": _control(f"<w:tbl><w:tr><w:tc>{_para(_HOLD)}</w:tc></w:tr></w:tbl>"),
    "tracked insertion": f'<w:p><w:ins w:id="9" w:author="A"><w:r><w:t>{_HOLD}</w:t></w:r></w:ins></w:p>',
    # A cell three columns wide is one cell, so its unknown placeholder counts once.
    "merged cell": '<w:tbl><w:tblGrid><w:gridCol/><w:gridCol/><w:gridCol/></w:tblGrid><w:tr><w:tc><w:tcPr>'
                   f'<w:gridSpan w:val="3"/></w:tcPr>{_para(_HOLD)}</w:tc></w:tr></w:tbl>',
}


def _check_restored(draft, matter):
    result = restore.restore(draft, matter)
    xml = docx_xml(result.output)
    assert "[CLIENT]" not in xml and "[MANAGER]" not in xml
    assert f"{CLIENT} and {STAFF}, not [NOPE-9]" in xml
    assert (result.replaced, result.distinct, result.unknown) == (2, 2, 1)
    return xml


@pytest.mark.parametrize("place", _PLACES)
def test_docx_restores_and_counts_everywhere_text_can_sit(matter, tmp_path, place):
    import docx
    from docx.oxml import parse_xml

    (matter / "letter.txt").write_text(LETTER, encoding="utf-8")
    run(matter)
    d = docx.Document()
    ns = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:v="urn:schemas-microsoft-com:vml" '
          'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
          'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"')
    for el in parse_xml(f"<w:body {ns}>{_PLACES[place]}</w:body>"):
        d.element.body.insert(0, el)
    draft = tmp_path / "draft.docx"
    d.save(str(draft))
    # A control still bound to the properties would show the placeholder again.
    assert "dataBinding" not in _check_restored(draft, matter)


@pytest.mark.parametrize("kind", ["footnote", "endnote"])
def test_docx_restores_and_counts_in_notes(matter, tmp_path, kind):
    import io

    import docx

    (matter / "letter.txt").write_text(LETTER, encoding="utf-8")
    run(matter)
    buf = io.BytesIO()
    docx.Document().save(buf)
    draft = tmp_path / "draft.docx"
    draft.write_bytes(_add_footnote(buf.getvalue(), _HOLD, kind))
    _check_restored(draft, matter)
    docx.Document(str(tmp_path / "draft - restored.docx"))     # still a file Word tools can open


def test_docx_restores_and_counts_in_a_comment(matter, tmp_path):
    import docx

    (matter / "letter.txt").write_text(LETTER, encoding="utf-8")
    run(matter)
    d = docx.Document()
    d.add_comment(d.add_paragraph("Text.").runs[0], text=_HOLD, author="A", initials="A")
    draft = tmp_path / "draft.docx"
    d.save(str(draft))
    _check_restored(draft, matter)


def test_docx_split_placeholder_keeps_the_formatting_and_tabs_around_it(matter, tmp_path):
    import docx

    (matter / "letter.txt").write_text(LETTER, encoding="utf-8")
    run(matter)
    d = docx.Document()
    p = d.add_paragraph()
    p.add_run("Re:\t").italic = True
    p.add_run("[CLI").bold = True
    p.add_run("ENT], tenant")
    draft = tmp_path / "draft.docx"
    d.save(str(draft))
    back = docx.Document(str(restore.restore(draft, matter).output)).paragraphs[0]
    assert [r.text for r in back.runs] == ["Re:\t", CLIENT, ", tenant"]
    assert [bool(r.italic) for r in back.runs] == [True, False, False]
    assert [bool(r.bold) for r in back.runs] == [False, True, False]


def test_docx_value_with_line_breaks_and_a_placeholder_it_cannot_edit(tmp_path):
    """Values with a line break show it, and a placeholder typed with a non-breaking hyphen
    (an element, not text) is reported instead of passed over."""
    import docx

    d = docx.Document()
    d.add_paragraph("At [ADDRESS-1], for [CLIENT][CLIENT].")
    r = d.add_paragraph("By [PERSON").runs[0]._r
    r.append(r.makeelement(docx.oxml.ns.qn("w:noBreakHyphen"), {}))
    d.paragraphs[1].add_run("1].")
    src, out = tmp_path / "a.docx", tmp_path / "b.docx"
    d.save(str(src))
    stats = restore._new_stats()
    restore._restore_docx(src, out, {"ADDRESS-1": "1 Fake St\nFaketown\tWA", "CLIENT": CLIENT, "PERSON-1": OTHER}, stats)
    texts = [p.text for p in docx.Document(str(out)).paragraphs]
    assert texts[0] == f"At 1 Fake St\nFaketown\tWA, for {CLIENT}{CLIENT}."
    assert texts[1] == "By [PERSON-1]."
    assert (stats["replaced"], stats["unknown"]) == (3, 1)


def test_draft_inside_redacted_folder_restores_to_private_folder(matter):
    (matter / "letter.txt").write_text(LETTER, encoding="utf-8")
    run(matter)
    draft = out_dir(matter) / "draft.txt"
    draft.write_text("To [CLIENT].", encoding="utf-8")
    result = restore.restore(draft, out_dir(matter))  # --matter given as the redacted folder works too
    assert result.output.parent == matter / "_redact" / "restored"
    assert not (out_dir(matter) / "draft - restored.txt").exists()


# ── Court copies (restore --court) ─────────────────────────────────────────

def _court_matter(matter):
    """A letter with an SSN, a card number and a WA driver licence; returns its placeholders."""
    (matter / "letter.txt").write_text(LETTER + f"Driver license {FAKE_DL}.\n", encoding="utf-8")
    run(matter)
    text = next(iter(outputs(matter).values()))
    find = lambda prefix: re.search(rf"\[({prefix}-\d+)\]", text).group(1)  # noqa: E731
    return find("SSN"), find("CARD"), find("DRIVER-LICENSE")


def test_mask_last4_keeps_separators_and_the_last_four():
    assert restore.mask_last4(SSN) == "XXX-XX-6012"
    assert restore.mask_last4(CARD) == "XXXX XXXX XXXX 1111"
    assert restore.mask_last4("GB82 WEST 1234 5698 7654 32") == "XXXX XXXX XXXX XXXX XX54 32"
    assert restore.mask_last4("1234") == "XXXX"     # four or fewer: nothing left to show


def test_court_copy_cuts_ids_to_last_four_and_withholds_licences(matter, tmp_path):
    ssn, card, dl = _court_matter(matter)
    draft = tmp_path / "declaration.md"
    draft.write_text(f"I, [CLIENT] ([CLIENT-EMAIL]), SSN [{ssn}], card [{card}], license [{dl}].\n",
                     encoding="utf-8")
    result = restore.restore(draft, matter, court=True)
    assert result.output == tmp_path / "declaration - court copy.md"
    text = result.output.read_text(encoding="utf-8")
    assert CLIENT in text and CLIENT_EMAIL in text
    assert "XXX-XX-6012" in text and SSN not in text
    assert "XXXX XXXX XXXX 1111" in text and CARD not in text
    assert "license [REDACTED]" in text and FAKE_DL not in text
    assert (result.masked, result.withheld, result.unknown) == (2, 1, 0)
    # The ordinary restore is unchanged: everything comes back in full.
    plain = restore.restore(draft, matter).output.read_text(encoding="utf-8")
    assert SSN in plain and CARD in plain and FAKE_DL in plain


def test_court_copy_docx_with_placeholder_split_across_runs(matter, tmp_path):
    import docx

    ssn, _card, dl = _court_matter(matter)
    d = docx.Document()
    p = d.add_paragraph()
    p.add_run(f"SSN [{ssn[:2]}")
    p.add_run(f"{ssn[2:]}] and license [{dl}] for [CLIENT].")
    draft = tmp_path / "declaration.docx"
    d.save(str(draft))
    result = restore.restore(draft, matter, court=True)
    text = docx.Document(str(result.output)).paragraphs[0].text
    assert text == f"SSN XXX-XX-6012 and license [REDACTED] for {CLIENT}."
    assert (result.masked, result.withheld, result.unknown) == (1, 1, 0)


def test_court_copy_applies_its_rules_in_a_first_page_footer(matter, tmp_path):
    import docx

    ssn, _card, dl = _court_matter(matter)
    d = docx.Document()
    d.sections[0].different_first_page_header_footer = True
    d.sections[0].first_page_footer.paragraphs[0].text = f"[CLIENT], SSN [{ssn}], license [{dl}]"
    draft = tmp_path / "declaration.docx"
    d.save(str(draft))
    result = restore.restore(draft, matter, court=True)
    footer = docx.Document(str(result.output)).sections[0].first_page_footer
    assert footer.paragraphs[0].text == f"{CLIENT}, SSN XXX-XX-6012, license [REDACTED]"
    assert (result.masked, result.withheld, result.unknown) == (1, 1, 0)


def _config_with(tmp_path, court_filing: str):
    cfg = tmp_path / "config"
    shutil.copytree(CONFIG, cfg)
    toml = (cfg / "profiles.toml").read_text(encoding="utf-8")
    toml = toml[: toml.index("[court_filing]")] + court_filing
    (cfg / "profiles.toml").write_text(toml, encoding="utf-8")
    return cfg


def test_court_copy_rules_come_from_profiles_toml(matter, tmp_path):
    ssn, card, dl = _court_matter(matter)
    cfg = _config_with(tmp_path, '[court_filing]\nlast4 = ["DRIVER-LICENSE"]\nwithhold = ["SSN", "CARD"]\n'
                                 'withheld_text = "[omitted per GR 31]"\n')
    draft = tmp_path / "d.txt"
    draft.write_text(f"[{ssn}] [{card}] [{dl}]", encoding="utf-8")
    text = restore.restore(draft, matter, court=True, config=cfg).output.read_text(encoding="utf-8")
    assert text == "[omitted per GR 31] [omitted per GR 31] XXXXXXXXX12Q"


@pytest.mark.parametrize("table, message", [
    ('[court_filing]\nlast4 = ["SSN"]\nwithhold = ["SSN"]\n', "both last4 and withhold"),
    ('[court_filing]\nlast4 = ["BANANA"]\n', "unknown categories"),
    ('[court_filing]\nwithheld_text = "  "\n', "must not be empty"),
])
def test_court_filing_config_errors(matter, tmp_path, table, message):
    _court_matter(matter)
    draft = tmp_path / "d.txt"
    draft.write_text("[CLIENT]", encoding="utf-8")
    with pytest.raises(UsageError, match=message):
        restore.restore(draft, matter, court=True, config=_config_with(tmp_path, table))
