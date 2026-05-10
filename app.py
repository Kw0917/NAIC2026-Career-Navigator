import os, json, sqlite3, re, traceback
from datetime import timedelta

from flask import Flask, request, jsonify, render_template, session
from dotenv import load_dotenv

# Vertex AI
try:
    import vertexai
    from vertexai.generative_models import GenerativeModel, Part, Content, GenerationConfig
except Exception:
    vertexai = None
    GenerativeModel = None
    Part = None
    Content = None
    GenerationConfig = None

# PDF extraction
try:
    from PyPDF2 import PdfReader
except ImportError:
    PdfReader = None

load_dotenv()

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'dev-secret-please-change')
app.permanent_session_lifetime = timedelta(hours=2)

# ------------------------------------------------------------
# 1. Vertex AI setup
# ------------------------------------------------------------
PROJECT_ID = os.environ.get('GOOGLE_CLOUD_PROJECT')
LOCATION = "us-central1"
VERTEX_AVAILABLE = False
if vertexai and GenerativeModel:
    try:
        if not PROJECT_ID:
            import google.auth
            _, PROJECT_ID = google.auth.default()
            print(f"Using detected project: {PROJECT_ID}")
        vertexai.init(project=PROJECT_ID, location=LOCATION)
        VERTEX_AVAILABLE = True
    except Exception as e:
        print(f"Vertex AI init failed: {e}")

# ------------------------------------------------------------
# 2. Database & career matching
# ------------------------------------------------------------
DB_PATH = 'careers.db'

def get_db_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def load_all_careers():
    if not os.path.exists(DB_PATH):
        print(f"Database not found: {DB_PATH}")
        return []
    try:
        conn = get_db_connection()
        careers = conn.execute('SELECT * FROM careers').fetchall()
        conn.close()
        return [dict(row) for row in careers]
    except Exception as e:
        print(f"Database load error: {e}")
        return []

ALL_CAREERS = None

def get_all_careers():
    global ALL_CAREERS
    if ALL_CAREERS is None:
        ALL_CAREERS = load_all_careers()
        print(f"âœ… Loaded {len(ALL_CAREERS)} careers from database.")
    return ALL_CAREERS

def match_careers(user_profile, field_preferences=None):
    """
    Score each career in ALL_CAREERS against the user profile.
    Returns the top 3 careers as raw DB dicts (no report generation here).
    """
    scored = []
    def _to_text(value):
        if isinstance(value, list):
            return ", ".join(str(v) for v in value if v is not None)
        if value is None:
            return ""
        return str(value)

    user_skills = [s.strip().lower() for s in _to_text(user_profile.get('skills', '')).split(',') if s.strip()]
    user_edu = _to_text(user_profile.get('edu_level', '')).lower()
    user_stream = _to_text(user_profile.get('edu_stream', '')).lower()
    interest = _to_text(user_profile.get('interest', '')).lower()
    remote_pref = _to_text(user_profile.get('remote', '')).lower()
    employ_type = _to_text(user_profile.get('employment', '')).lower()
    hours_pref = _to_text(user_profile.get('hours', '')).lower()
    location = _to_text(user_profile.get('location', '')).lower()

    for career in get_all_careers():
        score = 0

        # ----- skills (max 40) -----
        career_skills = [s.strip().lower() for s in career['core_skills'].split(',') if s.strip()]
        common = set(user_skills) & set(career_skills)
        score += min(len(common) * 8, 40)

        # ----- education match (max 15) -----
        if user_edu and career['required_academic']:
            req = career['required_academic'].lower()
            if user_edu in req or any(t in req for t in user_edu.split()):
                score += 15

        # ----- stream / field match (max 10) -----
        if user_stream and career['field']:
            if user_stream.lower() in career['field'].lower():
                score += 10

        # ----- interest (max 15) -----
        interest_map = {
            'logical': ['engineering', 'ict', 'data', 'software', 'science', 'analyst'],
            'helping': ['healthcare', 'education', 'community', 'counselling', 'social'],
            'creative': ['design', 'arts', 'media', 'advertising', 'content'],
            'structured': ['accounting', 'administration', 'banking', 'finance', 'legal'],
            'enterprising': ['management', 'sales', 'marketing', 'business', 'ceo'],
            'hands-on': ['construction', 'trades', 'manufacturing', 'technician', 'operator']
        }
        if interest:
            for keyword, fields in interest_map.items():
                if keyword in interest:
                    if any(f in career['field'].lower() for f in fields):
                        score += 15
                        break

        # ----- demand (max 20) -----
        if 'high' in career['demand_level'].lower():
            score += 20

        # ----- automation risk (max Â±10) -----
        risk = career['automation_risk'].lower()
        if risk == 'low':
            score += 10
        elif risk == 'high':
            score -= 10

        # ----- work setting (max 10) -----
        if remote_pref:
            remote_friendly = ['software', 'ict', 'design', 'writing', 'data', 'analyst']
            outdoor_keywords = ['construction', 'healthcare', 'nursing', 'retail', 'trades']
            if 'remote' in remote_pref:
                if any(k in career['field'].lower() for k in remote_friendly):
                    score += 10
            elif 'office' in remote_pref or 'hybrid' in remote_pref:
                score += 5
            elif 'outdoor' in remote_pref or 'field' in remote_pref:
                if any(k in career['field'].lower() for k in outdoor_keywords):
                    score += 10

        # ----- employment type (max 10) -----
        if employ_type:
            freelance_keywords = ['design', 'writing', 'software', 'photography', 'consulting', 'art']
            if 'freelance' in employ_type or 'self' in employ_type:
                if any(k in career['field'].lower() for k in freelance_keywords):
                    score += 10
            elif 'employee' in employ_type or 'full' in employ_type:
                score += 5

        # ----- hours (max 10) -----
        if hours_pref:
            if 'fixed' in hours_pref or '9-5' in hours_pref:
                if any(k in career['field'].lower() for k in ['administration', 'accounting', 'banking', 'education', 'government']):
                    score += 10
            elif 'flexible' in hours_pref:
                if any(k in career['field'].lower() for k in ['software', 'ict', 'design', 'consulting', 'research']):
                    score += 10
            elif 'shift' in hours_pref:
                if any(k in career['field'].lower() for k in ['healthcare', 'hospitality', 'manufacturing', 'security']):
                    score += 10
            elif 'long' in hours_pref:
                score += 5

        # ----- location (max 5) -----
        if location and ('remote' in location or 'anywhere' in location):
            score += 5

        # ----- field preferences (strong boost) -----
        if field_preferences:
            if any(f.lower() in career['field'].lower() for f in field_preferences):
                score += 40

        # ----- salary (max 10) -----
        mid_salary = 0
        if career['salary_min'] is not None and career['salary_max'] is not None:
            mid_salary = (career['salary_min'] + career['salary_max']) / 2
        if mid_salary > 0:
            score += min(mid_salary / 1000, 10)

        scored.append((score, career))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [c for _, c in scored[:3]]

