"""
app/resume/skill_categorizer.py — Automatic skill classification into 9 standard technical categories.

Mandated Categories:
  1. Languages
  2. Frontend
  3. Backend
  4. Databases
  5. DevOps
  6. AI/ML / GenAI
  7. Developer Tools
  8. Core CS
  9. Others
"""

from __future__ import annotations
import re
from typing import List, Dict, Union, Set
from app.resume.models import SkillGroup

# Taxonomy dictionary for rule-based skill categorization
SKILL_TAXONOMY: Dict[str, Set[str]] = {
    "Languages": {
        "python", "javascript", "typescript", "java", "c++", "c#", "c", "go", "golang",
        "rust", "ruby", "php", "swift", "kotlin", "scala", "r", "sql", "html", "css",
        "html5", "css3", "bash", "shell", "powershell", "perl", "haskell", "lua", "dart",
        "assembly", "vba", "matlab", "groovy", "elixir", "clojure", "f#"
    },
    "Frontend": {
        "react", "react.js", "reactjs", "next.js", "nextjs", "vue", "vue.js", "vuejs",
        "angular", "angularjs", "svelte", "sveltekit", "redux", "redux toolkit", "mobx",
        "zustand", "tailwind", "tailwind css", "tailwindcss", "bootstrap", "sass", "scss", "less",
        "material ui", "mui", "shadcn", "shadcn/ui", "chakra ui", "webpack", "vite",
        "babel", "gulp", "npm", "yarn", "pnpm", "webassembly", "wasm", "three.js",
        "d3.js", "chart.js", "responsive design", "flexbox", "css grid"
    },
    "Backend": {
        "node.js", "nodejs", "express", "express.js", "fastapi", "django", "flask",
        "spring", "spring boot", "ruby on rails", "rails", "laravel", "asp.net", ".net",
        "graphql", "rest api", "rest apis", "restful apis", "microservices", "grpc", "celery",
        "kafka", "rabbitmq", "activemq", "zeromq", "socket.io", "websockets",
        "nest.js", "nestjs", "gin", "echo", "actix", "axum", "phoenix",
        "jwt", "jwt authentication", "oauth", "oauth 2.0", "oauth2"
    },
    "Databases": {
        "postgresql", "postgres", "mongodb", "mongo", "mysql", "redis", "sqlite",
        "sqlite3", "dynamodb", "cassandra", "elasticsearch", "opensearch", "pinecone",
        "qdrant", "chroma", "chromadb", "neo4j", "arangodb", "couchdb", "mariadb",
        "oracle", "sql server", "mssql", "cockroachdb", "faiss", "milvus", "vector db"
    },
    "DevOps": {
        "docker", "docker containerization", "kubernetes", "k8s", "aws", "amazon web services", "gcp",
        "google cloud", "google cloud platform", "azure", "ci/cd", "github actions",
        "gitlab ci", "jenkins", "terraform", "ansible", "helm", "nginx", "apache",
        "caddy", "prometheus", "grafana", "datadog", "new relic", "serverless",
        "lambda", "cloudformation", "pulumi", "linux", "ubuntu", "debian", "centos",
        "lora", "v2x", "imu", "iot", "multi-sensor fusion"
    },
    "AI/ML / GenAI": {
        "pytorch", "tensorflow", "keras", "scikit-learn", "sklearn", "opencv",
        "llm", "llms", "large language models", "genai", "genai & agents", "generative ai",
        "langgraph", "langchain", "langsmith", "llamaindex", "rag", "retrieval augmented generation",
        "self-rag", "corrective rag", "crag", "hugging face", "huggingface", "transformers",
        "deep learning", "machine learning", "nlp", "natural language processing", "computer vision",
        "fine-tuning", "lora", "qlora", "ollama", "vllm", "tgi", "bert", "gpt", "whisper",
        "stable diffusion", "prompt engineering", "agentic ai", "semantic search", "embeddings",
        "mcp", "openrouter", "gemini", "groq", "deepseek"
    },
    "Developer Tools": {
        "git", "github", "gitlab", "bitbucket", "vs code", "vscode", "postman",
        "insomnia", "jira", "confluence", "trello", "docker desktop", "pytest",
        "jest", "cypress", "playwright", "selenium", "make", "makefile", "sentry",
        "gdb", "valgrind", "dbeaver", "pgadmin"
    },
    "Core CS": {
        "data structures", "data structures & algorithms", "algorithms", "dbms", "system design",
        "object-oriented programming", "oop", "design patterns", "operating systems",
        "computer networks", "multithreading", "concurrency", "distributed systems",
        "database internals", "compilers", "agile", "scrum", "sdlc", "test-driven development", "tdd"
    }
}

