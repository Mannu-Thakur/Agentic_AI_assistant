"""
app/resume/jd_analyzer.py — Job Description structured extraction.

The JD is never forwarded raw to the LLM for tailoring.
It is first converted to a structured JDAnalysis object.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Dict, Optional

from app.resume.models import JDAnalysis
from app.resume.prompts import ANALYZE_JD_SYSTEM, ANALYZE_JD_USER

logger = logging.getLogger("app.resume.jd_analyzer")


async def analyze_job_description(
    jd_text: str,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    api_keys: Optional[Dict[str, str]] = None,
) -> JDAnalysis:
    """
    Extract structured JDAnalysis from raw job description text.
    Returns a structured JDAnalysis object — never passes raw JD to tailoring.
    """
    from app.resume.llm import call_llm_json

    prompt = ANALYZE_JD_USER.format(jd_text=jd_text[:6000])
    llm_kwargs = {"api_key": api_key, "model": model, "max_tokens": 2048}
    if api_keys:
        llm_kwargs["api_keys"] = api_keys

    try:
        result = await call_llm_json(
            system=ANALYZE_JD_SYSTEM,
            user=prompt,
            **llm_kwargs,
        )
        if not isinstance(result, dict):
            raise ValueError("JD analysis did not return a JSON object")
        clean = {k: v for k, v in result.items() if v is not None}
        return JDAnalysis(**clean)
    except Exception as e:
        logger.warning(f"[JDAnalyzer] LLM analysis failed: {e}. Using regex fallback.")
        return _regex_jd_fallback(jd_text)


def _regex_jd_fallback(jd_text: str) -> JDAnalysis:
    """Rule-based fallback JD parsing when LLM is unavailable."""
    jd = JDAnalysis()

    # Common tech keywords to extract with boundary-safe matching (supports C++, C#, .NET, CI/CD)
    tech_pattern = re.compile(
        r"(?<![A-Za-z0-9_])("
        r"Python|JavaScript|TypeScript|Java|C\+\+|C#|Go|Golang|Rust|Kotlin|Swift|Ruby|PHP|Scala|SQL|HTML5?|CSS3?|"
        r"React(?:\.js)?|Next\.js|Vue(?:\.js)?|Angular|Svelte|Tailwind(?:\s+CSS)?|Node\.js|Express(?:\.js)?|NestJS|"
        r"FastAPI|Django|Flask|Spring(?:\s+Boot)?|Ruby on Rails|Rails|\.NET|ASP\.NET|Pydantic|AsyncIO|"
        r"PostgreSQL|Postgres|MySQL|MongoDB|Redis|Elasticsearch|DynamoDB|SQLite|Supabase|Firebase|Snowflake|BigQuery|"
        r"AWS|GCP|Azure|S3|Docker|Kubernetes|Terraform|CI/CD|GitHub Actions|Linux|Git|Nginx|Vercel|"
        r"TensorFlow|PyTorch|scikit-learn|LangChain|LangGraph|LLMs?|RAG|OpenAI|NLP|Vector DBs?|"
        r"Machine Learning|Deep Learning|Computer Vision|Pandas|NumPy|Spark|Airflow|"
        r"REST(?:\s+APIs?)?|GraphQL|gRPC|Kafka|RabbitMQ|Microservices|WebSockets|Prisma|Drizzle|"
        r"Playwright|Cypress|Jest|Pytest|Agile|Scrum"
        r")(?![A-Za-z0-9_])",
        re.I,
    )

    seen_tech: set[str] = set()
    found_tech = []
    for m in tech_pattern.finditer(jd_text):
        token = m.group(1).strip()
        key = token.casefold()
        if key not in seen_tech:
            seen_tech.add(key)
            found_tech.append(token)

    jd.technologies = found_tech[:20]
    jd.required_skills = found_tech[:12]
    jd.keywords = found_tech[:30]

    # Heuristic company extraction
    comp_match = re.search(r"^\s*(?:company|organization|employer)\s*[:\-]\s*([^\n,|]+)", jd_text, re.I | re.M)
    if not comp_match:
        comp_match = re.search(r"\b(?:at|join)\s+([A-Z][A-Za-z0-9&.\- ]{1,40}?)(?=\s*(?:\n|,|\.|\(|is|we|location|remote|\||$))", jd_text)
    if comp_match:
        jd.company = comp_match.group(1).strip()

    # Heuristic role extraction
    role_match = re.search(r"^\s*(?:role|title|position|job title)\s*[:\-]\s*([^\n|]+)", jd_text, re.I | re.M)
    if not role_match:
        first_line = next((l.strip() for l in jd_text.splitlines() if l.strip()), "")
        first_clause = re.split(r"(?:\.\s+|\s*\(|\s*\|)", first_line, maxsplit=1)[0].strip()
        if first_clause and len(first_clause) <= 80 and not first_clause.lower().startswith(("about ", "we are ", "company:")):
            jd.role = re.sub(r"\s+(?:at|@)\s+.+$", "", first_clause, flags=re.I).strip()
    else:
        jd.role = role_match.group(1).strip()

    # Experience level
    if re.search(r"\b(10\+|senior staff|principal|distinguished)\b", jd_text, re.I):
        jd.experience_level = "Principal"
    elif re.search(r"\b(7\+|8\+|9\+|staff|lead engineer)\b", jd_text, re.I):
        jd.experience_level = "Staff"
    elif re.search(r"\b(5\+|6\+|senior)\b", jd_text, re.I):
        jd.experience_level = "Senior"
    elif re.search(r"\b(3\+|4\+|mid[- ]level)\b", jd_text, re.I):
        jd.experience_level = "Mid"
    elif re.search(r"\b(0-2|entry[- ]level|junior|new grad)\b", jd_text, re.I):
        jd.experience_level = "Entry"
    else:
        jd.experience_level = "Mid"

    # Remote/Hybrid/On-site
    if re.search(r"\b(fully remote|100% remote|work from home|location:\s*remote|\bremote\b)\b", jd_text, re.I):
        jd.work_type = "Remote"
    elif re.search(r"\bhybrid\b", jd_text, re.I):
        jd.work_type = "Hybrid"
    elif re.search(r"\bon[- ]?site|in[- ]?office\b", jd_text, re.I):
        jd.work_type = "On-site"

    return jd