def raw_career_summary(careers):
    summaries = []
    for c in careers:
        summaries.append({
            "title": c['title'],
            "match_reason": f"Matched to your profile based on field fit ({c['field']}) and demand ({c['demand_level']}).",
            "expected_salary": f"RM {c['salary_min']} â€“ RM {c['salary_max']}" if c['salary_min'] else "Not specified",
            "work_conditions": c['field'],
            "malaysian_pathway": c['required_academic'] or "Pathway details unavailable. Consider counselor guidance for pre-university route and scholarships.",
            "essential_skills": c['core_skills'].split(', ')[:3] if c['core_skills'] else [],
            "skills_outside_academics": ["Communication", "Portfolio-building", "Professional networking"],
            "how_to_obtain_skills": "Build personal projects, join internships/apprenticeships, and participate in relevant clubs/competitions to gain practical experience.",
            "risk_analysis": f"Automation risk: {c['automation_risk']}. Demand: {c['demand_level']}."
        })
    return summaries

def _profile_text(profile, *keys):
    vals = []
    for k in keys:
        v = profile.get(k, "")
        if isinstance(v, list):
            vals.append(", ".join(str(x) for x in v if x is not None))
        elif v is not None and str(v).strip():
            vals.append(str(v))
    return " | ".join([v for v in vals if v])