VALID_CATEGORIES = [
    "Languages", "Frontend", "Backend", "Databases", "DevOps",
    "AI/ML / GenAI", "Developer Tools", "Core CS", "Others"
]

GENERIC_NOISE_WORDS = {
    "2.0", "apis", "authentication", "systems", "networks", "secure", "safely",
    "context", "memory", "by~30%", "real-time", "api", "key", "platform",
    "reasoning", "multi-file", "stateful", "failover", "index", "updates", "0"
}


def _strip_skill_punctuation(raw: str) -> str:
    """Trim stray punctuation while preserving leading dots on names like .NET."""
    cleaned = re.sub(r"^[\s•·\-\~–—:,;]+|[\s•·\-\~–—:,;.]+$", "", raw.strip())
    if cleaned.startswith(".") and not re.match(r"^\.[a-zA-Z0-9]", cleaned):
        cleaned = cleaned.lstrip(".")
    return cleaned.strip()


def _matches_skill_term(term: str, text_lower: str) -> bool:
    """Match a skill term on non-alphanumeric boundaries so C++, C#, and .NET work."""
    pattern = r"(?<![a-zA-Z0-9_])" + re.escape(term) + r"(?![a-zA-Z0-9_])"
    return bool(re.search(pattern, text_lower))


def _map_suggested_category(suggested_cat: str) -> str:
    if not suggested_cat:
        return ""
    s_lower = suggested_cat.lower()
    if "lang" in s_lower:
        return "Languages"
    if "front" in s_lower or "web" in s_lower:
        return "Frontend"
    if "back" in s_lower or "api" in s_lower or "server" in s_lower:
        return "Backend"
    if "data" in s_lower or "db" in s_lower:
        return "Databases"
    if "cloud" in s_lower or "devops" in s_lower or "infra" in s_lower:
        return "DevOps"
    if "ai" in s_lower or "ml" in s_lower or "gen" in s_lower or "agent" in s_lower:
        return "AI/ML / GenAI"
    if "tool" in s_lower or "ide" in s_lower:
        return "Developer Tools"
    if "cs" in s_lower or "concept" in s_lower or "core" in s_lower:
        return "Core CS"
    return ""


def _canonical_casing(matched_term: str, original_text: str) -> str:
    """Preserve original casing from source text when matching a taxonomy term."""
    pattern = r"(?<![a-zA-Z0-9_])" + re.escape(matched_term) + r"(?![a-zA-Z0-9_])"
    match = re.search(pattern, original_text, flags=re.IGNORECASE)
    if match:
        return match.group(0)
    return matched_term.upper() if len(matched_term) <= 3 else matched_term.title()


def classify_single_skill(skill_name: str, suggested_cat: str = "") -> str:
    """Classify a single skill string into one of the 9 categories."""
    if not skill_name:
        return "Others"

    clean_skill = _strip_skill_punctuation(skill_name).lower()
    preferred = _map_suggested_category(suggested_cat)

    # 1. Exact match against taxonomy (prefer suggested category on ambiguity like LoRa/LoRA)
    exact_matches = [cat for cat, skills_set in SKILL_TAXONOMY.items() if clean_skill in skills_set]
    if exact_matches:
        if preferred in exact_matches:
            return preferred
        return exact_matches[0]

    # 2. Boundary-safe sub-phrase matching (prefer suggested category on ambiguity)
    sub_matches = []
    for cat, skills_set in SKILL_TAXONOMY.items():
        for item in skills_set:
            if len(item) >= 2 and _matches_skill_term(item, clean_skill):
                sub_matches.append(cat)
                break
    if sub_matches:
        if preferred in sub_matches:
            return preferred
        return sub_matches[0]

    return "Others"


