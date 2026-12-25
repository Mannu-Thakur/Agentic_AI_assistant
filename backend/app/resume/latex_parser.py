"""
app/resume/latex_parser.py — Parser for converting raw LaTeX resume code into canonical ResumeData.

Extracts structured personal info, summary, skills, experience, projects, education,
certifications, and achievements from standard & custom LaTeX resume files.
"""

import re
import uuid
from typing import Dict, List, Any
from app.resume.models import (
    ResumeData, PersonalInfo, SkillGroup, ExperienceEntry,
    ProjectEntry, EducationEntry, CertificationEntry, AchievementEntry, LanguageEntry
)

_LATEX_ESCAPED_TOKENS = {
    r'\textbackslash{}': '\\',
    r'\textasciitilde{}': '~',
    r'\textasciicircum{}': '^',
    r'\textless{}': '<',
    r'\textgreater{}': '>',
    r'\_': '_',
    r'\&': '&',
    r'\%': '%',
    r'\$': '$',
    r'\#': '#',
    r'\{': '{',
    r'\}': '}',
    r'\~': '~',
    r'\^': '^',
}

_LATEX_UNESCAPE_RE = re.compile(
    "|".join(re.escape(k) for k in sorted(_LATEX_ESCAPED_TOKENS, key=len, reverse=True))
)

# Matches everything after \item until the next line break (preserving escaped \% \& \$ etc.)
_ITEM_LINE_RE = re.compile(r'\\item\s+([^\n]+)')


def _split_date_range(date_str: str):
    """Split '2022 -- Present' or 'Jan 2020 - Dec 2022' into (start_date, end_date, is_current)."""
    raw = (date_str or "").strip()
    if not raw:
        return "", "", False
    parts = re.split(r'\s*(?:--|–|—|\s-\s|\bto\b)\s*', raw, maxsplit=1)
    start = parts[0].strip()
    end = parts[1].strip() if len(parts) > 1 else ""
    is_current = "present" in end.lower() or "current" in end.lower()
    if is_current:
        end = "Present"
    return start, end, is_current


def unescape_latex_text(text: str) -> str:
    """Remove LaTeX escape characters and formatting macros without truncating escaped symbols."""
    if not text:
        return ""

    s = text
    # Remove structural environments before parsing plain-text fallbacks. An
    # empty itemize block must not become a fake skill containing its commands.
    s = re.sub(r'\\(?:begin|end)\{[^}]+\}(?:\[[^\]]*\])?', '', s)

    # Remove hrefs but keep display text
    s = re.sub(r'\\href\{[^}]+\}\{((?:[^{}]|\{[^{}]*\})*)\}', r'\1', s)

    # Remove icons like \faEnvelope, \faPhone, \faGithub, etc.
    s = re.sub(r'\\fa[A-Za-z0-9]+\b\\?\s*', '', s)

    # Strip text styling macros (repeat to unwrap nested macros)
    for _ in range(3):
        prev = s
        s = re.sub(r'\\(?:textbf|textit|emph|underline|textrm|texttt|textsc)\{([^{}]*)\}', r'\1', s)
        s = re.sub(r'\\color\{[^}]+\}\{([^{}]*)\}', r'\1', s)
        if s == prev:
            break

    s = re.sub(r'\\color\{[^}]+\}', '', s)
    s = re.sub(r'\\(?:small|Large|Huge|large|normalsize|bfseries|itshape|scshape|noindent|titlerule|hfill)\b', '', s)
    s = re.sub(r'\\(?:vspace|hspace)\*?\{[^}]*\}', '', s)
    s = s.replace(r'\par', '\n')
    s = s.replace(r'\cdot', '•').replace(r'\bullet', '•')
    # Line breaks (\\ or \\[4pt]) — must NOT consume escaped chars like \% or \&
    s = re.sub(r'\\\\(?:\[[^\]]*\])?', ' ', s)
    # Remove math-mode delimiters surrounding dots/separators
    s = re.sub(r'(?<!\\)\$([^$]*)(?<!\\)\$', r'\1', s)

    # Single-pass unescape of LaTeX special tokens
    s = _LATEX_UNESCAPE_RE.sub(lambda m: _LATEX_ESCAPED_TOKENS[m.group(0)], s)

    # Clean up remaining braces that aren't literal content
    s = re.sub(r'[{}]', '', s)
    s = re.sub(r'\s+', ' ', s).strip()
    return s