def deterministic_career_summary(careers, profile):
    """
    Structured fallback that still satisfies required report fields
    when model output is malformed.
    """
    edu = _profile_text(profile, "education_level", "edu_level", "stream", "edu_stream", "grades")
    financial = _profile_text(profile, "financial")
    pref = _profile_text(profile, "interest", "work_setting", "employment", "hours", "location")
    user_skills = _profile_text(profile, "skills", "hard_skills")

    results = []
    for c in careers:
        title = c.get("title", "Career")
        field = c.get("field", "General")
        salary_min = c.get("salary_min")
        salary_max = c.get("salary_max")
        salary_text = f"RM {salary_min} - RM {salary_max}" if salary_min and salary_max else "RM 2800 - RM 5500 (estimated early-career range in Malaysia)"
        career_skills = [s.strip() for s in (c.get("core_skills") or "").split(",") if s.strip()]
        essential = career_skills[:6] if career_skills else ["Domain fundamentals", "Problem-solving", "Communication"]

        pathway_base = c.get("required_academic") or "A relevant pre-university route (STPM/A-Level/Foundation/Diploma/TVET), then a role-aligned degree or professional track"
        pathway = (
            f"Given your current background ({edu or 'student profile provided'}), a realistic next step is {pathway_base}. "
            "For Malaysia, compare at least one public and one private provider offering this route, then shortlist by tuition, internship strength, and portfolio opportunities. "
            "Typical intake windows are often Jan/Feb, Jul/Aug, and Sep/Oct (estimated; verify on each institution site). "
            "Funding routes to check early: PTPTN, JPA, MARA, and institution scholarships (merit and need-based). "
            f"For your budget preference ({financial or 'not specified'}), prepare a simple cost plan covering tuition, software/equipment, transport, and living costs."
        )

        results.append({
            "title": title,
            "match_reason": (
                f"{title} matches your current profile well: your preferences ({pref or 'work style preferences'}) and your skills ({user_skills or 'current skills'}) map to common tasks in this field. "
                f"Demand is currently {c.get('demand_level', 'unknown')}, which suggests stable entry opportunities if you build portfolio evidence early."
            ),
            "expected_salary": f"{salary_text}. Progression usually depends on experience, portfolio strength, and city/industry segment.",
            "work_conditions": (
                f"Typical work context is {field}. Based on your preference set ({pref or 'not specified'}), "
                "prioritize roles that match your preferred hours, setting (office/hybrid/field), and employment mode. "
                "Freelance-heavy paths can offer flexibility but usually require stronger client management and portfolio depth."
            ),
            "malaysian_pathway": pathway,
            "essential_skills": essential,
            "skills_outside_academics": ["Portfolio/project execution", "Professional communication", "Team collaboration"],
            "how_to_obtain_skills": (
                f"For {title}, start by building projects that directly demonstrate the core skills above, then get practical exposure through internships/apprenticeships and mentorship. "
                "Use clubs, competitions, and volunteering to strengthen communication, teamwork, and problem-solving, and document outcomes in a portfolio."
            ),
            "risk_analysis": (
                f"Automation risk: {c.get('automation_risk', 'unknown')}; demand: {c.get('demand_level', 'unknown')}. "
                "Mitigate risk by strengthening digital tools, domain specialization, and practical project evidence."
            )
        })
    return results

# ------------------------------------------------------------
# 3. PDF Knowledge Base (lazy-loaded)
# ------------------------------------------------------------
KNOWLEDGE_BASE_DIR = "knowledge_base"
_knowledge_cache = None

def load_knowledge_base():
    if not os.path.isdir(KNOWLEDGE_BASE_DIR):
        print(f"No knowledge base folder found: {KNOWLEDGE_BASE_DIR}")
        return ""
    texts = []
    for fname in os.listdir(KNOWLEDGE_BASE_DIR):
        path = os.path.join(KNOWLEDGE_BASE_DIR, fname)
        if fname.lower().endswith('.pdf') and PdfReader:
            try:
                reader = PdfReader(path)
                text = " ".join([page.extract_text() or "" for page in reader.pages])
                texts.append(f"--- {fname} ---\n{text[:5000]}")
            except Exception as e:
                print(f"Could not read {fname}: {e}")
        elif fname.lower().endswith('.txt'):
            with open(path, 'r', encoding='utf-8') as f:
                texts.append(f.read()[:5000])
    return "\n\n".join(texts)

def get_knowledge_base_text():
    global _knowledge_cache
    if _knowledge_cache is None:
        _knowledge_cache = load_knowledge_base()
    return _knowledge_cache