def categorize_skills(raw_skills: List[Union[SkillGroup, dict, str]]) -> List[SkillGroup]:
    """
    Categorize a list of raw skills or existing SkillGroup objects into the 9 canonical categories.
    Handles category-prefixed lines (e.g. 'Languages: C, C++', 'Frontend: React') cleanly.
    Guarantees no duplicate skills, splits comma/bullet lists, strips punctuation artifacts,
    and places every skill into a proper group.
    """
    category_map: Dict[str, List[str]] = {cat: [] for cat in VALID_CATEGORIES}
    seen_skills: Set[str] = set()

    def add_skill(sk: str, suggested_cat: str = ""):
        if not sk:
            return

        sk_clean = _strip_skill_punctuation(sk)
        if not sk_clean or sk_clean in (".", "-", "~", ":", ";", ",", "by", "updates", "2.0"):
            return

        # Only treat an explicit colon as a category header (never split multi-word skills on spaces)
        colon_match = re.match(r"^([A-Za-z0-9\s/&+]+)\s*:\s*(.+)$", sk_clean)
        if colon_match:
            hdr_cat = colon_match.group(1).strip()
            sk_rest = colon_match.group(2).strip()
            if hdr_cat.lower() not in ("http", "https", "mailto") and not sk_rest.startswith("//"):
                for sub_sk in re.split(r"[,|•·;\n–—]", sk_rest):
                    add_skill(sub_sk, suggested_cat=hdr_cat)
                return

        # Always split comma/bullet-separated lists of skills
        if any(sep in sk_clean for sep in [",", "|", ";", "\n", "•", "·"]):
            tokens = re.split(r"[,|;\n•·]", sk_clean)
            if len(tokens) > 1:
                for token in tokens:
                    add_skill(token, suggested_cat=suggested_cat)
                return

        # If a string is a descriptive phrase or bullet fragment (> 2 words, not itself a known taxonomy skill)
        lower_sk = sk_clean.lower()
        is_known_exact = any(lower_sk in skills_set for skills_set in SKILL_TAXONOMY.values())
        exact_match = None
        if not is_known_exact and len(sk_clean.split()) > 2:
            preferred = _map_suggested_category(suggested_cat)
            candidates = []
            for cat_k, skills_set in SKILL_TAXONOMY.items():
                for item in skills_set:
                    if len(item) >= 2 and _matches_skill_term(item, lower_sk):
                        candidates.append((cat_k, item))
                        break
            if candidates:
                exact_match = next((c for c in candidates if c[0] == preferred), candidates[0])

        if exact_match:
            cat, matched_term = exact_match
            canonical_skill = _canonical_casing(matched_term, sk_clean)
            add_skill(canonical_skill, suggested_cat=cat)
            return

        if len(sk_clean.split()) > 4 or len(sk_clean) > 35:
            return

        if lower_sk in seen_skills or len(lower_sk) < 1:
            return

        # Determine best category
        cat = classify_single_skill(sk_clean, suggested_cat=suggested_cat)
        if cat == "Others":
            if lower_sk in GENERIC_NOISE_WORDS or re.search(r"^\d+(\.\d+)?%?$", lower_sk):
                return
            mapped = _map_suggested_category(suggested_cat)
            if mapped:
                cat = mapped

        seen_skills.add(lower_sk)
        category_map[cat].append(sk_clean)

    # Process raw skills input
    for item in raw_skills:
        if isinstance(item, SkillGroup):
            for sk in item.skills:
                add_skill(sk, item.category)
        elif isinstance(item, dict):
            cat = item.get("category", "")
            skills = item.get("skills", [])
            for sk in skills:
                add_skill(str(sk), cat)
        elif isinstance(item, str):
            lines = item.splitlines()
            for line in lines:
                add_skill(line)

    # Convert back to List[SkillGroup], keeping only non-empty categories
    result: List[SkillGroup] = []
    for cat in VALID_CATEGORIES:
        if category_map[cat]:
            result.append(SkillGroup(category=cat, skills=category_map[cat]))

    return result

