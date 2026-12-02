# Project author: Oluwamayowa

"""CAR Word/PDF exports using the original 17-page NDPC Schedule 2 layouts.

Install resources/car_original.docx (editable 17-page Word master) and
resources/car_original.pdf (the official 17-page PDF). Do not use generic
reports here. Both formats mark the client's choices in their native tables.
"""
from __future__ import annotations

import io
import re
import unicodedata
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

TEMPLATES = Path(__file__).resolve().parent / "resources"
WORD_TEMPLATE = TEMPLATES / "car_original.docx"
PDF_TEMPLATE = TEMPLATES / "car_original.pdf"

# Page/row locations come directly from the original Schedule 2 form.
YES_NO = {
    "P1-A-01": (0, 10), "P1-A-02": (0, 11),
    "P1-A-04": (0, 13), "P1-A-05": (0, 14),
    "P1-A-06": (0, 15), "P1-A-07": (0, 16),
    "P1-A-08": (1, 1), "P1-A-09": (1, 2),
    "P1-A-10": (1, 3), "P1-A-11": (1, 4),
    "P3-A-01": (10, 2), "P3-A-02": (10, 3),
    "P3-A-03": (10, 4), "P3-B-01": (11, 2),
    "P3-B-02": (11, 3), "P3-C-01": (11, 7),
    "P3-C-03": (13, 8), "P3-C-04": (13, 9),
    "P3-C-05": (13, 10), "P4-01": (14, 2),
    "P4-04": (15, 2), "P5-01": (15, 5),
    "P5-02": (15, 6),
}


def _positions(*groups):
    return [(p, row) for p, rows in groups for row in rows]


OPTIONS = {
    "P1-A-12": _positions((1, [5, 6]), (2, range(1, 9)), (3, range(1, 5))),
    "P1-B": _positions((3, range(7, 10)), (4, range(1, 6)), (5, [0])),
    "P1-C": _positions((5, range(3, 9))),
    "P1-D": _positions((5, range(18, 24))),
    "P2-A": _positions((5, range(28, 32)), (6, range(1, 11)), (7, range(1, 3))),
    "P2-B": _positions((7, range(3, 12))),
    "P2-C": _positions((7, range(13, 19)), (8, range(0, 5))),
    "P2-D": _positions((8, range(5, 9)), (9, [5])),
    "P2-D-STD": _positions((9, range(6, 13))),
    "P3-A-04": _positions((10, range(5, 11))),
    "P3-B-03": _positions((11, range(4, 7))),
    "P3-C-02": _positions((12, range(1, 13)), (13, range(1, 7))),
    "P4-02": _positions((14, [3, 4])),
    "P4-03": _positions((14, range(5, 12)), (15, [0, 1])),
    "P5-03": _positions((15, range(8, 15)), (16, [1])),
    "P5-04": _positions((16, range(3, 8))),
}

REPEATED_LAWFUL_BASES = _positions((5, range(11, 17)))
CLOSE_STANDARDS = _positions((8, [9]), (9, range(0, 5)))

DETAIL_CELLS = {
    "P1-A-01__detail": (0, 10, 5, "Registration number"),
    "P1-A-05__detail": (0, 14, 5, "Accreditation number"),
    "P1-A-07__detail": (0, 16, 5, "CPD credit"),
    "P4-05": (15, 3, 7, "Destination countries"),
    "P1-A-03": (0, 12, 5, "DPO appointment"),
}

PROFILE = (
    (0, "Name of Organisation", "organization"),
    (1, "Address", "address"),
    (2, "Phone", "phone"),
    (3, "DPO's Name", "dpo_name"),
    (4, "DPCO's Name", "dpco_name"),
    (5, "Sector", "sector"),
    (6, "Estimated Number of Data Subjects", "data_subjects"),
)


def _str(value):
    if value is None:
        return ""
    return ", ".join(map(str, value)) if isinstance(value, list) else str(value)


def _word_cell(cell, value, size=8):
    p = cell.paragraphs[0]
    p.clear()
    run = p.add_run(str(value))
    run.font.size = Pt(size)
    run.font.name = "Times New Roman"


def _shade(cell, colour="D7F3DF"):
    tc_pr = cell._tc.get_or_add_tcPr()
    element = tc_pr.find(qn("w:shd"))
    if element is None:
        element = OxmlElement("w:shd")
        tc_pr.append(element)
    element.set(qn("w:fill"), colour)
    for p in cell.paragraphs:
        for run in p.runs:
            run.font.bold = True
            run.font.color.rgb = RGBColor(17, 88, 47)