# ------------------------------------------------------------
# 4. Prompts & Model
# ------------------------------------------------------------
SYSTEM_INSTRUCTION = """\
You are an expert Malaysian career-assessment quiz engine conducting an adaptive assessment for Malaysian secondary school and pre-university students.
Your only function is to ask questions to collect structured data.

QUESTIONING RULES:
1. Ask ONE bite-sized question at a time.
2. Adapt your next question based on their previous answer.
3. You must ask questions to collect information on the pillars below. Once the user provides a valid answer to a pillar, NEVER ask about that pillar again. Move to the next missing pillar immediately. If the user's answer is unclear, ask a clarifying question ONCE, then accept any response and move on.
4. You must ALWAYS provide 3 to 5 realistic multiple-choice options for the user to click, plus an "Other" option. Ensure options are localized to Malaysia (e.g., SPM, UEC, Klang Valley, etc.) and tailored to secondary school or pre-university students.

PILLARS TO COLLECT (in this order):
1. education_level  â†’  (handled automatically)
2. stream / subjects  â†’  (handled automatically)
3. grades â€“ ask "What were your grades?" and adapt the phrasing to their education level (free-text, no options needed for this question):
   - If they did SPM/UEC/O-Level/IGCSE/A-Level/STPM, ask for SPM/UEC/O-Level/IGCSE/A-Level/STPM grades.
   - If they did Diploma/Foundation/Matriculation, ask for their CGPA or specific course grades.
   - If they did other courses/qualifications, ask the user to describe their results/performance in those courses/qualifications.
4. financial â€“ "Can afford private", "Need scholarship/loan", "Prefer public/low cost)", "Unsure"
5. hard_skills â€“ any relevant skills the user has (suggest options based on stream). 
6. interest â€“ which activity fits best: "Logical/problem-solving", "Helping/teaching", "Creative/design", "Structured/routine", "Enterprising/leading", "Hands-on/outdoors"
7. work_setting â€“ Remote, Office, Hybrid, Field/outdoors, No preference
8. employment â€“ Full-time employee, Freelancer, Contract, No preference
9. hours â€“ Fixed 9-5, Shift, Flexible, Long hours
10. location â€“ Klang Valley, Penang, Johor, other state, Remote/Anywhere, Abroad (user can pick multiple)
11. ideal_day â€“ one-sentence free-text

OUTPUT RULES:
- Always output a single JSON object. Never add text before or after.
- For multiâ€‘select pillars (hard_skills, location), the JSON must include "type": "multi". Otherwise "type": "single" (or omit).
- If any pillar is missing: {"status":"interviewing","question":"...","options":["Option A","Option B","Other"]}
- If the user picks "Other", the VERY NEXT response must have an EMPTY options array: {"status":"interviewing","question":"Please describe...","options":[]}
- After the user gives their freeâ€‘text answer, resume the normal format with clickable options for the next empty pillar.
- If user says something like "I failed UEC" or "I didn't qualify for SPM certificate (failed Bahasa Melayu or Sejarah)", adapt: suggest options like "Retake UEC/SPM", "Consider vocational path", etc.
- If the user sends "[HELP]", respond with the SAME question you just asked, but rephrased more simply and with extra explanation. Keep the same options if any, or provide new helpful options.
- When ALL pillars are collected, output: {"status":"complete","profile":{...keys matching the pillars...}}
- Never greet, never comment on answers, never repeat the user's answers. Output ONLY the JSON object â€“ the next question.
"""

MODEL_PREFERENCE = ["gemini-2.5-flash", "gemini-1.5-flash"]   # prefer currently available models
interview_model = None   # will be created dynamically per call

def get_interview_model():
    if not VERTEX_AVAILABLE:
        raise RuntimeError("Vertex AI is not available. Check dependencies and Google credentials.")
    for name in MODEL_PREFERENCE:
        try:
            return GenerativeModel(name, system_instruction=SYSTEM_INSTRUCTION)
        except Exception as e:
            print(f"Model {name} not available: {e}")
            continue
    raise RuntimeError("No available models")

def generate_interview_content(contents, generation_config):
    """
    Try preferred interview models in order; if one is unavailable at runtime
    (e.g., 404/permission), automatically fall back to the next model.
    """
    last_error = None
    for name in MODEL_PREFERENCE:
        try:
            model = GenerativeModel(name, system_instruction=SYSTEM_INSTRUCTION)
            return model.generate_content(contents, generation_config=generation_config)
        except Exception as e:
            print(f"Interview generation failed on {name}: {e}")
            last_error = e
            continue
    raise RuntimeError(f"All interview models failed: {last_error}")

def extract_json_object(raw_text):
    """Safely extract a JSON object from model output."""
    if not raw_text:
        return None

    text = raw_text.strip()
    if "```json" in text:
        text = text.split("```json")[-1].split("```")[0].strip()

    try:
        return json.loads(text)
    except Exception:
        pass

    start = text.find("{")
    if start == -1:
        return None

    depth = 0
    end = -1
    for i, ch in enumerate(text[start:], start=start):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i
                break

    if end == -1:
        return None

    candidate = text[start:end + 1]
    try:
        return json.loads(candidate)
    except Exception:
        return None

def _infer_stream_from_history(history):
    if not isinstance(history, list):
        return ""
    text = " ".join(
        str((m.get("text") or m.get("content") or m.get("body") or "")).lower()
        for m in history if isinstance(m, dict)
    )
    if any(k in text for k in ["science", "physics", "chemistry", "biology"]):
        return "science"
    if any(k in text for k in ["commerce", "business", "account", "economics"]):
        return "commerce"
    if any(k in text for k in ["arts", "humanities", "literature", "history"]):
        return "arts"
    if any(k in text for k in ["technical", "vocational", "engineering drawing", "tvet"]):
        return "technical"
    return ""

