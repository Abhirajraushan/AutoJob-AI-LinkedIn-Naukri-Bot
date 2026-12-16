"""Classification & normalization helpers for LinkedIn connections, companies, personas, and resume tracks."""
import re
from urllib.parse import urlsplit

CYBER_KEYWORDS = re.compile(
    r"\b("
    r"cyber\s*security|infosec|information\s*security|appsec|application\s*security|"
    r"devsecops|secops|soc\b|siem|splunk|qradar|sentinel|sentinelone|crowdstrike|"
    r"palo\s*alto|fortinet|zscaler|check\s*point|qualys|tenable|rapid7|mandiant|"
    r"pentest|penetration\s*test|ethical\s*hack|red\s*team|blue\s*team|purple\s*team|"
    r"threat|incident\s*response|dfir|forensic|vulnerability|vapt|ciso|iam\b|"
    r"identity\s*(?:and|&)\s*access|zero\s*trust|ot\s*security|ics\s*security|scada|"
    r"malware|grc|security\s*(?:analyst|engineer|architect|consultant|lead|manager|specialist|researcher)|"
    r"network\s*security|cloud\s*security|cyber\s*defense|cyber\s*range|bug\s*bounty|"
    r"digital\s*identity|workforce\s*identity|cryptography|casb|data\s*protection"
    r")\b",
    re.I,
)

SOFTWARE_KEYWORDS = re.compile(
    r"\b("
    r"software|sde|swe|developer|backend|back-end|full[\s-]*stack|frontend|front-end|"
    r"golang|\bgo\b|java\b|spring\s*boot|python|node\.?js|react|angular|typescript|"
    r"microservices|distributed\s*systems|platform\s*engineer|systems\s*engineer|"
    r"devops|sre|site\s*reliability|cloud\s*engineer|data\s*engineer|ml\s*engineer|"
    r"engineering\s*manager|vp\s*of?\s*engineering|cto|tech\s*lead|staff\s*engineer|"
    r"principal\s*engineer|architect|programmer|coder|mobile\s*engineer|android|ios"
    r")\b",
    re.I,
)

RECRUITER_RE = re.compile(
    r"\b("
    r"recruit(?:er|ing|ment)|talent\s*acquisition|\bta\b|\bhr\b|human\s*resources|"
    r"people\s*(?:partner|operations|team)|hrbp|sourcer|staffing|hiring\s*lead|campus\s*hiring"
    r")\b",
    re.I,
)

LEADER_RE = re.compile(
    r"\b("
    r"vp|vice\s*president|head\s*of|director|cto|ciso|chief|engineering\s*manager|"
    r"security\s*manager|tech(?:nical)?\s*lead|team\s*lead|principal|staff\s*engineer|"
    r"architect|sdm|em\b|founder|co-founder|partner|avp|svp|evp|manager"
    r")\b",
    re.I,
)

PEER_RE = re.compile(
    r"\b("
    r"engineer|developer|analyst|consultant|specialist|scientist|sde|swe|"
    r"programmer|researcher|associate|sre|devops|architect|administrator"
    r")\b",
    re.I,
)

STUDENT_OR_SEEKING_RE = re.compile(
    r"\b("
    r"student|intern(?:ship)?|fresher|aspiring|undergrad(?:uate)?|pursuing|attending|"
    r"learner|final\s*year|pre[- ]?final|sophomore|freshman|campus\s+ambassador|"
    r"open\s+to\s+work|(?:1st|2nd|3rd|4th)\s*year|bca\s+graduate|mca\s+graduate|cdac|pg-ditiss"
    r")\b",
    re.I,
)

BATCH_YEAR_RE = re.compile(
    r"(?:"
    r"(?:cse|ece|eee|it|ai|ml|aiml|cs|b\.?\s*tech|b\.?\s*e\.?|m\.?\s*tech|bca|mca|b\.?\s*sc|class\s+of|batch|grad(?:uating)?)\s*['’]?(?:20)?2[4-9]\b"
    r"|['’](?:25|26|27|28|29)\b"
    r"|\b202[5-9]\s*(?:batch|grad|passout|aspirant)\b"
    r")",
    re.I,
)

UNIVERSITY_RE = re.compile(
    r"\b("
    r"university|college|institute\s+of\s+(?:engineering|technology|management|science)|"
    r"chandigarh\s+university|panjab\s+university|mmmut|iiit\w*|nit\s+\w+|vit\b|srm\b|kiit\b|"
    r"amity|galgotias|lpu\b|chitkara|thapar|dtu\b|nsut\b|jadavpur|anna\s+university|nfsu\b"
    r")\b",
    re.I,
)

STAFF_AT_UNIV_RE = re.compile(
    r"\b(professor|faculty|lecturer|dean|registrar|research\s+(?:scientist|fellow|associate)|"
    r"software\s+developer|software\s+engineer|project\s+engineer|postdoc|phd)\b",
    re.I,
)

