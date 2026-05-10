import re
import sqlite3
import os

def parse_parts(filepath):
    with open(filepath, 'r', encoding='utf-8') as f:
        content = f.read()

    patterns = [
        r'##\s*3\.\s*Job Classification\s*:?',
        r'##\s*3\.\s*Job Classification\s*',
        r'Job Classification\s*:',
        r'Job Classification'
    ]
    start_pos = None
    for pat in patterns:
        match = re.search(pat, content, re.IGNORECASE)
        if match:
            start_pos = match.start()
            break
    if start_pos is None:
        print("Cannot find 'Job Classification' header. First 500 chars of file:")
        print(content[:500])
        raise ValueError("Job Classification section not found.")

    text = content[start_pos:]

    part_pattern = re.compile(r'^\d+\)\s*📊\s*PART\s+\d+\s*—\s*(.+)$', re.MULTILINE)
    parts = []
    current_name = None
    current_start = None

    for match in part_pattern.finditer(text):
        if current_name:
            part_text = text[current_start:match.start()]
            parts.append((current_name.strip(), part_text))
        current_name = match.group(1).strip()
        current_start = match.end()
    if current_name:
        part_text = text[current_start:]
        parts.append((current_name, part_text))
    return parts

def extract_job_titles(part_text):
    titles = re.findall(r'^\s*[a-z]\)\s*(.*?)$', part_text, re.MULTILINE)
    return [t.strip() for t in titles if t.strip() and not t.strip().lower().startswith('job')]

def extract_salary_range(part_text):
    lines = part_text.split('\n')
    star_line = None
    for line in lines:
        if '⭐' in line and 'RM' in line:
            star_line = line
            break
    if not star_line:
        for line in lines:
            if re.search(r'RM\s*[\d,]+k?\s*–\s*RM\s*[\d,]+k?', line):
                star_line = line
                break
    if not star_line:
        return 0, 0

    nums = re.findall(r'\d[\d,]*', star_line)
    if len(nums) >= 2:
        sal_min = int(nums[0].replace(',', ''))
        sal_max = int(nums[1].replace(',', ''))
        if 'k' in star_line.lower():
            sal_min *= 1000
            sal_max *= 1000
        return sal_min, sal_max
    return 0, 0

def extract_skills(part_text):
    section = re.search(
        r'Required skills[\s\S]*?(?=Experience level|Number of job|⚠️|\n\d+\)|\Z)',
        part_text, re.DOTALL | re.IGNORECASE
    )
    if not section:
        return []

    text = section.group(0)
    skills = []
    for line in text.split('\n'):
        line = line.strip()
        if not line or '**' in line:
            continue
        # i), ii), a), 1) etc.
        m = re.match(r'\s*[a-z0-9]+\)\s*(.*)', line, re.IGNORECASE)
        if m:
            skill = m.group(1).strip()
            skill = re.sub(r'\s*\(.*?\)', '', skill)
            if skill and not skill.startswith('---'):
                skills.append(skill)
            continue
        if line.startswith('- ') and '**' not in line:
            skill = line[2:].strip()
            skill = re.sub(r'\s*\(.*?\)', '', skill)
            if skill:
                skills.append(skill)
    return skills

def extract_academic(part_text):
    special = re.search(r'SPECIAL REQUIREMENT[\s\S]*?(?=\n\d+\)|\n##|\Z)', part_text, re.IGNORECASE)
    if not special:
        return ''
    text = special.group(0)
    lines = text.split('\n')
    academic_parts = []
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        # Check if line mentions degree/diploma
        if re.search(r'(?:Diploma|Degree|Bachelor|Master)', line, re.IGNORECASE):
            # If line ends with ':' and next lines are bullet points, collect them
            if line.rstrip().endswith(':') and i+1 < len(lines):
                # Collect subsequent list items
                j = i+1
                while j < len(lines) and lines[j].strip() and (lines[j].strip().startswith('-') or lines[j].strip().startswith('*') or lines[j].strip().startswith('•')):
                    item = re.sub(r'^\s*[-*•]\s*', '', lines[j].strip())
                    if item:
                        academic_parts.append(item)
                    j += 1
                i = j - 1
            else:
                # Line contains the actual pathway (e.g., "Degree in Computer Science / IT")
                # Remove leading bullet if any
                item = re.sub(r'^\s*[-*•]\s*', '', line)
                if ':' in item:
                    # Take the part after the colon if meaningful
                    after_colon = item.split(':', 1)[1].strip()
                    if after_colon:
                        academic_parts.append(after_colon)
                    else:
                        academic_parts.append(item)
                else:
                    academic_parts.append(item)
        i += 1
    return '; '.join(academic_parts) if academic_parts else ''