def _answer_cell(row):
    choices = row.cells[5:]
    return max(
        choices,
        key=lambda c: len(c.text.strip())
    ) if choices else row.cells[-1]


def _set_yn(doc, question, value):
    if value not in ("Yes", "No") or question not in YES_NO:
        return
    page, row = YES_NO[question]
    cells = doc.tables[page].rows[row].cells
    target = cells[3 if value == "Yes" else 4]

    if target.text.strip().lower() not in ("yes", "no"):
        _word_cell(target, "X", size=10)
        target.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
    _shade(target)


def _positions_for(question, answers):
    positions = OPTIONS.get(question, [])
    if question == "P2-D-STD":
        grade = answers.get("P2-D", "")
        if str(grade).startswith("Close to Industry Grade"):
            positions = list(CLOSE_STANDARDS) + [(9, 12)]
    return positions


def _selected_indices(question, value, data):
    if value is None or value == "":
        return []

    if isinstance(value, str):
        values = {value}
    elif isinstance(value, list):
        values = set(value)
    else:
        return []

    return [
        idx
        for idx, option in enumerate(question.get("options", []))
        if option in values
    ]


def _put_detail(doc, question_id, value):
    if not value or question_id not in DETAIL_CELLS:
        return
    page, row, col, label = DETAIL_CELLS[question_id]
    _word_cell(
        doc.tables[page].rows[row].cells[col],
        f"{label}: {_str(value)}",
        size=7.4
    )


def _fill_profile(doc, task, profile):
    mapped = {
        "organization": task["organization"],
        "address": profile.get("address", ""),
        "phone": profile.get("phone", ""),
        "dpo_name": profile.get("dpo_name", ""),
        "dpco_name": profile.get("dpco_name", ""),
        "sector": profile.get("sector", ""),
        "data_subjects": profile.get("data_subjects", ""),
    }

    for r, label, key in PROFILE:
        if mapped.get(key):
            cell = doc.tables[0].rows[r].cells[0]
            _word_cell(
                cell,
                f"{label}: {_str(mapped[key])}",
                size=7.3
            )

    for row, key in (
        (2, "client_email"),
        (3, "dpo_email"),
        (4, "dpco_email")
    ):
        email = (
            task["client_email"]
            if key == "client_email"
            else profile.get(key, "")
        )
        if email:
            _word_cell(
                doc.tables[0].rows[row].cells[4],
                f"Email: {email}",
                size=7.3
            )


def _supplementary_records(data, answers):
    """Only details that cannot fit in an existing regulator-form cell."""
    original = set(YES_NO) | set(OPTIONS) | {
        "P1-A-03", "P4-05"
    }
    records = []

    for section in data.get("sections", []):
        for question in section.get("questions", []):
            qid = question["id"]
            value = answers.get(qid)

            if qid not in original and value:
                records.append((
                    section["name"],
                    question["prompt"],
                    _str(value)
                ))

            for idx in question.get("fact_options", []):
                fact = answers.get(f"{qid}__fact__{idx}")
                if fact:
                    records.append((
                        section["name"],
                        f"{question['prompt']} — fact {idx + 1}",
                        _str(fact)
                    ))

    countries = _str(answers.get("P4-05"))
    if len(countries) > 65:
        records.append((
            "Part 4 — Cross-Border Data Transfer",
            "Full list of destination countries",
            countries
        ))

    return records


def _append_custom_answers(doc, data, answers):
    extra = _supplementary_records(data, answers)
    if not extra:
        return

    doc.add_page_break()
    doc.add_heading("Additional CAR Response Details", 1)

    for section_name, prompt, answer in extra:
        doc.add_heading(section_name, 2)
        doc.add_paragraph(prompt)
        doc.add_paragraph("Answer: " + answer)


