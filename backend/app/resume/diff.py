"""
app/resume/diff.py — GitHub-style diff engine for resume sections.

Computes word-level diffs between two ResumeData objects.
"""

from __future__ import annotations

import difflib
from typing import List, Optional, Tuple

from app.resume.models import ResumeData
from app.resume.schemas import DiffSection, DiffResponse


def _word_diff(original: str, new: str) -> List[dict]:
    """
    Compute word-level diff between two strings.
    Returns list of chunks: {"type": "added|removed|unchanged", "text": "..."}
    """
    orig_words = original.split()
    new_words = new.split()

    matcher = difflib.SequenceMatcher(None, orig_words, new_words)
    chunks = []

    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op == "equal":
            chunks.append({"type": "unchanged", "text": " ".join(orig_words[i1:i2])})
        elif op == "insert":
            chunks.append({"type": "added", "text": " ".join(new_words[j1:j2])})
        elif op == "delete":
            chunks.append({"type": "removed", "text": " ".join(orig_words[i1:i2])})
        elif op == "replace":
            chunks.append({"type": "removed", "text": " ".join(orig_words[i1:i2])})
            chunks.append({"type": "added", "text": " ".join(new_words[j1:j2])})

    return chunks


def _classify_diff(original: str, new_text: str) -> Tuple[str, List[dict]]:
    """Classify overall change type and return word chunks."""
    if not original and new_text:
        return "added", [{"type": "added", "text": new_text}]
    if original and not new_text:
        return "removed", [{"type": "removed", "text": original}]
    if original == new_text:
        return "unchanged", [{"type": "unchanged", "text": original}]

    chunks = _word_diff(original, new_text)
    return "modified", chunks


