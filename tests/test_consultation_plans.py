import unittest
from consultation_plans import (
    MONTHLY_PLANS, SESSION_PLANS, normalize_database, build_registration,
    extract_full_name
)


class ConsultationCatalogTests(unittest.TestCase):
    def test_monthly_prices(self):
        self.assertEqual(MONTHLY_PLANS["start"]["price"], 1_650_000)
        self.assertEqual(MONTHLY_PLANS["pitstop"]["price"], 2_450_000)
        self.assertEqual(MONTHLY_PLANS["pole_position"]["price"], 4_450_000)

    def test_session_prices_and_categories(self):
        self.assertEqual(SESSION_PLANS["psychology_session"]["price"], 690_000)
        self.assertEqual(SESSION_PLANS["analysis_session"]["price"], 690_000)

    def test_database_migration_preserves_legacy_rows(self):
        legacy = {"monthly_plan": [{"name": "old"}], "single_session": [{"id": 9}]}
        migrated = normalize_database(legacy)
        self.assertEqual(migrated["monthly_plan"], legacy["monthly_plan"])
        self.assertEqual(migrated["single_session"], legacy["single_session"])
        self.assertEqual(migrated["psychology_session"], [])
        self.assertEqual(migrated["analysis_session"], [])
        self.assertIn("free_analysis", migrated)

    def test_registration_metadata(self):
        row = build_registration(
            user_id=123, username="@student", name="Test Student",
            details="Name: Test Student", category="psychology_session",
            plan_name="تک‌جلسه روانشناسی تحصیلی", price=690_000
        )
        self.assertEqual(row["id"], 123)
        self.assertEqual(row["category"], "psychology_session")
        self.assertEqual(row["price_toman"], 690_000)
        self.assertEqual(row["status"], "pending_followup")
        self.assertTrue(row["registration_id"])
        self.assertTrue(row["created_at"])

    def test_name_extraction_formats(self):
        self.assertEqual(extract_full_name("نام و نام خانوادگی: علی رضایی\nمقطع: دوازدهم"), "علی رضایی")
        self.assertEqual(extract_full_name("نام و نام خانوادگی :\nعلی رضایی\nمقطع: دوازدهم"), "علی رضایی")

    def test_monthly_registration_uses_monthly_bucket(self):
        row = build_registration(
            user_id=321, username="@user", name="Student", details="نام: Student",
            category="monthly_plan", plan_name="استارت", price=1_650_000
        )
        self.assertEqual(row["category"], "monthly_plan")
        self.assertEqual(row["price_toman"], 1_650_000)

    def test_registration_ids_are_unique(self):
        kwargs = dict(user_id=5, username="", name="Student", details="details",
                      category="analysis_session", plan_name="analysis", price=690_000)
        first = build_registration(**kwargs)
        second = build_registration(**kwargs)
        self.assertNotEqual(first["registration_id"], second["registration_id"])

    def test_invalid_category_rejected(self):
        with self.assertRaises(ValueError):
            build_registration(user_id=1, username="", name="A", details="x",
                               category="unknown", plan_name="x", price=1)

    def test_missing_name_rejected(self):
        with self.assertRaises(ValueError):
            build_registration(user_id=1, username="", name=" ", details="x",
                               category="monthly_plan", plan_name="start", price=1)


if __name__ == "__main__":
    unittest.main()