def _filled_word(task, data, answers, profile):
    if not WORD_TEMPLATE.is_file():
        raise RuntimeError(
            "Missing original CAR Word template: resources/car_original.docx"
        )

    doc = Document(WORD_TEMPLATE)

    if len(doc.tables) != 17:
        raise RuntimeError(
            "The CAR Word template must contain the original 17 page tables"
        )

    _fill_profile(doc, task, profile)

    for key, value in answers.items():
        _set_yn(doc, key, value)
        _put_detail(doc, key, value)

    for section in data.get("sections", []):
        for question in section.get("questions", []):
            qid = question["id"]
            value = answers.get(qid)

            if qid not in OPTIONS or not value:
                continue

            positions = _positions_for(qid, answers)

            for idx in _selected_indices(question, value, data):
                if idx < len(positions):
                    p, r = positions[idx]
                    _shade(
                        _answer_cell(doc.tables[p].rows[r])
                    )

                    if qid == "P1-C":
                        p2, r2 = REPEATED_LAWFUL_BASES[idx]
                        _shade(
                            _answer_cell(doc.tables[p2].rows[r2])
                        )

            for idx in question.get("fact_options", []):
                detail = answers.get(
                    f"{qid}__fact__{idx}"
                )

                if detail and idx < len(positions):
                    p, r = positions[idx]
                    cell = _answer_cell(
                        doc.tables[p].rows[r]
                    )
                    old_text = cell.text
                    replacement = re.sub(
                        r"-{5,}",
                        str(detail),
                        old_text,
                        count=1
                    )

                    if replacement != old_text:
                        _word_cell(
                            cell,
                            replacement,
                            size=7.4
                        )
                        _shade(cell)

    _append_custom_answers(doc, data, answers)
    return doc


def car_document_bytes(task, data, answers, profile, submitted):
    doc = _filled_word(
        task, data, answers, profile
    )
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _locate(page, text, x_min=0):
    words = " ".join(str(text).split()).split()

    for n in (8, 7, 6, 5, 4, 3, 2, 1):
        if len(words) < n:
            continue

        target = " ".join(words[:n])
        results = [
            rect for rect in page.search_for(target)
            if rect.x0 >= x_min
        ]

        if results:
            return results[0]

    return None


def _pdf_draw_text(
    page, rect, value, x,
    fontsize=7.5, below=False
):
    if not rect or not value:
        return

    safe = (
        unicodedata.normalize("NFKD", str(value))
        .encode("ascii", "ignore")
        .decode()
    )

    page.insert_text(
        (x, rect.y1 + (10 if below else -2)),
        safe[:85],
        fontsize=fontsize,
        color=(0.08, 0.29, 0.61),
        overlay=True
    )


def _pdf_yn(pdf, question, value, definition):
    if value not in ("Yes", "No") or question not in YES_NO:
        return

    page_idx, _ = YES_NO[question]
    page = pdf[page_idx]

    prompt = definition.get(
        question, {}
    ).get("prompt", "")

    rect = _locate(
        page,
        prompt,
        x_min=110
    )

    if not rect:
        return

    x = (
        (253 if value == "Yes" else 274)
        if question == "P4-04"
        else (295 if value == "Yes" else 329)
    )

    page.insert_text(
        (
            x,
            rect.y0 + (
                20
                if page_idx >= 10 and question != "P4-04"
                else 8
            )
        ),
        "X",
        fontsize=9,
        color=(0, 0.35, 0.7),
        overlay=True
    )


def _pdf_mark_option(
    pdf, qid, idx, option, answers
):
    positions = _positions_for(
        qid, answers
    )

    if idx >= len(positions):
        return

    page_idx, _ = positions[idx]
    page = pdf[page_idx]

    rect = _locate(
        page,
        option,
        x_min=337
    )

    if rect:
        page.insert_text(
            (342, rect.y0 + 9),
            "X",
            fontsize=8.0,
            color=(0.03, 0.38, 0.65),
            overlay=True
        )

    if qid == "P1-C":
        r = _locate(
            pdf[5],
            option,
            x_min=337
        )

        if r:
            matches = [
                c for c in pdf[5].search_for(
                    " ".join(str(option).split()[:3])
                )
                if c.x0 > 337
            ]

            if len(matches) >= 2:
                duplicate = matches[1]
                pdf[5].insert_text(
                    (342, duplicate.y0 + 9),
                    "X",
                    fontsize=8,
                    color=(0.03, 0.38, 0.65)
                )


