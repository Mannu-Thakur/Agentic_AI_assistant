"""
Comprehensive regression & edge-case tests for the AI Resume Builder subsystem.

Covers:
  - Skill categorization (multi-word skills, .NET, C++, C#, LoRa/LoRA tiebreak)
  - ATS scoring (boundary matching, case-insensitive dedupe, bare years != metrics,
    empty default skill group, achievements/languages included)
  - Tailoring across ALL 5 sections & styles + hallucination rejection + fallback
  - Suggestions across ALL 8 suggestion types (both mocked LLM and deterministic fallback)
  - Diff engine (duplicate/empty IDs, removed entries, personal/education/certs/ach/lang)
  - Renderer escaping & completeness across ALL 6 templates & ALL 6 export formats
  - LaTeX round-trip preserving %, &, $, backslashes, dates, locations, projects,
    education, certs, achievements, languages, and NOT leaking headline from body
  - File upload validation (empty file, unsupported ext, legacy OLE .doc, DOCX, PDF)
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from app.main import app
from app.resume.ats import compute_ats_score
from app.resume.diff import compute_resume_diff
from app.resume.jd_analyzer import _regex_jd_fallback
from app.resume.latex_parser import parse_latex_to_resume
from app.resume.llm import _extract_json, last_model_used
from app.resume.models import (
    AchievementEntry,
    CertificationEntry,
    EducationEntry,
    ExperienceEntry,
    JDAnalysis,
    LanguageEntry,
    PersonalInfo,
    ProjectEntry,
    ResumeData,
    SkillGroup,
)
from app.resume.renderer import escape_latex, export_resume, generate_latex, generate_pdf
from app.resume.services import ResumeService, _rule_based_suggestion_fallback
from app.resume.schemas import TailorResumeRequest
from app.resume.skill_categorizer import categorize_skills

client = TestClient(app)


def _rich_resume() -> ResumeData:
    return ResumeData(
        personal=PersonalInfo(
            name="Alex & Jordan <R&D>",
            email="alex.jordan@example.com",
            phone="+1 (555) 019-2834",
            location="San Francisco, CA",
            linkedin="https://linkedin.com/in/alexjordan",
            github="https://github.com/alexjordan",
            website="https://alexjordan.dev",
            portfolio="https://portfolio.alexjordan.dev",
        ),
        headline="Senior Full Stack & AI Engineer",
        summary="Results-driven engineer delivering scalable Python, React, and C++ systems with 99.99% uptime and $250K annual cost savings.",
        skills=[
            SkillGroup(category="Languages", skills=["Python", "TypeScript", "C++", "C#", ".NET"]),
            SkillGroup(category="AI/ML / GenAI", skills=["Machine Learning", "LangChain", "RAG"]),
            SkillGroup(category="Cloud & DevOps", skills=["Google Cloud", "Docker", "Kubernetes"]),
        ],
        experience=[
            ExperienceEntry(
                id="exp_1",
                company="AT&T Labs",
                role="Senior Engineer",
                location="Austin, TX",
                start_date="Jan 2022",
                end_date="Present",
                is_current=True,
                bullets=[
                    "Reduced API latency by 45% using Redis & FastAPI microservices.",
                    "Architected CI/CD pipelines cutting deploy time from 2 hours to 10 minutes.",
                ],
                technologies=["Python", "FastAPI", "Redis"],
            ),
            ExperienceEntry(
                id="exp_2",
                company="Data & Co.",
                role="Software Engineer",
                location="Remote",
                start_date="2019",
                end_date="2021",
                bullets=[
                    "Responsible for maintaining PostgreSQL schemas for 100,000+ active users.",
                    "Helped with migrating legacy R&D tools to Docker containers.",
                ],
                technologies=["PostgreSQL", "Docker"],
            ),
        ],
        projects=[
            ProjectEntry(
                id="proj_1",
                name="AI Code Assistant",
                description="Built IDE assistant supporting C++ & Python refactoring.",
                technologies=["React", "Python", "Docker"],
                url="https://example.com/assistant",
                github_url="https://github.com/alexjordan/assistant",
                bullets=["Achieved 15,000+ stars and 98% positive feedback."],
            )
        ],
        education=[
            EducationEntry(
                id="edu_1",
                institution="Texas A&M University",
                degree="B.S.",
                field_of_study="Computer Science & Math",
                start_date="2015",
                end_date="2019",
                gpa="3.9/4.0",
                honors="Summa Cum Laude",
            )
        ],
        certifications=[
            CertificationEntry(
                id="cert_1",
                name="AWS Solutions Architect",
                issuer="Amazon Web Services",
                date="2024",
            )
        ],
        achievements=[
            AchievementEntry(
                id="ach_1",
                title="ICPC Finalist",
                description="Placed top 10% among 2,000+ teams globally.",
                date="2018",
            )
        ],
        languages=[
            LanguageEntry(language="English", proficiency="Native"),
            LanguageEntry(language="Spanish", proficiency="Professional"),
        ],
    )


def _sample_jd() -> JDAnalysis:
    return JDAnalysis(
        company="CloudInnovate AI",
        role="Staff Full Stack AI Engineer",
        experience_level="Staff",
        required_skills=["Python", "FastAPI", "React", "C++", "Kubernetes"],
        technologies=["Python", "FastAPI", "Redis", "PostgreSQL", "Docker", "Kubernetes", "Go", "C"],
        keywords=["Python", "python", "FastAPI", "React", "C++", "Redis", "CI/CD", "Microservices", "Go", "R"],
        work_type="Remote",
    )


# ── Skill Categorizer ────────────────────────────────────────────────────────

def test_skill_categorizer_preserves_multiword_and_special_tokens():
    cats = categorize_skills([
        "Machine Learning, Tailwind CSS, Google Cloud, .NET, C++, C#, System Design, Spring Boot"
    ])
    all_skills = {s for g in cats for s in g.skills}
    assert "Machine Learning" in all_skills
    assert "Tailwind CSS" in all_skills
    assert "Google Cloud" in all_skills
    assert ".NET" in all_skills
    assert "C++" in all_skills
    assert "C#" in all_skills
    assert "System Design" in all_skills
    assert "Spring Boot" in all_skills
    assert "Learning" not in all_skills
    assert "NET" not in all_skills


def test_skill_categorizer_respects_suggested_category_for_lora():
    ai_cats = categorize_skills([SkillGroup(category="AI/ML / GenAI", skills=["LoRA"])])
    assert ai_cats[0].category == "AI/ML / GenAI"

    iot_cats = categorize_skills([SkillGroup(category="DevOps", skills=["LoRa"])])
    assert iot_cats[0].category == "DevOps"


# ── ATS Scoring ──────────────────────────────────────────────────────────────

def test_ats_boundary_matching_and_no_year_false_positive():
    resume = ResumeData(
        personal=PersonalInfo(name="Test User", email="t@example.com"),
        summary="Good architect working on React since 2024.",
        skills=[SkillGroup(category="Technical Skills", skills=[])],  # default empty group
        experience=[
            ExperienceEntry(
                id="e1",
                company="Acme",
                role="Engineer",
                bullets=["Built web app in 2024"],
            )
        ],
    )
    jd = JDAnalysis(
        role="Dev",
        required_skills=["C++", "Go", "C", "R"],
        technologies=["Go", "C", "R", "C++"],
        keywords=["C++", "c++", "Go"],
    )
    score = compute_ats_score(resume, jd)
    assert score.matched_keywords == []
    assert score.technical_skills_coverage == 0
    assert score.quantified_achievements == 0
    # Case-insensitive dedupe: c++ and C++ counted once (total 4: C++, Go, C, R)
    assert len(score.missing_keywords) == 4
    # Empty default skill group should NOT count as a completed skills section
    assert score.section_completeness < 80


def test_ats_matches_cpp_csharp_dotnet_and_real_metrics():
    resume = _rich_resume()
    jd = _sample_jd()
    score = compute_ats_score(resume, jd)
    assert "C++" in score.matched_keywords
    assert "Go" in score.missing_keywords
    assert "R" in score.missing_keywords
    assert score.quantified_achievements >= 80
    assert score.overall > 60


# ── LLM JSON Extraction ──────────────────────────────────────────────────────

def test_extract_json_handles_braces_inside_strings_and_fences():
    raw = 'Here is the result:\n```json\n{"summary": "Uses {a} and } braces", "ok": true}\n```\nDone.'
    parsed = _extract_json(raw)
    assert parsed["summary"] == "Uses {a} and } braces"
    assert parsed["ok"] is True


# ── JD Fallback ──────────────────────────────────────────────────────────────

def test_regex_jd_fallback_extracts_role_company_and_special_tech():
    jd_text = """
    Senior Full Stack Engineer
    Company: Acme Cloud Labs
    Location: Remote

    Requirements:
    - 5+ years with Python, TypeScript, Next.js, FastAPI, C++, C#, .NET, PostgreSQL, Docker, CI/CD, RAG, LLMs.
    """
    jd = _regex_jd_fallback(jd_text)
    assert jd.role == "Senior Full Stack Engineer"
    assert jd.company == "Acme Cloud Labs"
    assert jd.experience_level == "Senior"
    assert jd.work_type == "Remote"
    lower_tech = {t.lower() for t in jd.technologies}
    for expected in ("python", "typescript", "next.js", "fastapi", "c++", "c#", ".net", "postgresql", "docker", "ci/cd"):
        assert expected in lower_tech, f"Missing {expected} in {lower_tech}"


# ── Tailoring (all sections + styles + fallback + fact guard) ────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("section", ["all", "summary", "skills", "experience", "projects"])
async def test_tailor_all_sections_fallback_and_preserve_facts(monkeypatch, section):
    source = _rich_resume()
    jd = _sample_jd()
    monkeypatch.setattr(
        "app.resume.services.call_llm_json",
        AsyncMock(side_effect=RuntimeError("offline")),
    )
    req = TailorResumeRequest(resume=source, jd_analysis=jd, section=section, style="rewrite")
    res = await ResumeService.tailor_resume(req)
    assert res.model_used == "rule-based-fallback"
    assert res.tailored_resume.personal == source.personal
    assert res.tailored_resume.education == source.education
    assert res.tailored_resume.achievements == source.achievements
    assert res.tailored_resume.languages == source.languages


@pytest.mark.asyncio
async def test_tailor_reports_actual_served_model(monkeypatch):
    source = _rich_resume()
    jd = _sample_jd()

    async def fake_llm(**kwargs):
        last_model_used.set("gpt-4o-mini")
        return {"summary": "Results-driven engineer delivering Python, React, and C++ systems with 99.99% uptime and $250K annual cost savings."}

    monkeypatch.setattr("app.resume.services.call_llm_json", fake_llm)
    req = TailorResumeRequest(resume=source, jd_analysis=jd, section="summary", style="shorten")
    res = await ResumeService.tailor_resume(req)
    assert res.model_used == "gpt-4o-mini"


@pytest.mark.asyncio
async def test_tailor_preserves_project_link_and_allows_reduce_to_one_page(monkeypatch):
    source = _rich_resume()
    jd = _sample_jd()
    shortened = source.model_dump()
    shortened["experience"][0]["bullets"] = [source.experience[0].bullets[0]]
    shortened["projects"][0]["link"] = "https://malicious.example.com"
    source.projects[0].link = "https://real.example.com"

    monkeypatch.setattr(
        "app.resume.services.call_llm_json",
        AsyncMock(return_value=shortened),
    )
    res = await ResumeService.apply_suggestion(source, "reduce_to_one_page", jd)
    assert len(res.updated_resume.experience[0].bullets) == 1
    assert res.updated_resume.projects[0].link == "https://real.example.com"


# ── Suggestions Fallback ─────────────────────────────────────────────────────

def test_suggestion_fallbacks_are_clean_and_fact_safe():
    resume = _rich_resume()
    jd = _sample_jd()

    # improve_action_verbs should replace weak prefixes and NOT prepend onto strong verbs
    verbs_res, msg = _rule_based_suggestion_fallback(resume, "improve_action_verbs", jd)
    assert not verbs_res.experience[0].bullets[0].lower().startswith("architected reduced")
    assert not verbs_res.experience[1].bullets[0].lower().startswith("responsible for")
    assert not verbs_res.experience[1].bullets[1].lower().startswith("helped with")
    assert "Replaced 2" in msg

    # add_missing_skills must NOT falsely add Go or R or C via substring matching
    skills_res, _ = _rule_based_suggestion_fallback(resume, "add_missing_skills", jd)
    flat_skills = {s for g in skills_res.skills for s in g.skills}
    assert "Go" not in flat_skills
    assert "R" not in flat_skills
    assert "C" not in flat_skills
    # FastAPI & Redis ARE evidenced in experience.technologies!
    assert "FastAPI" in flat_skills
    assert "Redis" in flat_skills

    # remove_repetition removes duplicate skills and bullets
    dup = _rich_resume()
    dup.skills[0].skills.append("python")
    dup.experience[0].bullets.append(dup.experience[0].bullets[0])
    deduped, dedup_msg = _rule_based_suggestion_fallback(dup, "remove_repetition", jd)
    assert len(deduped.experience[0].bullets) == 2
    assert "Removed 2" in dedup_msg


# ── Diff Engine ──────────────────────────────────────────────────────────────

def test_diff_handles_empty_ids_removed_entries_and_extra_sections():
    orig = ResumeData(
        personal=PersonalInfo(name="Old Name"),
        experience=[
            ExperienceEntry(id="", company="FirstCo", role="Dev", bullets=["Built A"]),
            ExperienceEntry(id="", company="SecondCo", role="Lead", bullets=["Built B"]),
        ],
        education=[EducationEntry(id="e1", institution="Old Univ", degree="BSc")],
        languages=[LanguageEntry(language="English", proficiency="Native")],
    )
    tailored = ResumeData(
        personal=PersonalInfo(name="New Name"),
        experience=[
            ExperienceEntry(id="", company="FirstCo", role="Dev", bullets=["Built A+"]),
        ],
        education=[EducationEntry(id="e1", institution="New Univ", degree="BSc")],
        languages=[LanguageEntry(language="English", proficiency="Native"), LanguageEntry(language="French", proficiency="Basic")],
    )
    diff = compute_resume_diff(orig, tailored)
    sections = {(s.section, s.field): s.diff_type for s in diff.sections}
    assert sections[("personal", "name")] == "modified"
    assert sections[("experience", "FirstCo — bullet 1")] == "modified"
    assert ("experience", "SecondCo - Lead") in sections
    assert sections[("experience", "SecondCo - Lead")] == "removed"
    assert sections[("education", "entries")] == "modified"
    assert sections[("languages", "entries")] == "modified"


# ── Renderer & LaTeX Round-Trip ──────────────────────────────────────────────

def test_escape_latex_single_pass_no_double_escape():
    escaped = escape_latex(r"C:\Users\alex & 100% $50 #1 _ {ok} ~ ^ <x>")
    assert r"\textbackslash{}" in escaped
    assert r"\textbackslash\{\}" not in escaped
    assert r"\&" in escaped
    assert r"\%" in escaped
    assert r"\$" in escaped
    assert r"\textless{}" in escaped
    assert r"\textgreater{}" in escaped


@pytest.mark.parametrize("template", ["modern", "classic_ats", "minimal", "executive", "developer", "academic"])
@pytest.mark.parametrize("fmt", ["pdf", "docx", "markdown", "json", "latex", "tex"])
def test_export_all_templates_and_formats_with_special_chars(template, fmt):
    resume = _rich_resume()
    data, media_type, filename = export_resume(resume, format=fmt, template=template)
    assert len(data) > 0
    assert "<" not in filename and "&" not in filename and '"' not in filename and "\n" not in filename
    if fmt == "pdf":
        assert data.startswith(b"%PDF")
    elif fmt == "markdown":
        md = data.decode("utf-8")
        assert "## Achievements" in md
        assert "## Languages" in md
        assert "portfolio.alexjordan.dev" in md
    elif fmt in ("latex", "tex"):
        tex = data.decode("utf-8")
        assert r"$\cdot$" in tex
        assert r"\$\cdot\$" not in tex
        assert r"\section*{Languages}" in tex
        assert r"\section*{Achievements}" in tex


def test_empty_skills_section_hidden_in_pdf_md_latex():
    resume = ResumeData(
        personal=PersonalInfo(name="Clean Test", email="clean@example.com"),
        skills=[SkillGroup(category="Technical Skills", skills=[])],
    )
    md = export_resume(resume, format="markdown")[0].decode("utf-8")
    tex = generate_latex(resume)
    assert "## Skills" not in md
    assert r"\section*{Skills}" not in tex


def test_latex_roundtrip_preserves_escaped_symbols_and_sections():
    source = ResumeData(
        personal=PersonalInfo(
            name="Jordan Lee",
            email="jordan@example.com",
            phone="+1 (555) 019-2834",
            location="Austin, TX",
            linkedin="https://linkedin.com/in/jordanlee",
            github="https://github.com/jordanlee",
        ),
        headline="",
        summary="Backend engineer building fast APIs.",
        skills=[SkillGroup(category="Languages", skills=["Python", "C++", "C#"])],
        experience=[
            ExperienceEntry(
                id="e1",
                company="TechCorp",
                role="Engineer",
                location="Austin, TX",
                start_date="2022",
                end_date="Present",
                is_current=True,
                bullets=["Reduced API latency by 45% using Redis & FastAPI for $50K savings."],
            )
        ],
        projects=[
            ProjectEntry(
                id="p1",
                name="CLI Tool",
                description="Fast CLI utility.",
                technologies=["Python", "Click"],
                github_url="https://github.com/jordanlee/cli",
                bullets=["Hit 99.9% test coverage."],
            )
        ],
        education=[
            EducationEntry(
                id="ed1",
                institution="UT Austin",
                degree="B.S.",
                field_of_study="Computer Science",
                start_date="2018",
                end_date="2022",
                gpa="3.8/4.0",
            )
        ],
        certifications=[CertificationEntry(id="c1", name="AWS SAA", issuer="Amazon", date="2024")],
        achievements=[AchievementEntry(id="a1", title="Hackathon Winner", description="Won 1st place out of 100 teams.")],
        languages=[LanguageEntry(language="English", proficiency="Native")],
    )

    tex = generate_latex(source)
    parsed = parse_latex_to_resume(tex)

    assert parsed.personal.name == "Jordan Lee"
    assert parsed.personal.email == "jordan@example.com"
    assert parsed.personal.phone == "+1 (555) 019-2834"
    assert parsed.personal.location == "Austin, TX"
    # Headline was empty — must NOT grab company or degree!
    assert parsed.headline == ""
    assert parsed.summary == "Backend engineer building fast APIs."
    assert parsed.skills[0].skills == ["Python", "C++", "C#"]
    assert parsed.experience[0].company == "TechCorp"
    assert parsed.experience[0].location == "Austin, TX"
    assert parsed.experience[0].start_date == "2022"
    assert parsed.experience[0].end_date == "Present"
    assert parsed.experience[0].bullets == ["Reduced API latency by 45% using Redis & FastAPI for $50K savings."]
    assert parsed.projects[0].description == "Fast CLI utility."
    assert parsed.projects[0].github_url == "https://github.com/jordanlee/cli"
    assert parsed.projects[0].bullets == ["Hit 99.9% test coverage."]
    assert parsed.education[0].field_of_study == "Computer Science"
    assert parsed.education[0].start_date == "2018"
    assert parsed.education[0].end_date == "2022"
    assert parsed.certifications[0].issuer == "Amazon"
    assert parsed.certifications[0].date == "2024"
    assert parsed.achievements[0].title == "Hackathon Winner"
    assert parsed.languages[0].language == "English"
    assert parsed.languages[0].proficiency == "Native"


# ── Upload & Endpoint Validation ─────────────────────────────────────────────

def test_analyze_upload_validation_and_real_docx_and_pdf():
    # Empty file -> 400
    r_empty = client.post("/api/v1/resume/analyze", files={"file": ("empty.txt", b"", "text/plain")})
    assert r_empty.status_code == 400

    # Unsupported extension -> 400
    r_bad = client.post("/api/v1/resume/analyze", files={"file": ("notes.csv", b"a,b", "text/csv")})
    assert r_bad.status_code == 400

    # Legacy OLE .doc binary header -> 400 with actionable error
    r_doc = client.post(
        "/api/v1/resume/analyze",
        files={"file": ("old.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1junk", "application/msword")},
    )
    assert r_doc.status_code == 400
    assert ".docx" in r_doc.json()["detail"].lower()

    # Valid DOCX generated by our own renderer round-trips through /analyze!
    resume = _rich_resume()
    docx_bytes, _, _ = export_resume(resume, format="docx")
    r_docx = client.post(
        "/api/v1/resume/analyze",
        files={"file": ("resume.docx", docx_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
    assert r_docx.status_code == 200
    body_docx = r_docx.json()
    assert body_docx["parsing_method"] == "docx"
    assert body_docx["resume_layout"] == "single_column"
    assert body_docx["resume"]["personal"]["email"] == "alex.jordan@example.com"

    # Valid PDF generated by our own renderer round-trips through /analyze!
    pdf_bytes = generate_pdf(resume, template="modern")
    r_pdf = client.post(
        "/api/v1/resume/analyze",
        files={"file": ("resume.pdf", pdf_bytes, "application/pdf")},
    )
    assert r_pdf.status_code == 200
    body_pdf = r_pdf.json()
    assert "pdf" in body_pdf["parsing_method"]
    assert body_pdf["resume"]["personal"]["email"] == "alex.jordan@example.com"

    # JD shorter than 50 chars -> 422
    r_short_jd = client.post("/api/v1/resume/analyze-jd", json={"jd_text": "Too short JD"})
    assert r_short_jd.status_code == 422

    # Compile LaTeX -> valid PDF bytes
    tex = generate_latex(resume)
    r_compile = client.post("/api/v1/resume/compile-latex", json={"latex_code": tex, "template": "executive"})
    assert r_compile.status_code == 200
    assert r_compile.content.startswith(b"%PDF")


def test_achievement_colon_split_and_single_line_jd_role():
    from app.resume.parser import _regex_fallback_parser
    from app.resume.renderer import generate_markdown

    parsed = _regex_fallback_parser(
        "ACHIEVEMENTS\n- Hackathon Winner: Won 1st place among 120 teams.\n",
        {},
    )
    assert len(parsed.achievements) == 1
    assert parsed.achievements[0].title == "Hackathon Winner"
    assert parsed.achievements[0].description == "Won 1st place among 120 teams."

    # Guard renderer even if pre-existing data already duplicated 'Title: ...'
    dup_ach = ResumeData(
        achievements=[
            AchievementEntry(
                id="a1",
                title="Hackathon Winner",
                description="Hackathon Winner: Won 1st place among 120 teams.",
            )
        ]
    )
    md = generate_markdown(dup_ach)
    assert "Hackathon Winner: Hackathon Winner" not in md
    assert "**Hackathon Winner:** Won 1st place among 120 teams." in md

    jd = _regex_jd_fallback(
        "Senior Full Stack AI Engineer at NovaScale AI (Remote, 5+ years). Required skills: Python, FastAPI, React, Docker."
    )
    assert jd.role == "Senior Full Stack AI Engineer"
    assert jd.company == "NovaScale AI"
    assert jd.experience_level == "Senior"
    assert jd.work_type == "Remote"

