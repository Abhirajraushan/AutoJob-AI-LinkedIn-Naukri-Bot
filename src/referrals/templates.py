"""5-Variant Referral Message Engine, Dual-Track Resume Config & Per-Company Smart Rotation."""
import copy
import re
import shutil
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

from src.config import CONFIG_DIR, DATA_DIR, ROOT
from src.web.resume_parser import parse_resume

REFERRAL_CFG_PATH = CONFIG_DIR / "referral_hub.yaml"
ATTACHMENTS_DIR = DATA_DIR / "resumes" / "attachments"
_PARSED_RESUME_CACHE: dict[tuple[str, float], dict[str, Any]] = {}

DEFAULT_TEMPLATES: list[dict[str, Any]] = [
    {
        "id": "tpl_peer_tech",
        "name": "1. Peer Engineer Referral Ask",
        "persona_affinity": "peer_engineer",
        "enabled": True,
        "description": "Polite, zero-fluff peer message with graceful out and attached resume.",
        "body": (
            "Hi {first_name}, I noticed you're at {company} and wanted to check if there are any open {role}{job_id_line} roles on your team or nearby. "
            "I work as a {my_title} at {my_company} with {years_phrase} of experience in {skills_short}. "
            "I've attached my resume here in case you'd be open to referring me. Totally understand if not, and thanks either way!"
        ),
    },
    {
        "id": "tpl_leader_value",
        "name": "2. Manager / Tech Lead Value Pitch",
        "persona_affinity": "leader_manager",
        "enabled": True,
        "description": "Short, respectful value summary for managers & tech leads without pushiness.",
        "body": (
            "Hello {first_name}, I'm exploring {role}{job_id_line} opportunities at {company}. "
            "I'm currently a {my_title} at {my_company} ({years_phrase} experience in {skills_short}, working on {highlight}). "
            "Attached my resume here for quick context. If your team happens to be hiring, I'd really appreciate a referral or a quick pointer. Thanks for your time!"
        ),
    },
    {
        "id": "tpl_recruiter_direct",
        "name": "3. Recruiter / HR Direct Match",
        "persona_affinity": "recruiter_hr",
        "enabled": True,
        "description": "Crisp, scannable note for recruiters with stack, experience, and notice period.",
        "body": (
            "Hi {first_name}, thanks for connecting! I'm exploring {role}{job_id_line} openings at {company}. "
            "I have {years_phrase} of experience as a {my_title} at {my_company} ({skills_short}; {notice_label}). "
            "I've attached my resume here. If any current role matches my profile, I'd be grateful to be considered. Thank you!"
        ),
    },
    {
        "id": "tpl_warm_reconnect",
        "name": "4. Warm Reconnect & Soft Referral Ask",
        "persona_affinity": "other",
        "enabled": True,
        "description": "Polite, low-pressure reconnection check-in for broad connections.",
        "body": (
            "Hey {first_name}, hope things are going well at {company}. Since we're connected here, I wanted to ask if {company} is currently hiring for {role}{job_id_line} roles. "
            "I have {years_phrase} of experience in {skills_short} at {my_company} and attached my resume here. "
            "Even pointing me to the right team would help a lot, and no worries at all if not!"
        ),
    },
    {
        "id": "tpl_job_id_direct",
        "name": "5. Direct Opportunity & Referral Ask",
        "persona_affinity": "any",
        "enabled": True,
        "description": "Short, direct, courteous 4-line note when messaging multiple people at one company.",
        "body": (
            "Hi {first_name}, I'm interested in {role}{job_id_line} roles at {company}. "
            "Currently working at {my_company} as a {my_title} ({years_phrase} in {skills_short}). "
            "I've attached my resume here. If you're comfortable sharing a referral or letting me know if your team has openings, I'd really appreciate it. Thanks!"
        ),
    },
]


