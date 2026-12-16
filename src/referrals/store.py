"""SQLite storage & CSV import/export for 5,000+ LinkedIn connections and referral outreach logs."""
import csv
import io
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from src.config import DATA_DIR
from src.referrals.classifier import (
    classify_persona,
    classify_track,
    extract_slug,
    normalize_company,
    normalize_linkedin_url,
)

DB_PATH = DATA_DIR / "applications.db"
REFERRAL_CSV_PATH = DATA_DIR / "referral_outreach.csv"
DIRECTORY_CSV_PATH = DATA_DIR / "company_connections_directory.csv"
COMPANIES_SUMMARY_CSV_PATH = DATA_DIR / "companies_summary.csv"

CONNECTIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS linkedin_connections (
    profile_url TEXT PRIMARY KEY,
    slug TEXT,
    first_name TEXT,
    last_name TEXT,
    full_name TEXT,
    company TEXT,
    company_norm TEXT,
    position TEXT,
    headline TEXT,
    email TEXT,
    connected_on TEXT,
    track TEXT DEFAULT 'auto',
    inferred_track TEXT DEFAULT 'software_dev',
    persona TEXT DEFAULT 'other',
    source TEXT DEFAULT 'csv_import',
    imported_at TEXT,
    updated_at TEXT
)
"""

REFERRAL_MESSAGES_SCHEMA = """
CREATE TABLE IF NOT EXISTS referral_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_url TEXT NOT NULL,
    full_name TEXT,
    company TEXT,
    company_norm TEXT,
    position TEXT,
    track TEXT,
    template_id TEXT,
    template_name TEXT,
    role_target TEXT,
    job_id TEXT,
    message_text TEXT,
    resume_filename TEXT,
    resume_attached INTEGER DEFAULT 0,
    status TEXT,
    error_detail TEXT,
    sent_at TEXT
)
"""


class ReferralStore:
    def __init__(self, db_path: Path = DB_PATH):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def _init_db(self):
        with self._connect() as conn:
            conn.execute(CONNECTIONS_SCHEMA)
            conn.execute(REFERRAL_MESSAGES_SCHEMA)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_conn_company ON linkedin_connections(company_norm)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_conn_track ON linkedin_connections(track, inferred_track)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_ref_msg_url ON referral_messages(profile_url, status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_ref_msg_comp ON referral_messages(company_norm, status)")
            conn.commit()

    # --- CSV & Bulk Import -------------------------------------------------

    def import_connections_csv(self, raw_data: bytes | str) -> dict[str, Any]:
        """Parse LinkedIn's official Connections.csv (handles 3-line preamble notes) or generic CSV."""
        if isinstance(raw_data, bytes):
            for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
                try:
                    text = raw_data.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            else:
                text = raw_data.decode("utf-8", errors="replace")
        else:
            text = raw_data.lstrip("\ufeff")

        lines = text.splitlines()
        # Locate actual CSV header row (LinkedIn Connections.csv often starts with 3 lines of Notes:)
        header_idx = 0
        for idx, line in enumerate(lines[:15]):
            low = line.lower()
            if ("first name" in low and ("company" in low or "url" in low or "position" in low)) or (
                "profile url" in low or ("name" in low and "url" in low)
            ):
                header_idx = idx
                break

        reader = csv.DictReader(io.StringIO("\n".join(lines[header_idx:])))
        if not reader.fieldnames:
            raise ValueError("Could not detect valid CSV headers (expected First Name, Last Name, URL, Company, Position).")

        col_map = { (c or "").strip().lower(): c for c in reader.fieldnames }

        def _pick(row: dict, *keys: str) -> str:
            for k in keys:
                orig = col_map.get(k)
                if orig and row.get(orig) is not None:
                    val = str(row[orig]).strip()
                    if val:
                        return val
            return ""

        batch = []
        skipped = 0
        for row in reader:
            url = normalize_linkedin_url(_pick(row, "url", "profile url", "linkedin url", "profile_url", "linkedin"))
            if not url or "/in/" not in url:
                skipped += 1
                continue

            first = _pick(row, "first name", "first_name", "firstname")
            last = _pick(row, "last name", "last_name", "lastname")
            full = _pick(row, "full name", "full_name", "name") or f"{first} {last}".strip()
            if not first and full:
                parts = full.split()
                first = parts[0]
                last = " ".join(parts[1:]) if len(parts) > 1 else ""
            if not full:
                full = extract_slug(url).replace("-", " ").title()

            company = _pick(row, "company", "organization", "current company")
            position = _pick(row, "position", "title", "role", "headline", "job title")
            email = _pick(row, "email address", "email")
            connected_on = _pick(row, "connected on", "connected_on", "date")

            batch.append({
                "profile_url": url,
                "first_name": first,
                "last_name": last,
                "full_name": full,
                "company": company,
                "position": position,
                "headline": position,
                "email": email,
                "connected_on": connected_on,
            })

        res = self.upsert_connections(batch, source="csv_import")
        res["skipped_rows"] = skipped
        return res

    def upsert_connections(self, rows: list[dict[str, Any]], source: str = "linkedin_sync") -> dict[str, int]:
        now = datetime.now().isoformat(timespec="seconds")
        inserted = 0
        updated = 0
        with self._connect() as conn:
            for r in rows:
                url = normalize_linkedin_url(r.get("profile_url") or r.get("url") or "")
                if not url:
                    continue
                slug = extract_slug(url)
                full_name = (r.get("full_name") or r.get("name") or "").strip()
                first_name = (r.get("first_name") or "").strip()
                last_name = (r.get("last_name") or "").strip()
                if not first_name and full_name:
                    parts = full_name.split()
                    first_name = parts[0]
                    last_name = last_name or " ".join(parts[1:])
                if not full_name:
                    full_name = f"{first_name} {last_name}".strip() or slug.replace("-", " ").title()

                company = (r.get("company") or "").strip()
                position = (r.get("position") or "").strip()
                headline = (r.get("headline") or position or "").strip()
                company_norm = normalize_company(company)
                inferred = classify_track(position or headline, company)
                persona = classify_persona(position or headline, company)
                email = (r.get("email") or "").strip()
                connected_on = (r.get("connected_on") or "").strip()

                existing = conn.execute(
                    "SELECT profile_url, full_name, first_name, last_name, track, company, position, headline FROM linkedin_connections WHERE profile_url=?",
                    (url,),
                ).fetchone()

                if existing:
                    # Preserve user's manual track override and avoid overwriting existing names/company/position with blanks or slug fallbacks
                    raw_full = (r.get("full_name") or r.get("name") or "").strip()
                    kept_full = raw_full or existing["full_name"] or full_name
                    kept_first = (r.get("first_name") or "").strip() or existing["first_name"] or (kept_full.split()[0] if kept_full else "")
                    kept_last = (r.get("last_name") or "").strip() or existing["last_name"] or (" ".join(kept_full.split()[1:]) if kept_full else "")
                    kept_company = company or existing["company"] or ""
                    kept_position = position or existing["position"] or ""
                    kept_headline = headline or existing["headline"] or ""
                    kept_comp_norm = normalize_company(kept_company)
                    kept_inferred = classify_track(kept_position or kept_headline, kept_company)
                    kept_persona = classify_persona(kept_position or kept_headline, kept_company)
                    conn.execute(
                        """
                        UPDATE linkedin_connections
                        SET slug=?, first_name=?, last_name=?, full_name=?,
                            company=?, company_norm=?, position=?, headline=?,
                            email=CASE WHEN ? != '' THEN ? ELSE email END,
                            connected_on=CASE WHEN ? != '' THEN ? ELSE connected_on END,
                            inferred_track=?, persona=?, updated_at=?
                        WHERE profile_url=?
                        """,
                        (
                            slug, kept_first, kept_last, kept_full,
                            kept_company, kept_comp_norm, kept_position, kept_headline,
                            email, email, connected_on, connected_on,
                            kept_inferred, kept_persona, now, url,
                        ),
                    )
                    updated += 1
                else:
                    track_val = r.get("track") if r.get("track") in ("auto", "software_dev", "cybersecurity") else "auto"
                    conn.execute(
                        """
                        INSERT INTO linkedin_connections (
                            profile_url, slug, first_name, last_name, full_name,
                            company, company_norm, position, headline, email, connected_on,
                            track, inferred_track, persona, source, imported_at, updated_at
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        """,
                        (
                            url, slug, first_name, last_name, full_name,
                            company, company_norm, position, headline, email, connected_on,
                            track_val, inferred, persona, source, now, now,
                        ),
                    )
                    inserted += 1
            conn.commit()
        return {"inserted": inserted, "updated": updated, "total_processed": inserted + updated}

    # --- Querying Connections & Companies ----------------------------------

    def list_connections(
        self,
        search: str = "",
        company: str = "",
        track: str = "all",
        persona: str = "all",
        contacted: str = "all",
        exclude_students: bool = True,
        page: int = 1,
        page_size: int = 100,
    ) -> dict[str, Any]:
        where = ["1=1"]
        params: list[Any] = []

        if exclude_students and persona != "student":
            where.append("c.persona != 'student'")

        if search:
            q = f"%{search.lower()}%"
            where.append("(LOWER(c.full_name) LIKE ? OR LOWER(c.company) LIKE ? OR LOWER(c.position) LIKE ? OR LOWER(c.headline) LIKE ?)")
            params.extend([q, q, q, q])

        if company:
            comp_norm = normalize_company(company)
            where.append("(c.company_norm = ? OR LOWER(c.company) LIKE ?)")
            params.extend([comp_norm, f"%{company.lower()}%"])

        if track in ("software_dev", "cybersecurity"):
            where.append("((c.track = ? ) OR (c.track = 'auto' AND c.inferred_track = ?))")
            params.extend([track, track])

        if persona in ("peer_engineer", "leader_manager", "recruiter_hr", "student", "other"):
            where.append("c.persona = ?")
            params.append(persona)

        sent_subq = "(SELECT MAX(sent_at) FROM referral_messages m WHERE m.profile_url = c.profile_url AND m.status = 'sent')"
        if contacted == "pending":
            where.append(f"{sent_subq} IS NULL")
        elif contacted == "sent":
            where.append(f"{sent_subq} IS NOT NULL")

        where_sql = " AND ".join(where)
        offset = max(0, (page - 1) * page_size)

        with self._connect() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM linkedin_connections c WHERE {where_sql}", params).fetchone()[0]
            rows = conn.execute(
                f"""
                SELECT c.*,
                    (SELECT m.status FROM referral_messages m WHERE m.profile_url = c.profile_url ORDER BY m.id DESC LIMIT 1) AS last_status,
                    (SELECT m.sent_at FROM referral_messages m WHERE m.profile_url = c.profile_url AND m.status = 'sent' ORDER BY m.id DESC LIMIT 1) AS last_sent_at,
                    (SELECT m.template_name FROM referral_messages m WHERE m.profile_url = c.profile_url AND m.status = 'sent' ORDER BY m.id DESC LIMIT 1) AS last_template
                FROM linkedin_connections c
                WHERE {where_sql}
                ORDER BY
                    CASE WHEN c.company != '' THEN 0 ELSE 1 END,
                    c.company ASC,
                    c.full_name ASC
                LIMIT ? OFFSET ?
                """,
                params + [page_size, offset],
            ).fetchall()

        items = []
        for r in rows:
            d = dict(r)
            d["effective_track"] = d["track"] if d["track"] in ("software_dev", "cybersecurity") else d["inferred_track"]
            items.append(d)

        return {"items": items, "total": total, "page": page, "page_size": page_size}

    def list_companies(self, search: str = "", limit: int = 200, exclude_students: bool = True) -> list[dict[str, Any]]:
        where = ["TRIM(COALESCE(c.company, '')) != ''"]
        params: list[Any] = []
        if exclude_students:
            where.append("c.persona != 'student'")
        if search:
            where.append("(LOWER(c.company) LIKE ? OR c.company_norm LIKE ?)")
            params.extend([f"%{search.lower()}%", f"%{search.lower()}%"])

        where_sql = " AND ".join(where)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    c.company_norm,
                    MAX(c.company) AS company,
                    COUNT(*) AS total_connections,
                    SUM(CASE WHEN (c.track='software_dev' OR (c.track='auto' AND c.inferred_track='software_dev')) THEN 1 ELSE 0 END) AS software_count,
                    SUM(CASE WHEN (c.track='cybersecurity' OR (c.track='auto' AND c.inferred_track='cybersecurity')) THEN 1 ELSE 0 END) AS cyber_count,
                    SUM(CASE WHEN EXISTS (
                        SELECT 1 FROM referral_messages m WHERE m.profile_url = c.profile_url AND m.status = 'sent'
                    ) THEN 1 ELSE 0 END) AS sent_count
                FROM linkedin_connections c
                WHERE {where_sql}
                GROUP BY c.company_norm
                ORDER BY total_connections DESC, company ASC
                LIMIT ?
                """,
                params + [limit],
            ).fetchall()

        result = []
        for r in rows:
            d = dict(r)
            d["remaining_count"] = max(0, (d["total_connections"] or 0) - (d["sent_count"] or 0))
            result.append(d)
        return result

    def get_connections_for_campaign(
        self,
        companies: list[str] | None = None,
        profile_urls: list[str] | None = None,
        track_filter: str = "all",
        persona_filter: str = "all",
        skip_contacted: bool = True,
        cooldown_days: int = 30,
        per_company: int = 10,
        limit: int = 25,
        spread_companies: bool = True,
        max_companies: int = 0,
    ) -> list[dict[str, Any]]:
        """Select connections for a campaign respecting per-company limits, cooldown deduplication,
        and round-robin distribution across different companies."""
        where = ["1=1"]
        params: list[Any] = []

        if profile_urls:
            norms = [normalize_linkedin_url(u) for u in profile_urls if u.strip()]
            if not norms:
                return []
            placeholders = ",".join("?" for _ in norms)
            where.append(f"c.profile_url IN ({placeholders})")
            params.extend(norms)
        elif companies:
            comp_norms = [normalize_company(c) for c in companies if c.strip()]
            if comp_norms:
                placeholders = ",".join("?" for _ in comp_norms)
                where.append(f"c.company_norm IN ({placeholders})")
                params.extend(comp_norms)
        else:
            # In automatic multi-company mode, only target connections whose company is known
            where.append("TRIM(COALESCE(c.company, '')) != ''")

        if not profile_urls:
            # Exclude students/interns/aspiring candidates from referral requests
            where.append("c.persona != 'student'")

        if track_filter in ("software_dev", "cybersecurity"):
            where.append("((c.track = ?) OR (c.track = 'auto' AND c.inferred_track = ?))")
            params.extend([track_filter, track_filter])

        if persona_filter in ("peer_engineer", "leader_manager", "recruiter_hr", "other"):
            where.append("c.persona = ?")
            params.append(persona_filter)

        where_sql = " AND ".join(where)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT c.* FROM linkedin_connections c
                WHERE {where_sql}
                ORDER BY
                    CASE WHEN c.company != '' THEN 0 ELSE 1 END,
                    CASE c.persona
                        WHEN 'peer_engineer' THEN 1
                        WHEN 'leader_manager' THEN 2
                        WHEN 'recruiter_hr' THEN 3
                        ELSE 4
                    END,
                    c.company ASC,
                    c.full_name ASC
                """,
                params,
            ).fetchall()

            # Check existing sent logs
            cutoff = (datetime.now() - timedelta(days=max(1, cooldown_days))).isoformat(timespec="seconds")
            sent_rows = conn.execute(
                "SELECT profile_url, company_norm, sent_at FROM referral_messages WHERE status = 'sent'"
            ).fetchall()

        recently_contacted = set()
        for sr in sent_rows:
            if sr["sent_at"] and sr["sent_at"] >= cutoff:
                recently_contacted.add(sr["profile_url"])

        if profile_urls:
            selected = []
            for r in rows:
                d = dict(r)
                if skip_contacted and d["profile_url"] in recently_contacted:
                    continue
                d["effective_track"] = d["track"] if d["track"] in ("software_dev", "cybersecurity") else d["inferred_track"]
                selected.append(d)
                if len(selected) >= limit:
                    break
            return selected

        # Group eligible candidates by company_norm (preserving persona order inside each company)
        buckets: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            d = dict(r)
            if skip_contacted and d["profile_url"] in recently_contacted:
                continue
            cn = d["company_norm"] or normalize_company(d.get("company") or "") or "__unknown__"
            d["effective_track"] = d["track"] if d["track"] in ("software_dev", "cybersecurity") else d["inferred_track"]
            bucket = buckets.setdefault(cn, [])
            if len(bucket) < per_company:
                bucket.append(d)

        bucket_keys = list(buckets.keys())
        if not companies:
            named = [k for k in bucket_keys if k != "__unknown__"]
            other = [k for k in bucket_keys if k == "__unknown__"]
            if max_companies and max_companies > 0:
                bucket_keys = (named + other)[:max_companies]
            elif named:
                # Prefer connections with known companies over blank-company profiles
                bucket_keys = named

        if not spread_companies:
            selected = []
            for k in bucket_keys:
                for d in buckets[k]:
                    selected.append(d)
                    if len(selected) >= limit:
                        return selected
            return selected

        # Round-robin across companies so multi-company campaigns cover all selected companies evenly
        selected = []
        idx = 0
        while len(selected) < limit:
            added_this_round = False
            for k in bucket_keys:
                if idx < len(buckets[k]):
                    selected.append(buckets[k][idx])
                    added_this_round = True
                    if len(selected) >= limit:
                        break
            if not added_this_round:
                break
            idx += 1
        return selected

    def update_track(self, track: str, profile_urls: list[str] | None = None, company: str = "") -> int:
        if track not in ("auto", "software_dev", "cybersecurity"):
            raise ValueError("Invalid track")
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            if profile_urls:
                norms = [normalize_linkedin_url(u) for u in profile_urls if u.strip()]
                if not norms:
                    return 0
                placeholders = ",".join("?" for _ in norms)
                cur = conn.execute(
                    f"UPDATE linkedin_connections SET track=?, updated_at=? WHERE profile_url IN ({placeholders})",
                    [track, now] + norms,
                )
            elif company:
                cn = normalize_company(company)
                cur = conn.execute(
                    "UPDATE linkedin_connections SET track=?, updated_at=? WHERE company_norm=?",
                    (track, now, cn),
                )
            else:
                return 0
            conn.commit()
            return cur.rowcount

    def delete_connections(self, profile_urls: list[str]) -> int:
        norms = [normalize_linkedin_url(u) for u in profile_urls if u.strip()]
        if not norms:
            return 0
        placeholders = ",".join("?" for _ in norms)
        with self._connect() as conn:
            cur = conn.execute(f"DELETE FROM linkedin_connections WHERE profile_url IN ({placeholders})", norms)
            conn.commit()
            return cur.rowcount

    # --- Outreach Logging & Rotation Telemetry -----------------------------

    def company_template_history(self, company_norm: str) -> list[str]:
        """Return ordered list of template_ids previously sent (or drafted) for this company."""
        if not company_norm:
            return []
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT template_id FROM referral_messages WHERE company_norm=? AND status IN ('sent', 'draft') ORDER BY id ASC",
                (company_norm,),
            ).fetchall()
        return [r["template_id"] for r in rows if r["template_id"]]

    def sent_today_count(self) -> int:
        today_prefix = datetime.now().strftime("%Y-%m-%d")
        with self._connect() as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM referral_messages WHERE status='sent' AND sent_at LIKE ?",
                (f"{today_prefix}%",),
            ).fetchone()[0]

    def log_message(
        self,
        profile_url: str,
        full_name: str,
        company: str,
        position: str,
        track: str,
        template_id: str,
        template_name: str,
        role_target: str,
        job_id: str,
        message_text: str,
        resume_filename: str,
        resume_attached: bool,
        status: str,
        error_detail: str = "",
    ):
        now = datetime.now().isoformat(timespec="seconds")
        url = normalize_linkedin_url(profile_url)
        comp_norm = normalize_company(company)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO referral_messages (
                    profile_url, full_name, company, company_norm, position, track,
                    template_id, template_name, role_target, job_id, message_text,
                    resume_filename, resume_attached, status, error_detail, sent_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    url, full_name, company, comp_norm, position, track,
                    template_id, template_name, role_target, job_id, message_text,
                    resume_filename, 1 if resume_attached else 0, status, error_detail, now,
                ),
            )
            conn.commit()
        self.export_csv()

    def export_csv(self, path: Path | None = None) -> int:
        target = Path(path) if path is not None else REFERRAL_CSV_PATH
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT sent_at, full_name, company, position, track, template_name,
                       role_target, job_id, resume_filename, resume_attached, status, profile_url, error_detail
                FROM referral_messages
                ORDER BY id DESC
                """
            ).fetchall()
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow([
                "sent_at", "full_name", "company", "position", "track", "template_name",
                "role_target", "job_id", "resume_filename", "resume_attached", "status",
                "profile_url", "error_detail",
            ])
            for r in rows:
                w.writerow(list(r))
        return len(rows)

    def get_logs(self, search: str = "", status: str = "all", track: str = "all", limit: int = 300) -> list[dict[str, Any]]:
        where = ["1=1"]
        params: list[Any] = []
        if search:
            q = f"%{search.lower()}%"
            where.append("(LOWER(full_name) LIKE ? OR LOWER(company) LIKE ? OR LOWER(template_name) LIKE ?)")
            params.extend([q, q, q])
        if status and status != "all":
            where.append("status = ?")
            params.append(status)
        if track in ("software_dev", "cybersecurity"):
            where.append("track = ?")
            params.append(track)

        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM referral_messages WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ?",
                params + [limit],
            ).fetchall()
        return [dict(r) for r in rows]

    def export_directory_csv(self, path: Path | None = None, exclude_students: bool = True) -> int:
        """Export company-wise working connections directory for manual referral outreach."""
        target = Path(path) if path is not None else DIRECTORY_CSV_PATH
        where = ["1=1"]
        if exclude_students:
            where.append("persona != 'student'")
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT company, full_name, position,
                       CASE WHEN track IN ('software_dev','cybersecurity') THEN track ELSE inferred_track END AS effective_track,
                       persona, profile_url, email, connected_on
                FROM linkedin_connections
                WHERE {' AND '.join(where)}
                ORDER BY CASE WHEN TRIM(COALESCE(company,'')) != '' THEN 0 ELSE 1 END, company ASC, full_name ASC
                """
            ).fetchall()
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow([
                "company", "full_name", "position", "effective_track",
                "persona", "profile_url", "email", "connected_on",
            ])
            for r in rows:
                w.writerow(list(r))
        return len(rows)

    def export_companies_summary_csv(self, path: Path | None = None, exclude_students: bool = True) -> int:
        """Export one row per company with working-professional counts (students excluded)."""
        target = Path(path) if path is not None else COMPANIES_SUMMARY_CSV_PATH
        companies = self.list_companies(limit=5000, exclude_students=exclude_students)
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["company", "total_working_connections", "software_dev_count", "cybersecurity_count", "already_messaged", "remaining"])
            for c in companies:
                w.writerow([
                    c["company"],
                    c["total_connections"],
                    c["software_count"],
                    c["cyber_count"],
                    c["sent_count"],
                    c["remaining_count"],
                ])
        return len(companies)

    def get_stats(self) -> dict[str, Any]:
        today_prefix = datetime.now().strftime("%Y-%m-%d")
        with self._connect() as conn:
            total_connections = conn.execute("SELECT COUNT(*) FROM linkedin_connections").fetchone()[0]
            student_connections = conn.execute(
                "SELECT COUNT(*) FROM linkedin_connections WHERE persona='student'"
            ).fetchone()[0]
            working_connections = total_connections - student_connections
            total_companies = conn.execute(
                "SELECT COUNT(DISTINCT company_norm) FROM linkedin_connections WHERE company_norm != '' AND persona != 'student'"
            ).fetchone()[0]
            sw_count = conn.execute(
                "SELECT COUNT(*) FROM linkedin_connections WHERE persona != 'student' AND (track='software_dev' OR (track='auto' AND inferred_track='software_dev'))"
            ).fetchone()[0]
            cy_count = conn.execute(
                "SELECT COUNT(*) FROM linkedin_connections WHERE persona != 'student' AND (track='cybersecurity' OR (track='auto' AND inferred_track='cybersecurity'))"
            ).fetchone()[0]
            sent_today = conn.execute(
                "SELECT COUNT(*) FROM referral_messages WHERE status='sent' AND sent_at LIKE ?",
                (f"{today_prefix}%",),
            ).fetchone()[0]
            total_sent = conn.execute("SELECT COUNT(*) FROM referral_messages WHERE status='sent'").fetchone()[0]
            companies_messaged = conn.execute(
                "SELECT COUNT(DISTINCT company_norm) FROM referral_messages WHERE status='sent' AND company_norm != ''"
            ).fetchone()[0]
        return {
            "total_connections": total_connections,
            "working_connections": working_connections,
            "student_connections": student_connections,
            "total_companies": total_companies,
            "software_connections": sw_count,
            "cybersecurity_connections": cy_count,
            "sent_today": sent_today,
            "total_sent": total_sent,
            "companies_messaged": companies_messaged,
        }