def assign_demand_level(part_name, job_title, critical_list):
    if any(c.lower() in job_title.lower() for c in critical_list):
        return 'High (TalentCorp COL)'
    return 'Moderate'

def assign_automation_risk(part_name):
    part_lower = part_name.lower()
    if any(kw in part_lower for kw in ['accounting', 'admin', 'call centre', 'customer service']):
        return 'High'
    if any(kw in part_lower for kw in ['engineering', 'healthcare', 'design', 'ict', 'information', 'software', 'cyber']):
        return 'Low'
    return 'Medium'

def build_careers(parts, critical_list):
    careers = []
    for part_name, part_text in parts:
        job_titles = extract_job_titles(part_text)
        if not job_titles:
            continue
        sal_min, sal_max = extract_salary_range(part_text)
        skills = extract_skills(part_text)
        academic = extract_academic(part_text)

        for title in job_titles:
            demand = assign_demand_level(part_name, title, critical_list)
            risk = assign_automation_risk(part_name)
            career = {
                'title': title,
                'field': part_name,
                'salary_min': sal_min,
                'salary_max': sal_max,
                'demand_level': demand,
                'automation_risk': risk,
                'required_academic': academic if academic else 'Not specified',
                'core_skills': ', '.join(skills[:5]) if skills else 'Not specified',
                'malaysia_context': f'Industry: {part_name}'
            }
            careers.append(career)
    return careers

def create_db(db_path='careers.db'):
    conn = sqlite3.connect(db_path)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS careers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            field TEXT,
            salary_min INTEGER,
            salary_max INTEGER,
            demand_level TEXT,
            automation_risk TEXT,
            required_academic TEXT,
            core_skills TEXT,
            malaysia_context TEXT
        )
    ''')
    conn.commit()
    return conn

def insert_careers(conn, careers):
    c = conn.cursor()
    c.execute('DELETE FROM careers')
    for career in careers:
        c.execute('''
            INSERT INTO careers (title, field, salary_min, salary_max, demand_level,
                                 automation_risk, required_academic, core_skills, malaysia_context)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            career['title'], career['field'],
            career['salary_min'], career['salary_max'],
            career['demand_level'], career['automation_risk'],
            career['required_academic'], career['core_skills'],
            career['malaysia_context']
        ))
    conn.commit()

CRITICAL_LIST = [
    "Finance Managers", "Software Developers", "Pharmacists",
    "Crane, Hoist and Related Plant Operators", "Industrial and Production Engineers",
    "Mechanical Engineers", "Information and Communications Technology Managers",
    "Business Services Managers", "Manufacturing Professionals",
    "Information Technology System Administrators", "Mechanical Engineering Technicians",
    "Physiotherapists", "Chemical and Physical Science Technicians",
    "Draughtspersons and Surveying Technicians", "Motor Vehicle Mechanics and Repairers"
]

if __name__ == '__main__':
    print("Parsing Career finder.md ...")
    script_dir = os.path.dirname(os.path.abspath(__file__))
    input_path = os.path.join(script_dir, 'Career finder.md')
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Input file not found: {input_path}")
    parts = parse_parts(input_path)
    print(f"Found {len(parts)} industry parts")
    careers = build_careers(parts, CRITICAL_LIST)
    print(f"Extracted {len(careers)} careers")
    conn = create_db()
    insert_careers(conn, careers)
    conn.close()
    print("Database built successfully: careers.db")