def _read_yaml_safe(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def _detect_default_config() -> dict[str, Any]:
    prof_be = _read_yaml_safe(CONFIG_DIR / "profile_backend.yaml")
    prof_cy = _read_yaml_safe(CONFIG_DIR / "profile_cybersecurity.yaml")
    prof_main = _read_yaml_safe(CONFIG_DIR / "profile.yaml")

    personal = prof_be.get("personal") or prof_main.get("personal") or {}
    exp = prof_be.get("experience") or prof_main.get("experience") or {}

    full_name = personal.get("full_name", "Candidate")
    slug_name = re.sub(r"[^A-Za-z0-9]+", "_", full_name).strip("_") or "Candidate"

    # Prefer repo's dedicated dual resumes when present
    sw_candidates = [
        ROOT / "backend_resume" / "Abhiraj_____Resume (1).pdf",
        ROOT / prof_be.get("resume_path", ""),
        ROOT / "resume" / "resume.pdf",
    ]
    sw_path = next((p for p in sw_candidates if p and p.is_file()), sw_candidates[-1])

    cy_candidates = [
        ROOT / "cybersecurity_resume" / "Abhiraj__Resume.pdf",
        ROOT / prof_cy.get("resume_path", ""),
        ROOT / "resume" / "resume.pdf",
    ]
    cy_path = next((p for p in cy_candidates if p and p.is_file()), cy_candidates[-1])

    try:
        sw_rel = sw_path.resolve().relative_to(ROOT.resolve()).as_posix()
    except Exception:
        sw_rel = str(sw_path)
    try:
        cy_rel = cy_path.resolve().relative_to(ROOT.resolve()).as_posix()
    except Exception:
        cy_rel = str(cy_path)

    return {
        "sender": {
            "full_name": full_name,
            "my_title": exp.get("current_title", "Software Developer"),
            "my_company": "IIT Bhubaneswar" if "iit" in str(exp.get("current_company", "")).lower() else exp.get("current_company", "IIT Bhubaneswar"),
            "years": 1,
            "notice_period_days": int(exp.get("notice_period_days", 30) or 30),
        },
        "limits": {
            "daily_cap": 15,
            "per_company": 10,
            "cooldown_days": 30,
            "min_delay_sec": 35,
            "max_delay_sec": 75,
            "skip_if_already_chatted": True,
            "skip_if_attach_fails": False,
        },
        "tracks": {
            "software_dev": {
                "label": "Software Development",
                "default_role": "Software Developer / Backend Engineer",
                "resume_path": sw_rel,
                "attachment_name": "resume_AbhirajRaushan.pdf",
                "skills": "Go, Java (Spring Boot), Python, FastAPI, PostgreSQL, Docker & AWS",
                "skills_short": "Go, Java, Python & Spring Boot",
                "highlight": "scalable backend services and REST APIs",
            },
            "cybersecurity": {
                "label": "Cybersecurity",
                "default_role": "Cybersecurity / Security Engineer",
                "resume_path": cy_rel,
                "attachment_name": "resume_AbhirajRaushan.pdf",
                "skills": "Cybersecurity, OT/ICS Security, SIEM/SOC, Penetration Testing, Vulnerability Assessment & Threat Detection",
                "skills_short": "Cybersecurity, AppSec, OT/ICS & SIEM",
                "highlight": "threat detection, vulnerability assessment, and OT/ICS security",
            },
        },
        "templates": copy.deepcopy(DEFAULT_TEMPLATES),
    }


def load_referral_config() -> dict[str, Any]:
    defaults = _detect_default_config()
    if not REFERRAL_CFG_PATH.exists():
        save_referral_config(defaults)
        return defaults
    loaded = _read_yaml_safe(REFERRAL_CFG_PATH)
    # Merge missing top-level keys cleanly
    for key in ("sender", "limits", "tracks"):
        if key not in loaded or not isinstance(loaded[key], dict):
            loaded[key] = defaults[key]
        else:
            for sub_k, sub_v in defaults[key].items():
                if sub_k not in loaded[key]:
                    loaded[key][sub_k] = sub_v
                elif isinstance(sub_v, dict) and isinstance(loaded[key][sub_k], dict):
                    for k2, v2 in sub_v.items():
                        loaded[key][sub_k].setdefault(k2, v2)
    if not loaded.get("templates"):
        loaded["templates"] = defaults["templates"]
    return loaded


def save_referral_config(cfg: dict[str, Any]) -> dict[str, Any]:
    REFERRAL_CFG_PATH.parent.mkdir(parents=True, exist_ok=True)
    REFERRAL_CFG_PATH.write_text(
        yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return cfg


def reset_default_templates() -> list[dict[str, Any]]:
    cfg = load_referral_config()
    cfg["templates"] = copy.deepcopy(DEFAULT_TEMPLATES)
    save_referral_config(cfg)
    return cfg["templates"]


def resolve_track_resume(cfg: dict[str, Any], track: str) -> dict[str, Any]:
    """Return metadata, source Path, clean attachment Path, and parsed skills for a track."""
    t_key = "cybersecurity" if track == "cybersecurity" else "software_dev"
    track_cfg = (cfg.get("tracks") or {}).get(t_key, {})
    rel_or_abs = track_cfg.get("resume_path", "")
    src_path = Path(rel_or_abs) if Path(rel_or_abs).is_absolute() else (ROOT / rel_or_abs)
    exists = src_path.is_file()
    clean_name = track_cfg.get("attachment_name") or (
        "Cybersecurity_Resume.pdf" if t_key == "cybersecurity" else "Software_Developer_Resume.pdf"
    )
    if not clean_name.lower().endswith(".pdf"):
        clean_name += ".pdf"

    parsed = {}
    if exists:
        try:
            cache_key = (str(src_path.resolve()), src_path.stat().st_mtime)
            if cache_key not in _PARSED_RESUME_CACHE:
                _PARSED_RESUME_CACHE[cache_key] = parse_resume(src_path)
            parsed = _PARSED_RESUME_CACHE[cache_key]
        except Exception:
            parsed = {}

    return {
        "track": t_key,
        "label": track_cfg.get("label", t_key),
        "default_role": track_cfg.get("default_role", ""),
        "resume_path": rel_or_abs,
        "abs_path": str(src_path) if exists else "",
        "exists": exists,
        "size_kb": round(src_path.stat().st_size / 1024, 1) if exists else 0,
        "attachment_name": clean_name,
        "skills": track_cfg.get("skills", ""),
        "skills_short": track_cfg.get("skills_short", ""),
        "highlight": track_cfg.get("highlight", ""),
        "parsed_skills": parsed.get("skills", [])[:18],
        "parsed_name": parsed.get("name", ""),
        "parsed_experience": parsed.get("experience_label", ""),
    }


def prepare_attachment_file(cfg: dict[str, Any], track: str) -> Path | None:
    """Copy track PDF to a track-isolated folder with clean filename (e.g. resume_AbhirajRaushan.pdf)
    so both Software Dev and Cybersecurity tracks can share the same professional filename without overwriting."""
    t_key = "cybersecurity" if track == "cybersecurity" else "software_dev"
    info = resolve_track_resume(cfg, t_key)
    if not info["exists"]:
        return None
    src = Path(info["abs_path"])
    track_dir = ATTACHMENTS_DIR / t_key
    track_dir.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", info["attachment_name"]).strip("_") or "resume_AbhirajRaushan.pdf"
    dst = track_dir / safe_name
    if not dst.exists() or dst.stat().st_size != src.stat().st_size or dst.stat().st_mtime < src.stat().st_mtime:
        shutil.copyfile(src, dst)
    return dst


def select_template_for_recipient(
    templates: list[dict[str, Any]],
    persona: str,
    used_for_company: list[str],
) -> tuple[dict[str, Any], int]:
    """Pick the best enabled template for this recipient, rotating evenly across all 5 variants per company.

    Returns (template_dict, cycle_index) where cycle_index = how many times this template was already
    used at this company (0 = first time, 1 = second time -> triggers subtle greeting variation).
    """
    enabled = [t for t in templates if t.get("enabled", True) and (t.get("body") or "").strip()]
    if not enabled:
        enabled = copy.deepcopy(DEFAULT_TEMPLATES)

    counts = Counter(used_for_company)
    min_count = min(counts.get(t["id"], 0) for t in enabled)
    least_used = [t for t in enabled if counts.get(t["id"], 0) == min_count]

    # Avoid repeating the exact previous template used at this company when alternatives exist
    last_id = used_for_company[-1] if used_for_company else None
    if last_id and len(least_used) > 1:
        filtered = [t for t in least_used if t["id"] != last_id]
        if filtered:
            least_used = filtered

    # Prefer persona-aligned template among least-used candidates
    for t in least_used:
        if t.get("persona_affinity") == persona:
            return t, min_count
    for t in least_used:
        if t.get("persona_affinity") in ("any", "other"):
            return t, min_count
    return least_used[0], min_count


class _SafeDict(dict):
    def __missing__(self, key):
        return ""


def render_referral_message(
    template: dict[str, Any],
    cfg: dict[str, Any],
    recipient: dict[str, Any],
    track: str,
    role_override: str = "",
    job_id: str = "",
    cycle_index: int = 0,
) -> str:
    """Render personalized message using recipient metadata + selected resume track."""
    t_key = "cybersecurity" if track == "cybersecurity" else "software_dev"
    track_cfg = (cfg.get("tracks") or {}).get(t_key, {})
    sender = cfg.get("sender") or {}

    full_name = (recipient.get("full_name") or "").strip()
    first_name = (recipient.get("first_name") or (full_name.split()[0] if full_name else "") or "there").strip()
    first_name = first_name.split()[0].title() if first_name != "there" else "there"
    company = (recipient.get("company") or "your company").strip()
    position = (recipient.get("position") or recipient.get("headline") or "").strip()
    role = (role_override or track_cfg.get("default_role") or "Software Engineer").strip()
    notice_days = int(sender.get("notice_period_days", 30) or 0)
    notice_label = "Immediate joiner" if notice_days <= 7 else f"{notice_days}-day notice period"
    years_num = int(sender.get("years", 1) or 0)
    years_phrase = "1+ year" if years_num == 1 else (f"{years_num}+ years" if years_num > 1 else "hands-on")
    years_short = "1+ yr" if years_num == 1 else (f"{years_num}+ yrs" if years_num > 1 else "hands-on")

    values = _SafeDict(
        first_name=first_name,
        full_name=full_name or first_name,
        company=company,
        position=position,
        role=role,
        job_id_line=f" (Job ID: {job_id.strip()})" if job_id and job_id.strip() else "",
        track_label=track_cfg.get("label", "Software Development"),
        skills=track_cfg.get("skills", ""),
        skills_short=track_cfg.get("skills_short", ""),
        highlight=track_cfg.get("highlight", ""),
        years=str(years_num or 1),
        years_phrase=years_phrase,
        years_short=years_short,
        my_title=sender.get("my_title", "Software Developer"),
        my_company=sender.get("my_company", ""),
        notice_label=notice_label,
    )

    body = (template.get("body") or "").strip()
    rendered = " ".join(body.format_map(values).split())
    rendered = re.sub(r"\.\.(?!\.)", ".", rendered)

    # If the same company has >5 connections and enters cycle 2+, vary greeting slightly for uniqueness
    if cycle_index >= 1:
        alt_greetings = ["Hi", "Hello", "Hey"]
        alt = alt_greetings[(cycle_index + len(first_name)) % len(alt_greetings)]
        rendered = re.sub(r"^(?:Hi|Hello|Hey)\b", alt, rendered, count=1)

    return rendered