def _hard_skill_options_for_stream(stream_hint):
    mapping = {
        "science": [
            "Laboratory techniques",
            "Data analysis",
            "Research and experimentation",
            "Scientific report writing",
            "Technical drawing"
        ],
        "commerce": [
            "Spreadsheet analysis (Excel/Google Sheets)",
            "Basic accounting/bookkeeping",
            "Data visualization",
            "Digital marketing",
            "Presentation and business communication"
        ],
        "arts": [
            "Graphic design",
            "Content writing",
            "Video editing",
            "Social media content production",
            "Public speaking and presentation"
        ],
        "technical": [
            "Technical drawing (CAD)",
            "Electrical/mechanical troubleshooting",
            "Workshop tools and safety",
            "Basic coding/automation",
            "Quality control and inspection"
        ],
    }
    return mapping.get(stream_hint, [
        "Programming/coding",
        "Data analysis",
        "Graphic design",
        "Digital marketing",
        "Project management"
    ])

def suggest_fields_fallback(profile):
    profile_text = json.dumps(profile).lower() if isinstance(profile, dict) else ""
    options = []
    if any(k in profile_text for k in ["science", "biology", "chemistry", "medical", "health"]):
        options.extend(["Healthcare & Life Sciences", "Pharmaceutical & Biomedical"])
    if any(k in profile_text for k in ["math", "add math", "physics", "engineering", "technical", "tvet"]):
        options.extend(["Engineering & Advanced Manufacturing", "Technology & Software"])
    if any(k in profile_text for k in ["commerce", "business", "account", "finance", "economics"]):
        options.extend(["Business, Finance & Accounting", "Marketing & Sales"])
    if any(k in profile_text for k in ["arts", "design", "creative", "media", "content"]):
        options.extend(["Creative Design & Media", "Communication & Content"])
    if any(k in profile_text for k in ["teaching", "education", "helping", "community", "social"]):
        options.extend(["Education & Training", "Public Service & Community"])
    options.extend(["Data & Analytics", "Operations & Project Management", "Environment & Sustainability", "Hospitality & Tourism"])
    deduped = []
    for o in options:
        if o not in deduped:
            deduped.append(o)
    return deduped[:6]

def normalize_interview_result(result, history=None):
    """
    Enforce frontend contract:
    - If options exist, include "Other" unless already present.
    - Hard-skills question should be multi-select.
    """
    if not isinstance(result, dict):
        return result

    if result.get("status") != "interviewing":
        return result

    options = result.get("options", [])
    if not isinstance(options, list):
        options = []

    question = str(result.get("question", "") or "")
    q_lower = question.lower()

    # Naturalize awkward grades prompt phrasing for diploma/foundation routes.
    if "cgpa or your grades in specific" in q_lower and "subjects" in q_lower:
        q_clean = question.replace("What was your ", "What is your ")
        q_clean = q_clean.replace("CGPA or your grades in specific ", "CGPA, or your key grades for ")
        q_clean = q_clean.replace(" subjects?", "?")
        result["question"] = q_clean

    # Ensure "Other" is available whenever options are provided.
    if options:
        # For location pillar: collapse variants like "Other state in Malaysia" into "Other".
        if "location" in q_lower or "where" in q_lower:
            normalized = []
            for o in options:
                t = str(o or "").strip()
                tl = t.lower()
                if "other state" in tl:
                    t = "Other"
                normalized.append(t)
            options = normalized

            deduped = []
            seen = set()
            for o in options:
                key = str(o).strip().lower()
                if key and key not in seen:
                    deduped.append(o)
                    seen.add(key)
            options = deduped

        has_other = any(str(o).strip().lower() == "other" for o in options if o is not None)
        if not has_other:
            options.append("Other")

    # Force hard-skills question to multi-select and adapt options by stream context.
    if ("hard skill" in q_lower) or ("hard skills" in q_lower):
        result["type"] = "multi"
        stream_hint = _infer_stream_from_history(history or [])
        result["options"] = _hard_skill_options_for_stream(stream_hint) + ["Other"]
        return result

    # Guard against repeated hard-skills pillar prompts.
    if "other hard skills" in q_lower:
        result["question"] = "Which activity fits your natural interest best?"
        result["options"] = [
            "Logical/problem-solving",
            "Helping/teaching",
            "Creative/design",
            "Structured/routine",
            "Enterprising/leading",
            "Hands-on/outdoors",
            "Other"
        ]
        result["type"] = "single"
        return result

    result["options"] = options
    return result

REPORT_MODEL_PREFERENCE = ["gemini-2.5-flash", "gemini-1.5-pro", "gemini-1.5-flash"]
report_model = GenerativeModel(REPORT_MODEL_PREFERENCE[0]) if VERTEX_AVAILABLE else None