def extract_urls_and_emails(text: str) -> Dict[str, str]:
    """Extract email, linkedin, github, website from LaTeX href or text."""
    res = {}

    # Search hrefs
    hrefs = re.findall(r'\\href\{([^}]+)\}\{([^}]+)\}', text)
    for target, label in hrefs:
        target_clean = target.replace(r'\%', '%').strip()
        target_lower = target_clean.lower()
        if "mailto:" in target_lower or ("@" in target_clean and "linkedin" not in target_lower and "github" not in target_lower):
            res['email'] = re.sub(r'^mailto:', '', target_clean, flags=re.I).strip()
        elif "linkedin.com" in target_lower:
            res['linkedin'] = target_clean
        elif "github.com" in target_lower:
            res['github'] = target_clean
        elif target_lower.startswith(("http://", "https://")) and 'website' not in res:
            res['website'] = target_clean

    # Search raw text for email if not found
    if 'email' not in res:
        email_match = re.search(r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}', text)
        if email_match:
            res['email'] = email_match.group(0)

    # Search phone numbers
    phone_match = re.search(r'(\+?\d{1,3}[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}', text)
    if phone_match:
        res['phone'] = phone_match.group(0).strip()

    return res


def parse_latex_to_resume(latex_code: str) -> ResumeData:
    """
    Parse a LaTeX code string into a ResumeData Pydantic model.
    """
    personal = PersonalInfo(
        name="", email="", phone="", location="",
        linkedin="", github="", website="", portfolio=""
    )

    headline = ""
    summary = ""
    skills: List[SkillGroup] = []
    experience: List[ExperienceEntry] = []
    projects: List[ProjectEntry] = []
    education: List[EducationEntry] = []
    certifications: List[CertificationEntry] = []
    achievements: List[AchievementEntry] = []
    languages: List[LanguageEntry] = []

    # 2. Split Document into Sections first so header parsing never leaks into body
    section_splits = re.split(r'\\section\*?\{([^}]+)\}', latex_code)
    header_chunk = section_splits[0] if section_splits else latex_code

    # 1. Extract Header & Personal Info ONLY from header chunk
    name_match = re.search(r'\\name\{([^}]+)\}', header_chunk)
    if not name_match:
        name_match = re.search(r'\\Huge\s+(?:\\bfseries\s+)?(?:\\color\{[^}]+\}\s+)?([^}\\\n]+)', header_chunk)
    if not name_match:
        name_match = re.search(r'\\begin\{center\}\s*\{?\\Huge\s+([^}\\\n]+)', header_chunk)

    if name_match:
        personal.name = unescape_latex_text(name_match.group(1))

    # Headline ONLY inside header chunk (never grab company/degree from body!)
    headline_match = re.search(r'\\textit\{((?:[^{}]|\{[^{}]*\})*)\}', header_chunk)
    if not headline_match:
        headline_match = re.search(r'\\headline\{([^}]+)\}', header_chunk)
    if headline_match:
        headline_cand = unescape_latex_text(headline_match.group(1))
        if len(headline_cand) < 100 and not any(k in headline_cand.lower() for k in ['http', 'email', '@', 'phone']):
            headline = headline_cand

    # Contact details extraction from header chunk first (avoid picking project URLs as website)
    contact_data = extract_urls_and_emails(header_chunk)
    if not contact_data.get('email'):
        full_contact = extract_urls_and_emails(latex_code)
        for k, v in full_contact.items():
            contact_data.setdefault(k, v)
    if 'email' in contact_data:
        personal.email = contact_data['email']
    if 'phone' in contact_data:
        personal.phone = contact_data['phone']
    if 'linkedin' in contact_data:
        personal.linkedin = contact_data['linkedin']
    if 'github' in contact_data:
        personal.github = contact_data['github']
    if 'website' in contact_data:
        personal.website = contact_data['website']

    # Location search in header chunk (stop at separator or newline, preserve \& etc.)
    loc_match = re.search(r'\\faMapMarker(?:Alt)?\\\s*((?:\\[^\s]|[^\\$\n])+)', header_chunk)
    if loc_match:
        personal.location = unescape_latex_text(loc_match.group(1))

    if len(section_splits) > 1:
        for i in range(1, len(section_splits), 2):
            sec_title = unescape_latex_text(section_splits[i]).strip().lower()
            sec_content = section_splits[i + 1] if i + 1 < len(section_splits) else ""
            # Trim trailing \end{document}
            sec_content = re.sub(r'\\end\{document\}[\s\S]*$', '', sec_content)

            # --- Professional Summary ---
            if any(k in sec_title for k in ['summary', 'profile', 'objective', 'about']):
                summary = unescape_latex_text(sec_content)

            # --- Skills ---
            elif any(k in sec_title for k in ['skills', 'technologies', 'competencies']):
                items = re.findall(r'\\item\s*(?:\\textbf\{((?:[^{}]|\{[^{}]*\})*)\}:?\s*)?([^\n]+)', sec_content)
                if items:
                    for item in items:
                        cat = unescape_latex_text(item[0]).rstrip(":").strip() if item[0] else "General"
                        sk_str = unescape_latex_text(item[1])
                        sk_list = [s.strip() for s in sk_str.split(',') if s.strip()]
                        if sk_list:
                            skills.append(SkillGroup(category=cat, skills=sk_list))
                else:
                    lines = [unescape_latex_text(l) for l in sec_content.split('\n') if unescape_latex_text(l)]
                    if lines:
                        skills.append(SkillGroup(category="Technical Skills", skills=lines))

            # --- Work Experience ---
            elif any(k in sec_title for k in ['experience', 'employment', 'work', 'history']):
                blocks = re.split(r'\\textbf\{((?:[^{}]|\{[^{}]*\})*)\}', sec_content)
                if len(blocks) > 1:
                    for b_idx in range(1, len(blocks), 2):
                        role_name = unescape_latex_text(blocks[b_idx])
                        block_body = blocks[b_idx + 1] if b_idx + 1 < len(blocks) else ""

                        date_match = re.search(r'\\hfill\s*\{\\small(?:\s*\\color\{[^}]+\})?\s*([^}]+)\}', block_body)
                        if not date_match:
                            date_match = re.search(r'\\hfill\s*\{?([^}\n]+)\}?', block_body)
                        date_str = unescape_latex_text(date_match.group(1)) if date_match else ""
                        start_d, end_d, is_cur = _split_date_range(date_str)

                        # Company and optional location: \textit{Company}, Location
                        comp_match = re.search(r'\\textit\{((?:[^{}]|\{[^{}]*\})*)\}(?:\s*,\s*([^\n\\]+))?', block_body)
                        comp_name = unescape_latex_text(comp_match.group(1)) if comp_match else ""
                        loc_name = unescape_latex_text(comp_match.group(2)) if comp_match and comp_match.group(2) else ""

                        bullets = [unescape_latex_text(b) for b in _ITEM_LINE_RE.findall(block_body)]
                        bullets = [b for b in bullets if b]

                        if role_name or comp_name:
                            experience.append(ExperienceEntry(
                                id=f"exp_{uuid.uuid4().hex[:6]}",
                                company=comp_name,
                                role=role_name,
                                location=loc_name,
                                start_date=start_d,
                                end_date=end_d,
                                is_current=is_cur,
                                bullets=bullets,
                                technologies=[],
                            ))

            # --- Projects ---
            elif any(k in sec_title for k in ['project', 'portfolio']):
                blocks = re.split(r'\\textbf\{((?:[^{}]|\{[^{}]*\})*)\}', sec_content)
                if len(blocks) > 1:
                    for b_idx in range(1, len(blocks), 2):
                        proj_title = unescape_latex_text(blocks[b_idx])
                        block_body = blocks[b_idx + 1] if b_idx + 1 < len(blocks) else ""

                        # Extract optional link from project header
                        proj_url = ""
                        gh_url = ""
                        href_m = re.search(r'\\href\{([^}]+)\}', block_body.split(r'\begin{itemize}')[0])
                        if href_m:
                            target = href_m.group(1).replace(r'\%', '%').strip()
                            if "github.com" in target.lower():
                                gh_url = target
                            else:
                                proj_url = target

                        # Extract technologies from \hfill {... (Tech1, Tech2)}
                        techs = []
                        tech_match = re.search(r'\\hfill\s*\{[^}]*\(([^)]+)\)\s*\}', block_body)
                        if not tech_match:
                            tech_match = re.search(r'\(([^)]+)\)', block_body.split(r'\begin{itemize}')[0])
                        if tech_match:
                            techs = [t.strip() for t in unescape_latex_text(tech_match.group(1)).split(',') if t.strip()]

                        # Extract description between header line break \\ and \begin{itemize}
                        desc = ""
                        pre_list = block_body.split(r'\begin{itemize}')[0]
                        desc_m = re.search(r'\\\\\s*([^\n]+)', pre_list)
                        if desc_m:
                            desc_cand = unescape_latex_text(desc_m.group(1))
                            if desc_cand and not desc_cand.startswith(r'\vspace'):
                                desc = desc_cand

                        bullets = [unescape_latex_text(b) for b in _ITEM_LINE_RE.findall(block_body)]
                        bullets = [b for b in bullets if b]

                        if proj_title:
                            projects.append(ProjectEntry(
                                id=f"proj_{uuid.uuid4().hex[:6]}",
                                name=proj_title,
                                description=desc,
                                technologies=techs,
                                url=proj_url,
                                github_url=gh_url,
                                bullets=bullets,
                                start_date="",
                                end_date="",
                            ))

            # --- Education ---
            elif any(k in sec_title for k in ['education', 'academic']):
                blocks = re.split(r'\\textbf\{((?:[^{}]|\{[^{}]*\})*)\}', sec_content)
                if len(blocks) > 1:
                    for b_idx in range(1, len(blocks), 2):
                        inst_name = unescape_latex_text(blocks[b_idx])
                        block_body = blocks[b_idx + 1] if b_idx + 1 < len(blocks) else ""

                        deg_match = re.search(r'\\textit\{((?:[^{}]|\{[^{}]*\})*)\}', block_body)
                        deg_name = unescape_latex_text(deg_match.group(1)) if deg_match else ""
                        field_name = ""
                        after_deg = block_body[deg_match.end():] if deg_match else block_body
                        in_match = re.match(r'\s*in\s+([^\(\n\\]+)', after_deg)
                        if in_match:
                            field_name = unescape_latex_text(in_match.group(1))

                        date_match = re.search(r'\\hfill\s*\{\\small(?:\s*\\color\{[^}]+\})?\s*([^}]+)\}', block_body)
                        if not date_match:
                            date_match = re.search(r'\\hfill\s*\{?([^}\n]+)\}?', block_body)
                        date_str = unescape_latex_text(date_match.group(1)) if date_match else ""
                        start_d, end_d, _ = _split_date_range(date_str)

                        gpa_match = re.search(r'(?:CGPA|GPA):\s*([0-9.]+(?:\s*/\s*[0-9.]+)?)', block_body, re.IGNORECASE)
                        gpa_val = gpa_match.group(1).strip() if gpa_match else ""

                        if inst_name:
                            education.append(EducationEntry(
                                id=f"edu_{uuid.uuid4().hex[:6]}",
                                institution=inst_name,
                                degree=deg_name,
                                field_of_study=field_name,
                                location="",
                                start_date=start_d,
                                end_date=end_d,
                                gpa=gpa_val,
                                honors="",
                                relevant_courses=[],
                            ))

            # --- Certifications ---
            elif any(k in sec_title for k in ['certif', 'credential', 'license']):
                for it in _ITEM_LINE_RE.findall(sec_content):
                    raw_cert = it.strip()
                    date_val = ""
                    date_m = re.search(r'\(([^)]+)\)\s*$', raw_cert)
                    if date_m:
                        date_val = unescape_latex_text(date_m.group(1))
                        raw_cert = raw_cert[:date_m.start()].strip()
                    parts = re.split(r'\s*(?:--|–|—)\s*', raw_cert, maxsplit=1)
                    c_name = unescape_latex_text(parts[0])
                    c_issuer = unescape_latex_text(parts[1]) if len(parts) > 1 else ""
                    if c_name:
                        certifications.append(CertificationEntry(
                            id=f"cert_{uuid.uuid4().hex[:6]}",
                            name=c_name,
                            issuer=c_issuer,
                            date=date_val,
                            url="",
                            expiry="",
                        ))

            # --- Achievements ---
            elif any(k in sec_title for k in ['achievement', 'award', 'honor']):
                for it in _ITEM_LINE_RE.findall(sec_content):
                    bold_m = re.match(r'\\textbf\{((?:[^{}]|\{[^{}]*\})*)\}(?::\s*(.*))?$', it.strip())
                    if bold_m:
                        title = unescape_latex_text(bold_m.group(1))
                        desc = unescape_latex_text(bold_m.group(2) or "")
                        if title or desc:
                            achievements.append(AchievementEntry(
                                id=f"ach_{uuid.uuid4().hex[:6]}",
                                title=title or desc[:50],
                                description=desc or title,
                                date="",
                            ))
                    else:
                        ach_txt = unescape_latex_text(it)
                        if ach_txt:
                            achievements.append(AchievementEntry(
                                id=f"ach_{uuid.uuid4().hex[:6]}",
                                title=ach_txt[:50],
                                description=ach_txt,
                                date="",
                            ))

            # --- Languages ---
            elif 'language' in sec_title:
                raw_langs = unescape_latex_text(sec_content)
                for token in re.split(r'[•,|;]+', raw_langs):
                    tok = token.strip()
                    if not tok:
                        continue
                    lm = re.match(r'^([^(]+?)(?:\s*\(([^)]+)\))?$', tok)
                    if lm:
                        l_name = lm.group(1).strip()
                        l_prof = (lm.group(2) or "").strip()
                        if l_name:
                            languages.append(LanguageEntry(language=l_name, proficiency=l_prof))

    # Return ResumeData built from parsed contents
    return ResumeData(
        personal=personal,
        headline=headline,
        summary=summary,
        skills=skills,
        experience=experience,
        projects=projects,
        education=education,
        certifications=certifications,
        achievements=achievements,
        languages=languages
    )
