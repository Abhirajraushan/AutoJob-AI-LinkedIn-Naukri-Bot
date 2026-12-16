"""Unit and HTTP integration tests for the LinkedIn Referral Outreach Hub."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp.test_utils import AioHTTPTestCase

from src.referrals.classifier import (
    classify_persona,
    classify_track,
    normalize_company,
    normalize_linkedin_url,
)
from src.referrals.store import ReferralStore
from src.referrals.templates import (
    DEFAULT_TEMPLATES,
    load_referral_config,
    prepare_attachment_file,
    render_referral_message,
    resolve_track_resume,
    select_template_for_recipient,
)
from src.web.server import create_app


class TestClassifier(unittest.TestCase):
    def test_normalize_url(self):
        self.assertEqual(
            normalize_linkedin_url("http://linkedin.com/in/Priya-Sharma-123?utm_source=share"),
            "https://www.linkedin.com/in/Priya-Sharma-123/",
        )

    def test_normalize_company_buckets_variants(self):
        self.assertEqual(normalize_company("Microsoft Corporation"), "microsoft")
        self.assertEqual(normalize_company("Microsoft India Pvt. Ltd."), "microsoft")
        self.assertEqual(normalize_company("CrowdStrike, Inc."), "crowdstrike")

    def test_persona_and_track_classification(self):
        self.assertEqual(classify_persona("Senior Technical Recruiter"), "recruiter_hr")
        self.assertEqual(classify_persona("Engineering Manager - Platform"), "leader_manager")
        self.assertEqual(classify_persona("Software Development Engineer II"), "peer_engineer")
        self.assertEqual(classify_persona("B.Tech CSE (AI & ML) Student", "Chandigarh University"), "student")
        self.assertEqual(classify_persona("|| Final Year", "@MMMUT CSE’27"), "student")
        self.assertEqual(classify_persona("IIITT CSE 28", ""), "student")
        self.assertEqual(classify_persona("Associate Software Engineer", "Maersk"), "peer_engineer")

        self.assertEqual(classify_track("SOC Analyst", "Wipro"), "cybersecurity")
        self.assertEqual(classify_track("Technical Recruiter", "Palo Alto Networks"), "cybersecurity")
        self.assertEqual(classify_track("Senior Backend Engineer (Go/Java)", "Razorpay"), "software_dev")


class TestRotationAndStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.csv_out = Path(self.tmp.name) / "outreach.csv"
        self.p_csv = patch("src.referrals.store.REFERRAL_CSV_PATH", self.csv_out)
        self.p_csv.start()
        self.store = ReferralStore(db_path=self.db_path)

    def tearDown(self):
        self.p_csv.stop()
        self.tmp.cleanup()

    def test_linkedin_preamble_csv_import_and_10_person_rotation(self):
        # LinkedIn Connections.csv always begins with 3 preamble lines before headers
        rows = [
            "Notes:",
            '"When exporting your connections data, some fields may be omitted."',
            "",
            "First Name,Last Name,URL,Email Address,Company,Position,Connected On",
            "Aarav,Mehta,https://www.linkedin.com/in/aarav-mehta/,,Microsoft,Software Engineer,01 Jan 2025",
            "Neha,Verma,https://www.linkedin.com/in/neha-verma/,,Microsoft India Pvt Ltd,Engineering Manager,02 Jan 2025",
            "Riya,Kapoor,https://www.linkedin.com/in/riya-kapoor/,,Microsoft Corporation,Technical Recruiter,03 Jan 2025",
            "Kabir,Nair,https://www.linkedin.com/in/kabir-nair/,,Microsoft,Security Engineer - AppSec,04 Jan 2025",
            "Ananya,Das,https://www.linkedin.com/in/ananya-das/,,Microsoft,Cloud Software Developer,05 Jan 2025",
            "Vikram,Rao,https://www.linkedin.com/in/vikram-rao/,,Microsoft,Senior Software Engineer,06 Jan 2025",
            "Sneha,Joshi,https://www.linkedin.com/in/sneha-joshi/,,Microsoft,Staff Security Architect,07 Jan 2025",
            "Rohan,Sen,https://www.linkedin.com/in/rohan-sen/,,Microsoft,Talent Acquisition Partner,08 Jan 2025",
            "Isha,Gupta,https://www.linkedin.com/in/isha-gupta/,,Microsoft,Product Director,09 Jan 2025",
            "Dev,Patel,https://www.linkedin.com/in/dev-patel/,,Microsoft,Backend Developer,10 Jan 2025",
        ]
        res = self.store.import_connections_csv("\n".join(rows))
        self.assertEqual(res["inserted"], 10)

        companies = self.store.list_companies()
        self.assertEqual(len(companies), 1)
        self.assertEqual(companies[0]["company_norm"], "microsoft")
        self.assertEqual(companies[0]["total_connections"], 10)
        self.assertEqual(companies[0]["cyber_count"], 2)
        self.assertEqual(companies[0]["software_count"], 8)

        cfg = load_referral_config()
        candidates = self.store.get_connections_for_campaign(companies=["Microsoft"], per_company=10, limit=10)
        self.assertEqual(len(candidates), 10)

        used = []
        messages = []
        for c in candidates:
            tpl, cycle = select_template_for_recipient(DEFAULT_TEMPLATES, c["persona"], used)
            if used:
                self.assertNotEqual(tpl["id"], used[-1], "Same template repeated consecutively at same company!")
            used.append(tpl["id"])
            msg = render_referral_message(tpl, cfg, c, c["effective_track"], cycle_index=cycle)
            messages.append(msg)

        # All 5 templates used evenly (2x each across 10 people at Microsoft) & 1+ year phrased cleanly
        self.assertEqual(len(set(used)), 5)
        for tid in set(used):
            self.assertEqual(used.count(tid), 2)
        self.assertEqual(len(set(messages)), 10)
        for m in messages:
            self.assertIn("1+ year", m)
            self.assertNotIn("1+ years", m)

    def test_dual_resumes_exist_and_attachments_prepare(self):
        cfg = load_referral_config()
        sw = resolve_track_resume(cfg, "software_dev")
        cy = resolve_track_resume(cfg, "cybersecurity")
        self.assertTrue(sw["exists"], f"Missing SW resume: {sw['resume_path']}")
        self.assertTrue(cy["exists"], f"Missing Cyber resume: {cy['resume_path']}")
        self.assertTrue(sw["abs_path"].endswith("Resume_AbhirajRaushan.pdf"))
        self.assertTrue(cy["abs_path"].endswith("Resume_AbhirajRaushan.pdf"))

        sw_att = prepare_attachment_file(cfg, "software_dev")
        cy_att = prepare_attachment_file(cfg, "cybersecurity")
        self.assertIsNotNone(sw_att)
        self.assertIsNotNone(cy_att)
        self.assertTrue(sw_att.is_file())
        self.assertTrue(cy_att.is_file())
        self.assertEqual(sw_att.name, "resume_AbhirajRaushan.pdf")
        self.assertEqual(cy_att.name, "resume_AbhirajRaushan.pdf")
        self.assertNotEqual(sw_att, cy_att)
        self.assertGreater(sw_att.stat().st_size, 1000)
        self.assertGreater(cy_att.stat().st_size, 1000)

    def test_5000_connections_scale_and_cooldown_dedup(self):
        lines = ["First Name,Last Name,URL,Company,Position"]
        for i in range(5200):
            comp = f"Company_{i % 250}"
            pos = "Security Engineer" if i % 4 == 0 else "Software Engineer"
            lines.append(f"User{i},Test,https://www.linkedin.com/in/user-{i}/,{comp},{pos}")
        res = self.store.import_connections_csv("\n".join(lines))
        self.assertEqual(res["inserted"], 5200)

        stats = self.store.get_stats()
        self.assertEqual(stats["total_connections"], 5200)
        self.assertEqual(stats["total_companies"], 250)

        page1 = self.store.list_connections(page=1, page_size=50)
        self.assertEqual(page1["total"], 5200)
        self.assertEqual(len(page1["items"]), 50)

        # Verify cooldown skips already-sent user
        self.store.log_message(
            profile_url="https://www.linkedin.com/in/user-0/",
            full_name="User0 Test",
            company="Company_0",
            position="Security Engineer",
            track="cybersecurity",
            template_id="tpl_peer_tech",
            template_name="1. Peer Engineer Referral Ask",
            role_target="Security Engineer",
            job_id="",
            message_text="Hi User0...",
            resume_filename="Cyber.pdf",
            resume_attached=True,
            status="sent",
        )
        batch = self.store.get_connections_for_campaign(companies=["Company_0"], per_company=10, limit=30)
        urls = [b["profile_url"] for b in batch]
        self.assertNotIn("https://www.linkedin.com/in/user-0/", urls)
        self.assertEqual(len(batch), 10)

        # Verify round-robin across 5 different companies
        five_companies = ["Company_0", "Company_1", "Company_2", "Company_3", "Company_4"]
        spread_batch = self.store.get_connections_for_campaign(
            companies=five_companies, per_company=3, limit=10, spread_companies=True
        )
        self.assertEqual(len(spread_batch), 10)
        self.assertEqual(len({b["company_norm"] for b in spread_batch}), 5)

    def test_launcher_fallback_port_when_5000_stale(self):
        import run_referrals
        with patch.object(run_referrals, "_is_port_open", side_effect=lambda p: p == 5000), \
             patch.object(run_referrals, "_has_referral_hub", return_value=False):
            port, running = run_referrals._pick_port()
            self.assertEqual(port, 5050)
            self.assertFalse(running)


class TestReferralWebRoutes(AioHTTPTestCase):
    async def get_application(self):
        return create_app()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.temp_db = Path(self.tmp.name) / "web_test.db"
        self.temp_csv = Path(self.tmp.name) / "web_outreach.csv"
        temp_db = self.temp_db

        def fake_init(store_self, db_path=None):
            store_self.db_path = temp_db
            store_self.db_path.parent.mkdir(parents=True, exist_ok=True)
            store_self._init_db()

        self.p1 = patch("src.referrals.store.DB_PATH", self.temp_db)
        self.p2 = patch("src.referrals.store.REFERRAL_CSV_PATH", self.temp_csv)
        self.p3 = patch("src.referrals.routes.REFERRAL_CSV_PATH", self.temp_csv)
        self.temp_dir_csv = Path(self.tmp.name) / "dir_outreach.csv"
        self.temp_comp_csv = Path(self.tmp.name) / "comp_summary.csv"
        self.p3b = patch("src.referrals.routes.DIRECTORY_CSV_PATH", self.temp_dir_csv)
        self.p3c = patch("src.referrals.routes.COMPANIES_SUMMARY_CSV_PATH", self.temp_comp_csv)
        self.p4 = patch("src.referrals.store.ReferralStore.__init__", fake_init)
        self.p1.start()
        self.p2.start()
        self.p3.start()
        self.p3b.start()
        self.p3c.start()
        self.p4.start()
        super().setUp()

    def tearDown(self):
        super().tearDown()
        self.p4.stop()
        self.p3c.stop()
        self.p3b.stop()
        self.p3.stop()
        self.p2.stop()
        self.p1.stop()
        self.tmp.cleanup()

    async def test_pages_and_api_end_to_end(self):
        # 1. Existing root page and new standalone /referrals page both serve 200
        resp_root = await self.client.request("GET", "/")
        self.assertEqual(resp_root.status, 200)
        root_html = await resp_root.text()
        self.assertIn("/referrals", root_html)

        resp_ref = await self.client.request("GET", "/referrals")
        self.assertEqual(resp_ref.status, 200)
        ref_html = await resp_ref.text()
        self.assertIn("Referral Hub", ref_html)

        # 2. Import CSV with mixed Software, Cybersecurity & Student connections
        csv_body = (
            "First Name,Last Name,URL,Company,Position\n"
            "Aman,Kumar,https://www.linkedin.com/in/aman-kumar/,Google,Software Engineer\n"
            "Sara,Ali,https://www.linkedin.com/in/sara-ali/,Google,Security Engineer\n"
            "Karan,Gill,https://www.linkedin.com/in/karan-gill/,Google,Technical Recruiter\n"
            "Rohan,2028,https://www.linkedin.com/in/rohan-2028/,Chandigarh University,B.Tech CSE 2028 Student\n"
        )
        r_imp = await self.client.request("POST", "/api/referrals/connections/import-csv", json={"csv_text": csv_body})
        self.assertEqual(r_imp.status, 200)
        d_imp = await r_imp.json()
        self.assertTrue(d_imp["success"])
        self.assertEqual(d_imp["stats"]["total_connections"], 4)
        self.assertEqual(d_imp["stats"]["working_connections"], 3)
        self.assertEqual(d_imp["stats"]["student_connections"], 1)

        # Verify directory export & company summary export hide students by default
        r_dir_exp = await self.client.request("GET", "/api/referrals/connections/export?exclude_students=true")
        self.assertEqual(r_dir_exp.status, 200)
        dir_csv = await r_dir_exp.text()
        self.assertIn("Aman Kumar", dir_csv)
        self.assertNotIn("Rohan 2028", dir_csv)

        r_comp_exp = await self.client.request("GET", "/api/referrals/companies/export?exclude_students=true")
        self.assertEqual(r_comp_exp.status, 200)
        comp_csv = await r_comp_exp.text()
        self.assertIn("Google,3,2,1", comp_csv)
        self.assertNotIn("Chandigarh University", comp_csv)

        # 3. Preview batch plan -> verify dual tracks + rotated templates
        r_prev = await self.client.request(
            "POST",
            "/api/referrals/preview-batch",
            json={"companies": ["Google"], "track_mode": "auto", "per_company": 10, "limit": 10},
        )
        self.assertEqual(r_prev.status, 200)
        d_prev = await r_prev.json()
        self.assertEqual(d_prev["total"], 3)
        self.assertEqual(d_prev["distinct_companies"], 1)
        self.assertIn("Google", d_prev["companies_summary"])
        tracks = {it["full_name"]: it["track"] for it in d_prev["items"]}
        self.assertEqual(tracks["Aman Kumar"], "software_dev")
        self.assertEqual(tracks["Sara Ali"], "cybersecurity")
        tids = [it["template_id"] for it in d_prev["items"]]
        self.assertEqual(len(set(tids)), 3)

        # Approve-step endpoint responds cleanly when idle
        r_appr = await self.client.request(
            "POST",
            "/api/referrals/campaign/approve-step",
            json={"action": "send", "track": "cybersecurity", "lock_same_resume": True},
        )
        self.assertEqual(r_appr.status, 200)

        # Daily cap enforcement: when remaining_daily_cap == 0, live mode must reject
        with patch("src.referrals.store.ReferralStore.sent_today_count", return_value=25):
            r_cap = await self.client.request(
                "POST",
                "/api/referrals/campaign/start",
                json={"companies": ["Google"], "mode": "approval", "limit": 5},
            )
            self.assertEqual(r_cap.status, 400)
            d_cap = await r_cap.json()
            self.assertIn("Daily safety limit", d_cap["error"])

        # 4. Status & templates APIs
        r_st = await self.client.request("GET", "/api/referrals/status")
        self.assertEqual(r_st.status, 200)
        d_st = await r_st.json()
        self.assertTrue(d_st["resumes"]["software_dev"]["exists"])
        self.assertTrue(d_st["resumes"]["cybersecurity"]["exists"])

        # 5. Run dry-run campaign & verify ledger + CSV export
        import asyncio
        r_start = await self.client.request(
            "POST",
            "/api/referrals/campaign/start",
            json={"companies": ["Google"], "track_mode": "auto", "mode": "dry_run", "limit": 10},
        )
        self.assertEqual(r_start.status, 200)
        for _ in range(30):
            await asyncio.sleep(0.1)
            r_cur = await self.client.request("GET", "/api/referrals/status")
            d_cur = await r_cur.json()
            if d_cur["engine_status"] == "idle":
                break
        r_logs = await self.client.request("GET", "/api/referrals/logs")
        self.assertEqual(r_logs.status, 200)
        d_logs = await r_logs.json()
        self.assertEqual(len(d_logs["logs"]), 3)
        self.assertTrue(all(x["status"] == "dry_run" for x in d_logs["logs"]))

        r_exp = await self.client.request("GET", "/api/referrals/export")
        self.assertEqual(r_exp.status, 200)
        csv_out = await r_exp.text()
        self.assertIn("Aman Kumar", csv_out)
        self.assertIn("Sara Ali", csv_out)

    async def test_portal_sync_routes_run_off_event_loop(self):
        import threading
        event_loop_tid = threading.get_ident()
        seen = []

        def fake_worker(site, resume_path):
            seen.append((site, threading.get_ident(), resume_path.name))
            return True, f"Synced {resume_path.name} to {site}"

        with patch("src.web.server._sync_resume_to_portal_worker", side_effect=fake_worker):
            r_nk = await self.client.request("POST", "/api/naukri/sync_resume")
            self.assertEqual(r_nk.status, 200)
            d_nk = await r_nk.json()
            self.assertTrue(d_nk["success"])

            r_li = await self.client.request("POST", "/api/linkedin/sync_resume")
            self.assertEqual(r_li.status, 200)
            d_li = await r_li.json()
            self.assertTrue(d_li["success"])

        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0][0], "naukri")
        self.assertEqual(seen[1][0], "linkedin")
        self.assertNotEqual(seen[0][1], event_loop_tid)
        self.assertNotEqual(seen[1][1], event_loop_tid)


if __name__ == "__main__":
    unittest.main()