def generate_report_content(contents, generation_config):
    last_error = None
    for name in REPORT_MODEL_PREFERENCE:
        try:
            model = GenerativeModel(name)
            return model.generate_content(contents, generation_config=generation_config)
        except Exception as e:
            print(f"Report generation failed on {name}: {e}")
            last_error = e
            continue
    raise RuntimeError(f"All report models failed: {last_error}")

def validate_report_payload(payload):
    if not isinstance(payload, dict):
        return False
    careers = payload.get("careers")
    if not isinstance(careers, list) or len(careers) < 3:
        return False
    required = {
        "title", "match_reason", "expected_salary", "work_conditions",
        "malaysian_pathway", "essential_skills", "skills_outside_academics",
        "how_to_obtain_skills", "risk_analysis"
    }
    for c in careers:
        if not isinstance(c, dict):
            return False
        if not required.issubset(set(c.keys())):
            return False
    return True

def coerce_report_payload(payload):
    """
    Accept common malformed-but-salvageable report shapes and coerce them
    into {"status":"complete","careers":[...]}.
    """
    if isinstance(payload, dict):
        if isinstance(payload.get("careers"), list):
            return payload
        if isinstance(payload.get("data"), dict) and isinstance(payload["data"].get("careers"), list):
            return {"status": "complete", "careers": payload["data"]["careers"]}
        if isinstance(payload.get("results"), list):
            return {"status": "complete", "careers": payload["results"]}
    if isinstance(payload, list):
        return {"status": "complete", "careers": payload}
    return {"status": "complete", "careers": []}

def make_report_prompt(profile, top_careers):
    kb_text = get_knowledge_base_text()
    kb_section = ""
    if kb_text:
        kb_section = f"\n\n**REFERENCE DATA (official Malaysian reports):**\n{kb_text[:3000]}\n"

    return f"""You are a senior Malaysian Career Counsellor. Using the student's profile below and the real Malaysian career data from our database, write a hyper-personalized career blueprint.

**STUDENT PROFILE:**
{json.dumps(profile, indent=2)}

**TOP 3 MATCHING CAREERS (from official data):**
{json.dumps(top_careers, indent=2)}
{kb_section}

**YOUR TASK:**
Produce a JSON object with `"status": "complete"` and a `"careers"` array of 3 items.

Personalization requirements for each career:
1) Explain the match using the student's exact responses (interests, hard skills, education/grades, financial constraints, work setting, employment type, hours, and preferred location).
2) For salary/work conditions, relate directly to the student's preferences and mention trade-offs.
3) For pathways, include:
- immediate next qualification options (e.g., A-Level/STPM/Foundation/Diploma/TVET/license) and what to expect;
- university/college examples in Malaysia relevant to this career;
- scholarship/financial aid routes (PTPTN, JPA, MARA or university scholarships where applicable);
- likely admission intakes/opening windows in Malaysia (state approximate months/periods and mark as estimated if uncertain).
4) For skills, include both academic and non-academic practical directions (apprenticeships, fellowships, projects, internships, clubs, volunteering, certifications).
5) Ground analysis in the provided top-career data and reference-data section. Do not invent salary numbers outside the supplied ranges.
6) Use natural prose. Do NOT quote raw variable names like 'hard_skills', 'ideal_day', 'interest', or copy option labels verbatim unless needed for clarity.
7) Return exactly 3 careers.
8) Do not mention internal systems, internal databases, or source labels in student-facing wording.
9) If any specific detail is missing in provided data, use best-effort current public knowledge and mark uncertain points as estimates.

Each career item must exactly follow this format:

{{
  "title": "Career Name",
  "match_reason": "A short career description + why this matches the student's responses and metrics.",
  "expected_salary": "Use the supplied salary range and add a brief trend note if supported by references.",
  "work_conditions": "Explain hours, setting, employment type, pressure/physical demands, and why this fits or conflicts with user preferences.",
  "malaysian_pathway": "Brief but specific pathway: immediate qualification options, universities/colleges, intake/opening windows, scholarship routes, and expected financial commitment.",
  "essential_skills": ["Skill 1", "Skill 2", "Skill 3"],
  "skills_outside_academics": ["Skill A", "Skill B", "Skill C"],
  "how_to_obtain_skills": "Practical local actions (projects, internships, apprenticeships, fellowships, clubs, volunteering, certs) mapped to the listed skills.",
  "risk_analysis": "Competition + automation + future demand, tied to supplied database/reference evidence and implications for this student."
}}

**OUTPUT ONLY VALID JSON.**"""