def car_pdf_bytes(task, data, answers, profile, submitted):
    try:
        import fitz
    except ImportError as error:
        raise RuntimeError(
            "Install PyMuPDF in the NDPA app virtualenv "
            "to export original-layout CAR PDF"
        ) from error

    if not PDF_TEMPLATE.is_file():
        raise RuntimeError(
            "Missing original CAR PDF: resources/car_original.pdf"
        )

    pdf = fitz.open(PDF_TEMPLATE)

    if len(pdf) != 17:
        raise RuntimeError(
            "The CAR PDF template must contain exactly the original 17 pages"
        )

    first = pdf[0]

    fields = [
        ("Name of Organisation", task["organization"]),
        ("Address", profile.get("address")),
        ("Phone", profile.get("phone")),
        ("Sector", profile.get("sector")),
        (
            "Estimated Number of Data Subjects",
            profile.get("data_subjects")
        ),
        ("DPO’s Name", profile.get("dpo_name")),
        ("DPCO’s Name", profile.get("dpco_name")),
    ]

    for label, val in fields:
        if val:
            r = _locate(first, label)
            if r:
                x = min(r.x1 + 8, 380)
                _pdf_draw_text(
                    first,
                    r,
                    _str(val),
                    x,
                    fontsize=7.3
                )

    for label, val, occurrence in [
        ("Email", task["client_email"], 0),
        ("Email", profile.get("dpo_email"), 1),
        ("Email", profile.get("dpco_email"), 2),
    ]:
        matches = first.search_for(label)

        if val and len(matches) > occurrence:
            _pdf_draw_text(
                first,
                matches[occurrence],
                val,
                357,
                fontsize=6.8
            )

    definitions = {
        q["id"]: q
        for s in data.get("sections", [])
        for q in s.get("questions", [])
    }

    for key, value in answers.items():
        _pdf_yn(
            pdf, key, value, definitions
        )

    for qid, (p, _, _, label) in DETAIL_CELLS.items():
        val = answers.get(qid)

        if not val:
            continue

        source = {
            "P1-A-01__detail": "Provide Registration number.",
            "P1-A-05__detail": "Provide Accreditation number.",
            "P1-A-07__detail": "Provide Continuous Professional",
            "P4-05": "Select Countries.",
            "P1-A-03": "Is the DPO a member",
        }[qid]

        rect = _locate(
            pdf[p], source
        )

        if rect:
            x = (
                370
                if qid == "P1-A-03"
                else max(rect.x0, 350)
            )

            _pdf_draw_text(
                pdf[p],
                rect,
                f"{label}: {_str(val)}",
                x,
                fontsize=6.7,
                below=True
            )

    for sec in data.get("sections", []):
        for q in sec.get("questions", []):
            qid = q["id"]

            if qid not in OPTIONS:
                continue

            for idx in _selected_indices(
                q,
                answers.get(qid),
                data
            ):
                _pdf_mark_option(
                    pdf,
                    qid,
                    idx,
                    q["options"][idx],
                    answers
                )

    # Preserve all original pages. Extra questions and factual
    # responses that cannot fit in the existing form go into
    # an appendix, rather than replacing the regulator's form.
    extras = _supplementary_records(
        data, answers
    )

    if extras:
        page = pdf.new_page(
            width=612,
            height=792
        )

        y = 65

        page.insert_text(
            (58, y),
            "ADDITIONAL CAR QUESTIONS - COMPLETED RESPONSES",
            fontsize=12,
            color=(0.08, 0.29, 0.61)
        )

        y += 32

        for section_name, prompt, answer in extras:
            if y > 695:
                page = pdf.new_page(
                    width=612,
                    height=792
                )
                y = 65

            for line in (
                section_name,
                prompt,
                "Answer: " + answer
            ):
                words = str(line).split()
                wrapped = []
                chunk = ""

                for word in words:
                    if len(chunk) + len(word) + 1 > 95:
                        wrapped.append(chunk)
                        chunk = word
                    else:
                        chunk = (
                            chunk + " " + word
                        ).strip()

                if chunk:
                    wrapped.append(chunk)

                for item in wrapped:
                    if y > 716:
                        page = pdf.new_page(
                            width=612,
                            height=792
                        )
                        y = 65

                    page.insert_text(
                        (58, y),
                        unicodedata.normalize(
                            "NFKD", item
                        ).encode(
                            "ascii", "ignore"
                        ).decode(),
                        fontsize=8.5
                    )
                    y += 13

            y += 13

    out = pdf.tobytes(
        garbage=3,
        deflate=True
    )
    pdf.close()

    return out

