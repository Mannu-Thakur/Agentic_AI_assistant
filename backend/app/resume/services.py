"""
app/resume/services.py — Orchestration layer for tailoring, suggestions, and ATS evaluation.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Dict, List, Optional, Tuple

from app.resume.models import ResumeData, JDAnalysis, SkillGroup, ExperienceEntry, ProjectEntry
from app.resume.schemas import TailorResumeRequest, TailorResumeResponse, SuggestionResult
from app.resume.prompts import (
    TAILOR_SYSTEM, TAILOR_ALL_USER, TAILOR_SUMMARY_USER,
    TAILOR_SKILLS_USER, TAILOR_EXPERIENCE_USER, TAILOR_PROJECTS_USER,
    SUGGESTION_PROMPTS
)
from app.resume.llm import call_llm_json, last_model_used
from app.resume.ats import _STRONG_ACTION_VERBS, _term_in_text

logger = logging.getLogger("app.resume.services")


_WEAK_VERB_PREFIXES = [
    (re.compile(r"^(?:was\s+)?responsible\s+for\s+", re.I), ["Owned", "Led", "Managed", "Directed", "Drove"]),
    (re.compile(r"^(?:helped\s+(?:with|to|in)|assisted\s+(?:with|in))\s+", re.I), ["Supported", "Engineered", "Delivered", "Streamlined", "Accelerated"]),
    (re.compile(r"^(?:worked\s+on|was\s+involved\s+in|participated\s+in|contributed\s+to)\s+", re.I), ["Developed", "Built", "Implemented", "Executed", "Delivered"]),
    (re.compile(r"^(?:dealt\s+with|handled|tasked\s+with)\s+", re.I), ["Resolved", "Managed", "Streamlined", "Optimized", "Orchestrated"]),
]


def _rule_based_tailor_fallback(resume: ResumeData, jd: JDAnalysis, section: str, style: str) -> ResumeData:
    """Align existing resume facts without creating candidate biography."""
    tailored = resume.model_copy(deep=True)

    # A target role is a positioning choice. The JD alone is never evidence for
    # skills, experience, projects, or education.
    if not tailored.headline and jd.role:
        tailored.headline = jd.role

    if section in ("all", "skills"):
        evidence = list(dict.fromkeys(
            [skill for group in resume.skills for skill in group.skills]
            + [tech for entry in resume.experience for tech in entry.technologies]
            + [tech for project in resume.projects for tech in project.technologies]
        ))
        if not tailored.skills and evidence:
            tailored.skills = [SkillGroup(category="Technical Skills", skills=evidence)]
        elif tailored.skills:
            relevant = {
                value.casefold()
                for value in (jd.required_skills + jd.technologies + jd.keywords)
            }
            for group in tailored.skills:
                group.skills = sorted(
                    dict.fromkeys(group.skills),
                    key=lambda value: (value.casefold() not in relevant, value.casefold()),
                )

    return tailored


def _number_claims(text: str) -> set[str]:
    return {match.replace(",", "") for match in re.findall(r"\b\d[\d,]*(?:\.\d+)?%?\b", text or "")}


def _strip_none_recursive(obj):
    if isinstance(obj, dict):
        return {k: _strip_none_recursive(v) for k, v in obj.items() if v is not None}
    if isinstance(obj, list):
        return [_strip_none_recursive(v) for v in obj if v is not None]
    return obj


def _preserve_source_facts(
    source: ResumeData,
    tailored: ResumeData,
    jd: JDAnalysis,
    allow_bullet_reduction: bool = False,
) -> ResumeData:
    """Reject model-created entities, contact changes, and unsupported metrics."""
    tailored.personal = source.personal.model_copy(deep=True)

    if not source.summary:
        tailored.summary = ""
    elif not _number_claims(tailored.summary).issubset(_number_claims(source.summary)):
        tailored.summary = source.summary

    skill_evidence = {
        value.strip().casefold(): value.strip()
        for value in (
            [skill for group in source.skills for skill in group.skills]
            + [tech for entry in source.experience for tech in entry.technologies]
            + [tech for project in source.projects for tech in project.technologies]
        )
        if value and value.strip()
    }
    if not skill_evidence:
        tailored.skills = []
    else:
        filtered_groups = []
        for group in tailored.skills:
            allowed = list(dict.fromkeys(
                skill_evidence[skill.strip().casefold()]
                for skill in group.skills
                if skill and skill.strip().casefold() in skill_evidence
            ))
            if allowed:
                filtered_groups.append(SkillGroup(category=group.category, skills=allowed))
        if not filtered_groups and source.skills:
            filtered_groups = [group.model_copy(deep=True) for group in source.skills]
        elif not filtered_groups and skill_evidence:
            filtered_groups = [SkillGroup(category="Technical Skills", skills=list(skill_evidence.values()))]
        tailored.skills = filtered_groups

    if not source.experience or len(tailored.experience) != len(source.experience):
        tailored.experience = [entry.model_copy(deep=True) for entry in source.experience]
    else:
        for original, updated in zip(source.experience, tailored.experience):
            for field in ("id", "company", "role", "location", "start_date", "end_date", "is_current"):
                setattr(updated, field, getattr(original, field))
            updated.technologies = list(original.technologies)
            source_numbers = _number_claims(" ".join(original.bullets))
            added_numbers = _number_claims(" ".join(updated.bullets)) - source_numbers
            len_ok = (
                (1 <= len(updated.bullets) <= len(original.bullets))
                if allow_bullet_reduction
                else (len(updated.bullets) == len(original.bullets))
            )
            if not original.bullets or not len_ok or added_numbers:
                updated.bullets = list(original.bullets)

    if not source.projects or len(tailored.projects) != len(source.projects):
        tailored.projects = [project.model_copy(deep=True) for project in source.projects]
    else:
        for original, updated in zip(source.projects, tailored.projects):
            for field in ("id", "name", "url", "github_url", "link", "start_date", "end_date"):
                setattr(updated, field, getattr(original, field))
            updated.technologies = list(original.technologies)
            if not original.description or _number_claims(updated.description) - _number_claims(original.description):
                updated.description = original.description
            source_numbers = _number_claims(" ".join(original.bullets))
            added_numbers = _number_claims(" ".join(updated.bullets)) - source_numbers
            len_ok = (
                (len(updated.bullets) <= len(original.bullets))
                if allow_bullet_reduction
                else (len(updated.bullets) == len(original.bullets))
            )
            if not original.bullets or not len_ok or added_numbers:
                updated.bullets = list(original.bullets)

    # These sections are not requested for rewriting and must remain grounded.
    tailored.education = [entry.model_copy(deep=True) for entry in source.education]
    tailored.certifications = [entry.model_copy(deep=True) for entry in source.certifications]
    tailored.achievements = [entry.model_copy(deep=True) for entry in source.achievements]
    tailored.languages = [entry.model_copy(deep=True) for entry in source.languages]

    tailored.headline = source.headline or jd.role or tailored.headline
    return tailored


def _dedupe_skills_and_bullets(resume: ResumeData) -> Tuple[ResumeData, int]:
    """Remove duplicate skills across groups and duplicate bullets within entries."""
    removed = 0
    seen_skills: set[str] = set()
    new_groups: List[SkillGroup] = []
    for sg in resume.skills:
        kept = []
        for s in sg.skills:
            clean = (s or "").strip()
            key = clean.casefold()
            if not clean:
                continue
            if key in seen_skills:
                removed += 1
                continue
            seen_skills.add(key)
            kept.append(clean)
        if kept:
            new_groups.append(SkillGroup(category=sg.category, skills=kept))
    resume.skills = new_groups

    for exp in resume.experience:
        seen_b: set[str] = set()
        kept_b = []
        for b in exp.bullets:
            clean_b = re.sub(r"\s+", " ", (b or "").strip().lstrip("•-–—·* ").strip())
            key = clean_b.casefold()
            if not clean_b:
                continue
            if key in seen_b:
                removed += 1
                continue
            seen_b.add(key)
            kept_b.append(clean_b)
        exp.bullets = kept_b

    for proj in resume.projects:
        seen_b = set()
        kept_b = []
        for b in proj.bullets:
            clean_b = re.sub(r"\s+", " ", (b or "").strip().lstrip("•-–—·* ").strip())
            key = clean_b.casefold()
            if not clean_b:
                continue
            if key in seen_b:
                removed += 1
                continue
            seen_b.add(key)
            kept_b.append(clean_b)
        proj.bullets = kept_b

    return resume, removed


def _add_evidenced_jd_skills(resume: ResumeData, jd: Optional[JDAnalysis]) -> List[str]:
    if not jd:
        return []
    existing = {s.strip().casefold() for sg in resume.skills for s in sg.skills if s.strip()}
    source_evidence = " ".join(
        [resume.summary]
        + [bullet for entry in resume.experience for bullet in entry.bullets]
        + [tech for entry in resume.experience for tech in entry.technologies]
        + [project.description for project in resume.projects]
        + [bullet for project in resume.projects for bullet in project.bullets]
        + [tech for project in resume.projects for tech in project.technologies]
    ).lower()

    candidates = jd.required_skills + jd.technologies
    missing: List[str] = []
    seen_new: set[str] = set()
    for skill in candidates:
        clean = (skill or "").strip()
        key = clean.casefold()
        if not clean or key in existing or key in seen_new:
            continue
        if _term_in_text(clean, source_evidence):
            seen_new.add(key)
            missing.append(clean)

    if missing:
        to_add = missing[:5]
        if resume.skills:
            resume.skills[0].skills.extend(to_add)
        else:
            resume.skills = [SkillGroup(category="Technical Skills", skills=to_add)]
        return to_add
    return []


def _rule_based_suggestion_fallback(
    resume: ResumeData,
    suggestion_type: str,
    jd: Optional[JDAnalysis],
) -> Tuple[ResumeData, str]:
    """Deterministic fallback suggestion application when LLM API providers are unavailable."""
    updated = resume.model_copy(deep=True)

    if suggestion_type == "add_missing_skills":
        added = _add_evidenced_jd_skills(updated, jd)
        if added:
            return updated, f"Added evidenced JD skills via deterministic matcher: {', '.join(added)}"
        return updated, "No additional JD skills were explicitly evidenced in your resume (LLM unavailable for deeper rewrite)."

    if suggestion_type == "improve_action_verbs":
        replacements = 0
        for exp in updated.experience:
            new_bullets = []
            for b_idx, bullet in enumerate(exp.bullets):
                clean = (bullet or "").strip()
                first_word = clean.lstrip("•-–—·* ").split()[0].lower().rstrip(".,;:") if clean.lstrip("•-–—·* ").split() else ""
                if not clean or first_word in _STRONG_ACTION_VERBS:
                    new_bullets.append(clean)
                    continue
                replaced = False
                for pattern, verbs in _WEAK_VERB_PREFIXES:
                    m = pattern.match(clean)
                    if m:
                        rest = clean[m.end():].strip()
                        if rest:
                            verb = verbs[(b_idx + replacements) % len(verbs)]
                            new_bullets.append(f"{verb} {rest}")
                            replacements += 1
                            replaced = True
                            break
                if not replaced:
                    new_bullets.append(clean)
            exp.bullets = new_bullets
        if replacements:
            return updated, f"Replaced {replacements} weak action-verb phrase(s) with strong verbs."
        return updated, "Bullets already use strong verbs or require an LLM key for full rewriting."

    if suggestion_type == "remove_repetition":
        updated, removed = _dedupe_skills_and_bullets(updated)
        if removed:
            return updated, f"Removed {removed} duplicate skill/bullet entr{'y' if removed == 1 else 'ies'}."
        return updated, "No exact duplicate skills or bullets found (connect an LLM key to rephrase similar wording)."

    if suggestion_type == "improve_ats":
        updated, removed = _dedupe_skills_and_bullets(updated)
        added = _add_evidenced_jd_skills(updated, jd)
        notes = []
        if removed:
            notes.append(f"removed {removed} duplicate(s)")
        if added:
            notes.append(f"added evidenced skills: {', '.join(added)}")
        if jd:
            relevant = {v.casefold() for v in (jd.required_skills + jd.technologies + jd.keywords)}
            for group in updated.skills:
                reordered = sorted(
                    dict.fromkeys(group.skills),
                    key=lambda v: (v.casefold() not in relevant, v.casefold()),
                )
                if reordered != group.skills:
                    group.skills = reordered
                    if "prioritized JD-relevant skills" not in notes:
                        notes.append("prioritized JD-relevant skills")
            if not updated.headline and jd.role:
                updated.headline = jd.role
                notes.append("aligned headline to target role")
        if notes:
            return updated, f"ATS cleanup complete: {', '.join(notes)}."
        return updated, "Resume formatting is already clean (connect an LLM key for deeper ATS phrasing optimization)."

    label = suggestion_type.replace("_", " ").title()
    return updated, f"{label} requires an active LLM provider key; resume kept unchanged to preserve factual accuracy."


def _unwrap_resume_json(data: dict) -> dict:
    """Unwrap top-level wrapper keys commonly produced by LLMs like {'resume': {...}}."""
    if not isinstance(data, dict):
        return {}
    for wrapper in ("resume", "tailored_resume", "tailored", "data", "output", "improved_resume"):
        if wrapper in data and isinstance(data[wrapper], dict):
            inner = data[wrapper]
            if any(k in inner for k in ("personal", "headline", "summary", "skills", "experience", "projects", "education")):
                return inner
    return data


class ResumeService:

    @staticmethod
    async def tailor_resume(
        req: TailorResumeRequest,
        api_keys: Optional[Dict[str, str]] = None,
    ) -> TailorResumeResponse:
        """
        Tailor a resume based on JDAnalysis and target section/style.
        Only modifies content text; never raw formatting or layout.
        """
        section = req.section
        style = req.style
        jd = req.jd_analysis
        resume = req.resume

        changes_summary = []
        from app.core.config import settings
        model_used = req.model or settings.GEMINI_MODEL

        role = jd.role or "Target Role"
        company = jd.company or "Target Company"
        required_skills = jd.required_skills or []
        keywords = jd.keywords or []
        technologies = jd.technologies or []
        experience_level = jd.experience_level or "Unspecified"

        llm_kwargs = {"api_key": req.api_key, "model": req.model}
        if api_keys:
            llm_kwargs["api_keys"] = api_keys

        last_model_used.set("")
        try:
            if section == "all":
                prompt = TAILOR_ALL_USER.format(
                    style=style,
                    role=role,
                    company=company,
                    required_skills=", ".join(required_skills),
                    keywords=", ".join(keywords[:15]),
                    experience_level=experience_level,
                    resume_json=resume.model_dump_json(indent=2),
                )
                result = await call_llm_json(
                    system=TAILOR_SYSTEM,
                    user=prompt,
                    **llm_kwargs,
                )
                unwrapped = _strip_none_recursive(_unwrap_resume_json(result))
                tailored = ResumeData(**unwrapped)
                changes_summary.append(f"Tailored entire resume with style: {style}")

            elif section == "summary":
                prompt = TAILOR_SUMMARY_USER.format(
                    style=style,
                    role=role,
                    company=company,
                    required_skills=", ".join(required_skills),
                    keywords=", ".join(keywords[:15]),
                    summary=resume.summary,
                )
                result = await call_llm_json(
                    system=TAILOR_SYSTEM,
                    user=prompt,
                    **llm_kwargs,
                )
                tailored = resume.model_copy(deep=True)
                unwrapped = _unwrap_resume_json(result)
                raw_sum = unwrapped.get("summary") if "summary" in unwrapped else result.get("summary")
                if isinstance(raw_sum, str):
                    tailored.summary = raw_sum
                changes_summary.append("Tailored professional summary")

            elif section == "skills":
                prompt = TAILOR_SKILLS_USER.format(
                    style=style,
                    technologies=", ".join(technologies),
                    keywords=", ".join(keywords[:15]),
                    skills_json=json.dumps([s.model_dump() for s in resume.skills]),
                )
                result = await call_llm_json(
                    system=TAILOR_SYSTEM,
                    user=prompt,
                    **llm_kwargs,
                )
                tailored = resume.model_copy(deep=True)
                unwrapped = _unwrap_resume_json(result)
                skills_raw = unwrapped.get("skills") or result.get("skills")
                if skills_raw and isinstance(skills_raw, list):
                    tailored.skills = [
                        SkillGroup(**_strip_none_recursive(sg))
                        for sg in skills_raw
                        if isinstance(sg, dict)
                    ]
                changes_summary.append("Optimized skills section for JD keywords")

            elif section == "experience":
                prompt = TAILOR_EXPERIENCE_USER.format(
                    style=style,
                    role=role,
                    required_skills=", ".join(required_skills),
                    keywords=", ".join(keywords[:15]),
                    experience_json=json.dumps([e.model_dump() for e in resume.experience]),
                )
                result = await call_llm_json(
                    system=TAILOR_SYSTEM,
                    user=prompt,
                    **llm_kwargs,
                )
                tailored = resume.model_copy(deep=True)
                unwrapped = _unwrap_resume_json(result)
                exp_raw = unwrapped.get("experience") or result.get("experience")
                if exp_raw and isinstance(exp_raw, list):
                    tailored.experience = [
                        ExperienceEntry(**_strip_none_recursive(exp))
                        for exp in exp_raw
                        if isinstance(exp, dict)
                    ]
                changes_summary.append(f"Enhanced experience bullet points ({style})")

            elif section == "projects":
                prompt = TAILOR_PROJECTS_USER.format(
                    style=style,
                    role=role,
                    technologies=", ".join(technologies),
                    projects_json=json.dumps([p.model_dump() for p in resume.projects]),
                )
                result = await call_llm_json(
                    system=TAILOR_SYSTEM,
                    user=prompt,
                    **llm_kwargs,
                )
                tailored = resume.model_copy(deep=True)
                unwrapped = _unwrap_resume_json(result)
                proj_raw = unwrapped.get("projects") or result.get("projects")
                if proj_raw and isinstance(proj_raw, list):
                    tailored.projects = [
                        ProjectEntry(**_strip_none_recursive(proj))
                        for proj in proj_raw
                        if isinstance(proj, dict)
                    ]
                changes_summary.append("Refined project descriptions and tech stacks")
            else:
                tailored = resume

            served_model = last_model_used.get()
            if served_model:
                model_used = served_model
        except Exception as exc:
            logger.warning(f"[ResumeService] LLM tailoring unavailable ({exc}). Using deterministic fallback.")
            tailored = _rule_based_tailor_fallback(resume, jd, section, style)
            changes_summary.append(f"Tailored section '{section}' using deterministic keyword alignment fallback")
            model_used = "rule-based-fallback"

        tailored = _preserve_source_facts(resume, tailored, jd)

        return TailorResumeResponse(
            tailored_resume=tailored,
            changes_summary=changes_summary,
            model_used=model_used,
        )

    @staticmethod
    async def apply_suggestion(
        resume: ResumeData,
        suggestion_type: str,
        jd: Optional[JDAnalysis] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        api_keys: Optional[Dict[str, str]] = None,
    ) -> SuggestionResult:
        """Apply a one-click AI suggestion to the resume."""
        template_str = SUGGESTION_PROMPTS.get(suggestion_type)
        if not template_str:
            raise ValueError(f"Unknown suggestion type: {suggestion_type}")

        llm_kwargs = {"api_key": api_key, "model": model}
        if api_keys:
            llm_kwargs["api_keys"] = api_keys

        try:
            prompt = template_str.format(
                resume_json=resume.model_dump_json(indent=2),
                jd_keywords=", ".join(jd.keywords) if jd else "",
                missing_keywords=", ".join(jd.required_skills) if jd else "",
            )

            result = await call_llm_json(
                system=TAILOR_SYSTEM,
                user=prompt,
                **llm_kwargs,
            )

            unwrapped = _strip_none_recursive(_unwrap_resume_json(result))
            updated_resume = ResumeData(**unwrapped)
            updated_resume = _preserve_source_facts(
                resume,
                updated_resume,
                jd or JDAnalysis(),
                allow_bullet_reduction=(suggestion_type == "reduce_to_one_page"),
            )
            changes = [f"Applied AI suggestion: {suggestion_type.replace('_', ' ').title()}"]
        except Exception as exc:
            logger.warning(f"[ResumeService] LLM suggestion unavailable ({exc}). Using deterministic fallback.")
            updated_resume, note = _rule_based_suggestion_fallback(resume, suggestion_type, jd)
            changes = [note]

        return SuggestionResult(
            updated_resume=updated_resume,
            suggestion_applied=suggestion_type,
            changes=changes,
        )