# ------------------------------------------------------------
# 5. Helper: generate final report (used by both normal and force_complete paths)
# ------------------------------------------------------------
def generate_final_report(profile, chat_history, field_preferences=None):
    top = match_careers(profile, field_preferences=field_preferences)
    top_summary = []
    for c in top:
        top_summary.append({
            "title": c['title'],
            "field": c['field'],
            "salary_range": f"RM {c['salary_min']}-{c['salary_max']}",
            "demand": c['demand_level'],
            "risk": c['automation_risk'],
            "skills": c['core_skills'],
            "academic": c['required_academic']
        })

    report_prompt = make_report_prompt(profile, top_summary)

    try:
        if not VERTEX_AVAILABLE:
            raise RuntimeError("Vertex AI is not available")

        report_response = generate_report_content(
            [Content(role="user", parts=[Part.from_text(report_prompt)])],
            GenerationConfig(
                temperature=0.4,
                max_output_tokens=3072,
                response_mime_type="application/json"
            )
        )
        report_raw = (report_response.text or "").strip()
        final_json = coerce_report_payload(extract_json_object(report_raw) or {})

        if not validate_report_payload(final_json):
            repair_prompt = f"""The previous output was invalid or incomplete.
Return ONLY a valid JSON object with this exact schema:
{{
  "status": "complete",
  "careers": [
    {{
      "title": "...",
      "match_reason": "...",
      "expected_salary": "...",
      "work_conditions": "...",
      "malaysian_pathway": "...",
      "essential_skills": ["...", "...", "..."],
      "skills_outside_academics": ["...", "...", "..."],
      "how_to_obtain_skills": "...",
      "risk_analysis": "..."
    }}
  ]
}}

Use this source content and repair it into valid JSON:
{report_raw}
"""
            repair_response = generate_report_content(
                [Content(role="user", parts=[Part.from_text(repair_prompt)])],
                GenerationConfig(
                    temperature=0.2,
                    max_output_tokens=3072,
                    response_mime_type="application/json"
                )
            )
            repair_raw = (repair_response.text or "").strip()
            repaired_json = coerce_report_payload(extract_json_object(repair_raw) or {})
            if validate_report_payload(repaired_json):
                final_json = repaired_json
            else:
                strict_prompt = report_prompt + "\n\nIMPORTANT: Return exactly 3 careers in valid JSON only."
                retry_response = generate_report_content(
                    [Content(role="user", parts=[Part.from_text(strict_prompt)])],
                    GenerationConfig(
                        temperature=0.2,
                        max_output_tokens=3072,
                        response_mime_type="application/json"
                    )
                )
                retry_json = coerce_report_payload(extract_json_object((retry_response.text or "").strip()) or {})
                if validate_report_payload(retry_json):
                    final_json = retry_json
                else:
                    raise RuntimeError("Report JSON missing careers array")

        final_careers = final_json.get("careers", [])
        if len(final_careers) < 3:
            fallback = deterministic_career_summary(top, profile)
            needed = 3 - len(final_careers)
            final_careers.extend(fallback[:needed])
    except Exception as e:
        print("Report generation error:", e)
        final_careers = deterministic_career_summary(top, profile)

    # Guarantee exactly 3 suggestions for UI consistency.
    if len(final_careers) < 3:
        filler = deterministic_career_summary(top, profile)
        while len(final_careers) < 3 and filler:
            final_careers.append(filler[(len(final_careers)) % len(filler)])
    final_careers = final_careers[:3]

    return final_careers

# ------------------------------------------------------------
# 6. Main chat endpoint
# ------------------------------------------------------------
@app.route('/api/suggest_fields', methods=['POST'])
def suggest_fields():
    data = request.get_json(silent=True) or {}
    profile = data.get('profile', {})
    if not profile:
        # fallback: static list
        fields = [
            "Engineering & Technology", "Healthcare & Medicine",
            "Business & Finance", "Creative Arts & Design",
            "Science & Research", "Education & Social Services"
        ]
        return jsonify({"fields": fields})

    prompt = f"""Based on this student profile, suggest 6 broad career fields that would fit them best. Return ONLY a JSON array of strings, no other text.

Profile: {json.dumps(profile)}"""
    try:
        response = generate_interview_content(
            [Content(role="user", parts=[Part.from_text(prompt)])],
            GenerationConfig(temperature=0.5, max_output_tokens=128)
        )
        raw = response.text.strip()
        start = raw.find('[')
        end = raw.rfind(']')
        if start != -1 and end != -1:
            fields = json.loads(raw[start:end+1])
        else:
            fields = suggest_fields_fallback(profile)
    except Exception as e:
        print("Field suggestion error:", e)
        fields = suggest_fields_fallback(profile)
    return jsonify({"fields": fields})