_LEGAL_SUFFIX_RE = re.compile(
    r"(?:,?\s+(?:inc\.?|llc|l\.l\.c\.?|llp|ltd\.?|limited|pvt\.?\s*ltd\.?|private\s*limited|"
    r"corp\.?|corporation|plc|gmbh|co\.?|technologies|technology|solutions|services))+\s*$",
    re.I,
)


def normalize_linkedin_url(url: str) -> str:
    """Normalize any LinkedIn /in/ profile URL to canonical https://www.linkedin.com/in/<slug>/."""
    raw = (url or "").strip()
    if not raw:
        return ""
    m = re.search(r"linkedin\.com/in/([^/?#\s]+)", raw, re.I)
    if m:
        slug = m.group(1).strip().rstrip("/")
        return f"https://www.linkedin.com/in/{slug}/"
    if raw.startswith("http"):
        parts = urlsplit(raw)
        path = parts.path.rstrip("/")
        if "/in/" in path:
            slug = path.split("/in/", 1)[1].split("/", 1)[0]
            return f"https://www.linkedin.com/in/{slug}/"
    return raw


def extract_slug(url: str) -> str:
    m = re.search(r"/in/([^/?#\s]+)", url or "", re.I)
    return m.group(1).strip().lower() if m else ""


def normalize_company(company: str) -> str:
    """Normalize company display names so 'Microsoft Corp' & 'Microsoft India' share rotation state."""
    s = re.sub(r"\s+", " ", (company or "").strip())
    if not s:
        return ""
    # Strip trailing parentheticals like "(India)"
    s = re.sub(r"\s*\([^)]{1,30}\)\s*$", "", s).strip()
    # Strip legal entity suffixes iteratively
    prev = None
    while prev != s:
        prev = s
        s = _LEGAL_SUFFIX_RE.sub("", s).strip(" ,.-")
    words = s.split()
    if len(words) > 1 and words[-1].lower() in ("india", "usa", "uk", "global"):
        s = " ".join(words[:-1]).strip(" ,.-")
    return s.lower() or company.strip().lower()


def is_student_connection(position_or_headline: str = "", company: str = "") -> bool:
    """Return True if the connection is a student / 2024-2029 batch undergrad / intern."""
    text = (position_or_headline or "").strip()
    comp = (company or "").strip()
    combined = f"{text} {comp}".strip()
    if not combined:
        return False
    if STUDENT_OR_SEEKING_RE.search(text):
        return True
    if BATCH_YEAR_RE.search(text) or BATCH_YEAR_RE.search(comp):
        # Allow working engineers whose bio happens to mention grad year alongside a real job title
        if not PEER_RE.search(text) and not LEADER_RE.search(text) and not RECRUITER_RE.search(text):
            return True
        if not comp or UNIVERSITY_RE.search(comp):
            return True
    if UNIVERSITY_RE.search(comp) and not STAFF_AT_UNIV_RE.search(text):
        # e.g. Company='Chandigarh University' and Position='B.Tech CSE' or blank
        if not PEER_RE.search(text) and not LEADER_RE.search(text) and not RECRUITER_RE.search(text):
            return True
        if re.search(r"\b(b\.?\s*tech|m\.?\s*tech|b\.?\s*e|bca|mca|cse|ece|student)\b", text, re.I):
            return True
    if re.search(r"\b(b\.?\s*tech|m\.?\s*tech|bca|mca)\b", text, re.I) and not PEER_RE.search(text):
        return True
    return False


def classify_persona(position_or_headline: str, company: str = "") -> str:
    """Classify connection into recruiter_hr | leader_manager | peer_engineer | student | other."""
    text = (position_or_headline or "").strip()
    if is_student_connection(text, company):
        return "student"
    if not text:
        return "other"
    if RECRUITER_RE.search(text):
        return "recruiter_hr"
    if LEADER_RE.search(text):
        return "leader_manager"
    if PEER_RE.search(text):
        return "peer_engineer"
    return "other"


def classify_track(position: str = "", company: str = "", default_track: str = "software_dev") -> str:
    """Infer whether Software Developer or Cybersecurity resume fits this connection best."""
    pos_text = position or ""
    comp_text = company or ""
    # Check position first (strongest signal of what team the connection works on)
    if CYBER_KEYWORDS.search(pos_text):
        return "cybersecurity"
    if SOFTWARE_KEYWORDS.search(pos_text):
        return "software_dev"
    # Check company if position was generic (e.g. Recruiter / HR at CrowdStrike or Palo Alto)
    if CYBER_KEYWORDS.search(comp_text):
        return "cybersecurity"
    return default_track if default_track in ("software_dev", "cybersecurity") else "software_dev"
