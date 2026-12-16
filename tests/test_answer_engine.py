import unittest

from src.core.answer_engine import AnswerEngine
from src.core.memory import AnswerMemory
from src.core.models import Field, Job, JobDetail
from src.sites.naukri import NaukriAdapter


class TestAnswerEngineRegression(unittest.TestCase):
    def setUp(self):
        self.profile = {
            "personal": {
                "full_name": "Test Candidate",
                "email": "candidate@example.com",
                "phone": "9999999999",
                "current_city": "Bengaluru",
                "github_url": "https://github.com/candidate",
                "linkedin_url": "https://www.linkedin.com/in/candidate/",
            },
            "experience": {
                "total_years": 2,
                "skill_years": 2,
                "unknown_skill_years": 0,
                "notice_period_days": 30,
                "current_company": "Example Tech Corp",
            },
            "skills": ["Cybersecurity", "Python", "Go", "Network Security", "DLP", "AWS"],
            "answers": {},
        }
        self.engine = AnswerEngine(self.profile, "Cybersecurity Software Developer OT/ICS Security DLP", llm=None)
        self.detail = JobDetail(
            job=Job(
                site="naukri",
                id="test1",
                url="https://www.naukri.com/job-listings-test",
                title="Application Security Engineer",
                company="Thyrocare",
            ),
            description="Application Security, OWASP, Cloud Infrastructure",
        )

    def test_mobile_security_experience_never_returns_phone_number(self):
        f = Field("How many years of experience do you have in Mobile Application Security?", "text", required=True)
        ans = self.engine.resolve(f, self.detail, use_llm=False)
        self.assertIsNotNone(ans)
        self.assertNotEqual(ans.value, "9999999999")
        self.assertIn(ans.value, ("0", "1", "2"))

    def test_email_and_cloud_experience_never_return_contact_fields(self):
        f_email = Field("How many years of experience do you have in Email Security?", "text", required=True)
        ans_email = self.engine.resolve(f_email, self.detail, use_llm=False)
        self.assertIsNotNone(ans_email)
        self.assertNotEqual(ans_email.value, "candidate@example.com")

        f_city = Field("How many years of experience do you have in Smart City Infrastructure?", "text", required=True)
        ans_city = self.engine.resolve(f_city, self.detail, use_llm=False)
        self.assertIsNotNone(ans_city)
        self.assertNotEqual(ans_city.value, "Bengaluru")

    def test_actual_phone_and_mobile_number_fields_still_return_phone(self):
        for q in ("Mobile", "Phone number", "What is your mobile number?", "Please enter your email address"):
            ans = self.engine.resolve(Field(q, "text", required=True), self.detail, use_llm=False)
            self.assertIsNotNone(ans, f"Failed to resolve {q}")
            if "email" in q.lower():
                self.assertEqual(ans.value, "candidate@example.com")
            else:
                self.assertEqual(ans.value, "9999999999")

    def test_experience_capped_at_2_and_secondary_skills_at_1(self):
        # Secondary skill AWS -> 1 yr, Core skill Python -> 2 yrs
        ans_aws = self.engine.resolve(
            Field("How many years of experience do you have in AWS?", "text", required=True),
            self.detail,
            use_llm=False,
        )
        self.assertIsNotNone(ans_aws)
        self.assertEqual(ans_aws.value, "1")

        ans_py = self.engine.resolve(
            Field("How many years of experience do you have in Python?", "text", required=True),
            self.detail,
            use_llm=False,
        )
        self.assertIsNotNone(ans_py)
        self.assertEqual(ans_py.value, "2")

        # Corrupted question-as-answer memory must never be saved or returned, and 3+ yrs is clamped to 2
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as td:
            mem = AnswerMemory(Path(td) / "mem.json")
            mem.add("Do you have 3+ years experience in incident response?", "Do you have 3+ years experience in incident response?")
            self.assertEqual(len(mem.entries), 0)
            mem.add("How many years of experience do you have in Incident Response?", "3")
            self.engine.memory = mem
            ans_ir = self.engine.resolve(
                Field("How many years of experience do you have in Incident Response?", "text", required=True),
                self.detail,
                use_llm=False,
            )
            self.assertIsNotNone(ans_ir)
            self.assertEqual(ans_ir.value, "2")

    def test_sensitive_profile_fields_override_stale_memory(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as td:
            mem = AnswerMemory(Path(td) / "mem.json")
            mem.entries.extend([
                __import__("src.core.memory", fromlist=["Entry"]).Entry(
                    "Female", "I identify my gender as:", "radio",
                    ["I identify my gender as:"], "user", 10, ""
                ),
                __import__("src.core.memory", fromlist=["Entry"]).Entry(
                    "Notice Period in days", "0", "text", [], "user", 10, ""
                ),
                __import__("src.core.memory", fromlist=["Entry"]).Entry(
                    "What is your ECTC?", "400000", "text", [], "user", 10, ""
                ),
                __import__("src.core.memory", fromlist=["Entry"]).Entry(
                    "Would you require visa sponsorship?", "India", "radio",
                    ["Yes", "No"], "user", 10, ""
                ),
            ])
            self.engine.memory = mem

            gender = self.engine.resolve(
                Field("I identify my gender as:", "radio",
                      required=True, options=["Male", "Female", "Transgender"]),
                self.detail,
                use_llm=False,
            )
            self.assertEqual(gender.value, "Male")

            notice = self.engine.resolve(
                Field("What is your Notice Period? (In Days)", "text", required=True),
                self.detail,
                use_llm=False,
            )
            self.assertEqual(notice.value, "30")

            expected_ctc = self.engine.resolve(
                Field("What is your expected CTC in LPA?", "text", required=True),
                self.detail,
                use_llm=False,
            )
            self.assertEqual(expected_ctc.value, "8")

            sponsorship = self.engine.resolve(
                Field("Would you require visa sponsorship?", "radio",
                      required=True, options=["Yes", "No"]),
                self.detail,
                use_llm=False,
            )
            self.assertEqual(sponsorship.value, "No")


class _FakeLocator:
    def __init__(self, cnt: int = 0):
        self._cnt = cnt

    @property
    def first(self):
        return self

    def filter(self, **_kwargs):
        return self

    def count(self) -> int:
        return self._cnt


class _FakePage:
    def __init__(self, url: str, body_text: str):
        self.url = url
        self._body = body_text

    def get_by_text(self, pattern):
        return _FakeLocator(1 if pattern.search(self._body) else 0)

    def locator(self, _sel: str):
        return _FakeLocator(0)


class TestNaukriApplyDetection(unittest.TestCase):
    def test_incomplete_info_alert_never_counts_as_applied(self):
        adapter = NaukriAdapter.__new__(NaukriAdapter)
        page = _FakePage(
            "https://www.naukri.com/myapply/saveApply",
            "Oops! Your application was not accepted due to incomplete information. "
            "Please answer all mandatory questions when reapplying.",
        )
        self.assertFalse(adapter._applied(page))

    def test_success_confirmation_counts_as_applied(self):
        adapter = NaukriAdapter.__new__(NaukriAdapter)
        page = _FakePage(
            "https://www.naukri.com/myapply/saveApply",
            "You have successfully applied to Application Security Engineer",
        )
        self.assertTrue(adapter._applied(page))


if __name__ == "__main__":
    unittest.main()