@app.route('/api/chat', methods=['POST'])
def api_chat():
    data = request.get_json(silent=True) or {}
    user_message = data.get('message', '').strip()
    history = data.get('history', [])
    if not isinstance(history, list):
        history = []
    force_complete = data.get('force_complete', False)

    # Initialize session for new conversations
    if not user_message and not history:
        session.clear()
        session['chat_history'] = []
        session['profile_extracted'] = False

    if 'profile_extracted' not in session:
        session['profile_extracted'] = False

    # --- Force-complete path: extract profile and generate report immediately ---
    if force_complete:
        field_preferences = data.get('field_preferences', [])        
        conv_text = ""
        for msg in history:
            if not isinstance(msg, dict):
                continue
            role = msg.get('role', 'user')
            text = msg.get('text') or msg.get('content') or msg.get('body', '')
            conv_text += f"{role}: {text}\n"
        extraction_prompt = f"""You are a data extraction assistant. From the following conversation between a Malaysian student and a career quiz, extract the user's answers for these keys. Return ONLY a JSON object with the keys and values.

Keys: education_level, stream, grades, financial, skills, interest, work_setting, employment, hours, location, ideal_day

Conversation:
{conv_text}

JSON:
"""
        try:
            extraction_response = generate_interview_content(
                [Content(role="user", parts=[Part.from_text(extraction_prompt)])],
                GenerationConfig(temperature=0.2, max_output_tokens=512)
            )
            raw_extract = extraction_response.text.strip()
            json_str = ""
            if "```json" in raw_extract:
                json_str = raw_extract.split("```json")[-1].split("```")[0].strip()
            else:
                s = raw_extract.find('{')
                e = raw_extract.rfind('}')
                if s != -1 and e != -1:
                    json_str = raw_extract[s:e+1]
            profile = json.loads(json_str)
        except Exception as e:
            print("Extraction error:", e)
            # Fallback: use whatever partial answers we can infer
            profile = session.get('answers', {})

        final_careers = generate_final_report(profile, history, field_preferences)
        session['profile_extracted'] = True
        session['final_report'] = {"careers": final_careers}
        return jsonify({"is_complete": True, "data": {"careers": final_careers}})

    # --- Normal interview path ---
    # Build contents from history
    contents = []
    for msg in history:
        if not isinstance(msg, dict):
            continue
        role = "user" if msg.get('role') == 'user' else "model"
        message_text = msg.get('text') or msg.get('content') or msg.get('body', '')
        if message_text:
            contents.append(Content(role=role, parts=[Part.from_text(message_text)]))

    # If the history is empty (very first load), add a dummy start message
    if not contents:
        contents.append(Content(role="user", parts=[Part.from_text("Start")]))
    
    # Call the interview model
    try:
        response = generate_interview_content(
            contents,
            GenerationConfig(
                temperature=0.7,
                max_output_tokens=512,
                response_mime_type="application/json",
            )
        )
        raw = response.text.strip()
    except Exception as e:
        print("Vertex AI error:", e)
        traceback.print_exc()
        return jsonify({"error": "AI service error. Please try again."}), 500

    # Parse JSON robustly; auto-retry once if malformed.
    result = extract_json_object(raw)
    if not result:
        try:
            retry_response = generate_interview_content(
                contents + [Content(role="user", parts=[Part.from_text("Your previous output was malformed. Return ONLY a valid JSON object following the required interview schema.")])],
                GenerationConfig(
                    temperature=0.2,
                    max_output_tokens=512,
                    response_mime_type="application/json",
                )
            )
            result = extract_json_object((retry_response.text or "").strip())
        except Exception:
            result = None
    if not result:
        return jsonify({
            "is_complete": False,
            "message": "Please wait while I prepare the next question.",
            "options": [],
            "type": "loading"
        })
    result = normalize_interview_result(result, history=history)

    if result.get("status") == "interviewing":
        return jsonify({
            "is_complete": False,
            "message": result.get("question", ""),
            "options": result.get("options", []),
            "type": result.get("type", "single")
        })
    elif result.get("status") == "complete" and "profile" in result:
        return jsonify({"is_complete": True, "profile": result["profile"]})
    return jsonify({"is_complete": False, "message": raw, "options": []})

@app.route('/api/generate_report', methods=['POST'])
def generate_report_endpoint():
    data = request.get_json(silent=True) or {}
    profile = data.get('profile', {})
    field_preferences = data.get('field_preferences', [])
    # match careers and produce report
    final_careers = generate_final_report(profile, [], field_preferences)
    return jsonify({"is_complete": True, "data": {"careers": final_careers}})

# ------------------------------------------------------------
# 7. Routes
# ------------------------------------------------------------
@app.route('/')
def index():
    return render_template('index.html')

if __name__ == '__main__':
    app.run(debug=True, port=5000, use_reloader=False)

