import unittest

from src.core.matcher import Matcher
from src.core.models import Job, JobDetail
from src.runner import excluded_title, is_cyber_primary_resume, required_min_years, security_title_mismatch
from src.web.resume_parser import suggest_roles


class TestSeniorityAndExperienceFilters(unittest.TestCase):
    def test_senior_lead_staff_architect_titles_excluded_for_2yr_profile(self):
        blocked = [
            "Cloud Network Security Architect",
            "Senior Security Engineer",
            "Lead- DevOps Engineer",
            "Lead Software Engineer (Secrets Manager & AI Identity)",
            "Staff Site Reliability Engineer, Security- GCP",
            "Senior Cloud Security Architect",
            "Senior Application Security Engineer",
            "Principal Security Engineer",
            "Sr. Software Developer",
            "Engineering Manager - Security",
            "SDE-3 Backend",
        ]
        for title in blocked:
            self.assertTrue(excluded_title(title, max_exp=2), f"Expected blocked: {title}")

    def test_junior_associate_and_standard_titles_allowed(self):
        allowed = [
            "Information Technology Security Analyst",
            "Cybersecurity Analyst",
            "Security Engineer",
            "SOC Analyst",
            "Security Operations Analyst",
            "Software Engineer",
            "Backend Developer (Go / Python)",
            "Associate Security Engineer",
            "Junior Software Developer",
            "Member of Technical Staff",
        ]
        for title in allowed:
            self.assertFalse(excluded_title(title, max_exp=2), f"Expected allowed: {title}")

    def test_required_min_years_parsing(self):
        self.assertEqual(required_min_years("1-3 years of relevant experience"), 1)
        self.assertEqual(required_min_years("2+ years of hands-on experience in cybersecurity"), 2)
        self.assertEqual(required_min_years("3-5 years of experience in SIEM/SOC"), 3)
        self.assertEqual(required_min_years("Minimum 4 years of software engineering experience"), 4)
        self.assertEqual(required_min_years("Experience required: 5+ yrs"), 5)
        self.assertIsNone(required_min_years("Freshers or up to 2 years welcome, 5000+ employees globally"))

    def test_cyber_primary_resume_blocks_pure_dev_roles(self):
        resume_head = "Abhiraj Raushan\nCybersecurity Software Developer | OT/ICS Security | Data Loss Prevention (DLP)"
        self.assertTrue(is_cyber_primary_resume(resume_head))
        for bad in (
            "Full Stack Developer",
            "Python Full Stack Developer",
            "MEAN Stack Developer",
            ".Net FullStack Developer",
            "Node JS Developer",
            "Python Developer",
            "Product Engineer",
            "Software Consultant",
            "Software Engineer",
        ):
            self.assertTrue(security_title_mismatch(bad, "cybersecurity analyst", True), f"Expected domain mismatch: {bad}")
        for ok in (
            "Cybersecurity Analyst",
            "Security Engineer",
            "SOC Analyst",
            "Cyber Security Officer",
            "Software Engineer - C++, Linux, Python, Network Security",
            "DLP Engineer",
        ):
            self.assertFalse(security_title_mismatch(ok, "cybersecurity analyst", True), f"Expected allowed: {ok}")

    def test_suggest_roles_cyber_resume_excludes_fullstack(self):
        roles = suggest_roles(
            {"Cybersecurity", "SOC", "Incident Response", "Python", "Go", "React", "Node.js"},
            exp_years=2,
            text_head="Cybersecurity Software Developer | OT/ICS Security | Data Loss Prevention (DLP)",
        )
        self.assertTrue(roles)
        for r in roles:
            self.assertNotIn("full stack", r.lower())
            self.assertNotIn("python developer", r.lower())
            self.assertTrue(any(k in r.lower() for k in ("security", "soc", "cyber")), f"Non-security role: {r}")

    def test_matcher_small_skill_security_jds_not_capped_at_40(self):
        m = Matcher(
            {"skills": ["Cybersecurity", "SOC", "DLP", "Network Security"]},
            "Cybersecurity SOC Netskope DLP TCP/IP",
            llm=None,
        )
        d_two = JobDetail(
            job=Job(site="linkedin", id="1", url="u", title="SOC Analyst", company="Co"),
            description="Looking for SOC and Cybersecurity monitoring.",
        )
        score_two, _ = m.score(d_two)
        self.assertGreaterEqual(score_two, 80)

        d_one = JobDetail(
            job=Job(site="linkedin", id="2", url="u", title="DLP Engineer", company="Co"),
            description="Netskope DLP policy administration.",
        )
        score_one, _ = m.score(d_one)
        self.assertGreaterEqual(score_one, 65)

        d_half = JobDetail(
            job=Job(site="linkedin", id="3", url="u", title="Cloud Security Analyst", company="Co"),
            description="Requires Cybersecurity and Kubernetes.",
        )
        score_half, _ = m.score(d_half)
        self.assertLess(score_half, 60)


if __name__ == "__main__":
    unittest.main()