def compute_resume_diff(
    original: ResumeData,
    tailored: ResumeData,
    section: Optional[str] = None,
) -> DiffResponse:
    """
    Compute GitHub-style diff between two ResumeData objects.
    """
    diffs: List[DiffSection] = []
    additions = 0
    removals = 0
    modifications = 0
    evaluated_fields = 0

    def add_diff(sec: str, field: str, orig: str, new: str):
        nonlocal additions, removals, modifications, evaluated_fields
        evaluated_fields += 1
        diff_type, chunks = _classify_diff(orig, new)
        if diff_type == "unchanged":
            return
        d = DiffSection(
            section=sec,
            field=field,
            diff_type=diff_type,
            original_text=orig,
            new_text=new,
            chunks=chunks,
        )
        diffs.append(d)
        if diff_type == "added":
            additions += 1
        elif diff_type == "removed":
            removals += 1
        elif diff_type == "modified":
            modifications += 1

    def _diff_entries(sec_name: str, orig_items, new_items, format_label, diff_fields):
        # Match by id only when every non-empty id in both lists is unique
        orig_ids = [e.id for e in orig_items if e.id]
        new_ids = [e.id for e in new_items if e.id]
        use_ids = (
            len(orig_ids) == len(orig_items)
            and len(new_ids) == len(new_items)
            and len(set(orig_ids)) == len(orig_ids)
            and len(set(new_ids)) == len(new_ids)
        )

        if use_ids:
            orig_map = {e.id: e for e in orig_items}
            matched_ids = set()
            for item in new_items:
                orig_item = orig_map.get(item.id)
                if not orig_item:
                    diff_fields(sec_name, format_label(item), None, item)
                    continue
                matched_ids.add(item.id)
                diff_fields(sec_name, format_label(item), orig_item, item)
            for orig_item in orig_items:
                if orig_item.id not in matched_ids:
                    diff_fields(sec_name, format_label(orig_item), orig_item, None)
        else:
            for idx in range(max(len(orig_items), len(new_items))):
                orig_item = orig_items[idx] if idx < len(orig_items) else None
                new_item = new_items[idx] if idx < len(new_items) else None
                label_item = new_item or orig_item
                diff_fields(sec_name, format_label(label_item, idx), orig_item, new_item)

    # Personal info (when full diff requested)
    if not section or section == "personal":
        for field in ("name", "email", "phone", "location", "linkedin", "github", "website", "portfolio"):
            add_diff("personal", field, getattr(original.personal, field), getattr(tailored.personal, field))

    # Summary
    if not section or section == "summary":
        add_diff("summary", "text", original.summary, tailored.summary)
        add_diff("headline", "text", original.headline, tailored.headline)

    # Skills
    if not section or section == "skills":
        orig_skills = " | ".join(
            f"{sg.category}: {', '.join(sg.skills)}" for sg in original.skills if sg.skills
        )
        new_skills = " | ".join(
            f"{sg.category}: {', '.join(sg.skills)}" for sg in tailored.skills if sg.skills
        )
        add_diff("skills", "all", orig_skills, new_skills)

    # Experience
    if not section or section == "experience":
        def _exp_label(e, idx=0):
            return e.company or e.role or f"Position #{idx + 1}"

        def _diff_exp(sec_name, label, orig_e, new_e):
            if orig_e is None:
                add_diff(sec_name, f"{label} - {new_e.role}".strip(" -"), "", "\n".join(new_e.bullets))
                return
            if new_e is None:
                add_diff(sec_name, f"{label} - {orig_e.role}".strip(" -"), "\n".join(orig_e.bullets), "")
                return
            if orig_e.role != new_e.role:
                add_diff(sec_name, f"{label} — role", orig_e.role, new_e.role)
            if orig_e.company != new_e.company:
                add_diff(sec_name, f"{label} — company", orig_e.company, new_e.company)
            for i, (ob, nb) in enumerate(zip(orig_e.bullets, new_e.bullets)):
                add_diff(sec_name, f"{label} — bullet {i+1}", ob, nb)
            if len(new_e.bullets) > len(orig_e.bullets):
                for nb in new_e.bullets[len(orig_e.bullets):]:
                    add_diff(sec_name, f"{label} — new bullet", "", nb)
            elif len(orig_e.bullets) > len(new_e.bullets):
                for ob in orig_e.bullets[len(new_e.bullets):]:
                    add_diff(sec_name, f"{label} — removed bullet", ob, "")

        _diff_entries("experience", original.experience, tailored.experience, _exp_label, _diff_exp)

    # Projects
    if not section or section == "projects":
        def _proj_label(p, idx=0):
            return p.name or f"Project #{idx + 1}"

        def _diff_proj(sec_name, label, orig_p, new_p):
            if orig_p is None:
                add_diff(sec_name, label, "", new_p.description or "\n".join(new_p.bullets))
                return
            if new_p is None:
                add_diff(sec_name, label, orig_p.description or "\n".join(orig_p.bullets), "")
                return
            add_diff(sec_name, f"{label} — description", orig_p.description, new_p.description)
            for i, (ob, nb) in enumerate(zip(orig_p.bullets, new_p.bullets)):
                add_diff(sec_name, f"{label} — bullet {i+1}", ob, nb)
            if len(new_p.bullets) > len(orig_p.bullets):
                for nb in new_p.bullets[len(orig_p.bullets):]:
                    add_diff(sec_name, f"{label} — new bullet", "", nb)
            elif len(orig_p.bullets) > len(new_p.bullets):
                for ob in orig_p.bullets[len(new_p.bullets):]:
                    add_diff(sec_name, f"{label} — removed bullet", ob, "")

        _diff_entries("projects", original.projects, tailored.projects, _proj_label, _diff_proj)

    # Education, Certifications, Achievements, Languages (when full diff requested)
    if not section or section == "education":
        orig_edu = "\n".join(
            f"{e.institution} — {e.degree} {e.field_of_study} ({e.start_date}-{e.end_date}) {e.gpa}".strip()
            for e in original.education
        )
        new_edu = "\n".join(
            f"{e.institution} — {e.degree} {e.field_of_study} ({e.start_date}-{e.end_date}) {e.gpa}".strip()
            for e in tailored.education
        )
        add_diff("education", "entries", orig_edu, new_edu)

    if not section or section == "certifications":
        orig_certs = "\n".join(f"{c.name} — {c.issuer} ({c.date})".strip() for c in original.certifications)
        new_certs = "\n".join(f"{c.name} — {c.issuer} ({c.date})".strip() for c in tailored.certifications)
        add_diff("certifications", "entries", orig_certs, new_certs)

    if not section or section == "achievements":
        orig_ach = "\n".join(f"{a.title}: {a.description}".strip(": ") for a in original.achievements)
        new_ach = "\n".join(f"{a.title}: {a.description}".strip(": ") for a in tailored.achievements)
        add_diff("achievements", "entries", orig_ach, new_ach)

    if not section or section == "languages":
        orig_lang = ", ".join(f"{l.language} ({l.proficiency})" if l.proficiency else l.language for l in original.languages)
        new_lang = ", ".join(f"{l.language} ({l.proficiency})" if l.proficiency else l.language for l in tailored.languages)
        add_diff("languages", "entries", orig_lang, new_lang)

    total = additions + removals + modifications
    change_pct = round((total / max(evaluated_fields, 1)) * 100, 1)

    return DiffResponse(
        sections=diffs,
        total_additions=additions,
        total_removals=removals,
        total_modifications=modifications,
        change_percentage=change_pct,
    )
