import json
import os
import tempfile
import unittest


class MenuSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        os.environ["BOT_SETTINGS_FILE"] = os.path.join(self.temp.name, "bot_settings.json")
        import menu_settings
        self.settings = menu_settings
        self.settings.SETTINGS_FILE = os.environ["BOT_SETTINGS_FILE"]

    def tearDown(self):
        self.temp.cleanup()

    def test_defaults_and_persistence(self):
        self.assertFalse(self.settings.is_visible("field_selection"))
        self.settings.set_visibility("field_selection", False)
        self.assertFalse(self.settings.is_visible("field_selection"))
        self.assertFalse(self.settings.is_visible("selection_plans"))
        # معرفی رشته‌ها is now a direct main-menu item, independent of the legacy parent.
        self.assertTrue(self.settings.is_visible("introduction_fields"))
        self.assertTrue(self.settings.is_visible("consultation_plans"))
        self.assertFalse(self.settings.load_settings()["menu_visibility"]["field_selection"])
        self.assertTrue(self.settings.is_visible("introduction_fields"))

    def test_child_state_survives_parent_toggle(self):
        self.settings.set_visibility("monthly_plan", False)
        self.settings.set_visibility("consultation_plans", False)
        self.settings.set_visibility("consultation_plans", True)
        self.assertFalse(self.settings.is_visible("monthly_plan"))
        self.settings.reset_visibility("monthly_plan")
        self.assertTrue(self.settings.is_visible("monthly_plan"))

    def test_support_url_can_be_set_and_cleared_from_panel(self):
        self.assertIsNone(self.settings.membership_override("support_url"))
        self.settings.set_membership_value("support_url", " https://t.me/support_user ")
        self.assertEqual(self.settings.membership_override("support_url"), "https://t.me/support_user")
        with self.assertRaises(ValueError):
            self.settings.set_membership_value("support_url", "t.me/support_user")
        with self.assertRaises(ValueError):
            self.settings.set_membership_value("support_url", "javascript:alert(1)")
        self.assertEqual(self.settings.membership_override("support_url"), "https://t.me/support_user")
        self.settings.set_membership_value("support_url", None)
        self.assertIsNone(self.settings.membership_override("support_url"))

    def test_malformed_file_does_not_crash_load(self):
        with open(self.settings.SETTINGS_FILE, "w", encoding="utf-8") as handle:
            handle.write("{broken")
        self.assertFalse(self.settings.is_visible("field_selection"))
        with open(self.settings.SETTINGS_FILE, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "{broken")

    def test_feature_flags_persist_and_default_off(self):
        self.assertFalse(self.settings.feature_enabled("free_analysis_enabled"))
        # آیتم ۱۸: فلگ خرید آزمون‌ساز حذف شده است (Backend وجود ندارد).
        self.assertNotIn("testmaker_purchase_enabled", self.settings.load_settings()["feature_flags"])
        self.settings.set_feature_flag("free_analysis_enabled", True)
        self.assertTrue(self.settings.feature_enabled("free_analysis_enabled"))
        self.settings.set_feature_flag("free_analysis_enabled", False)
        self.assertFalse(self.settings.feature_enabled("free_analysis_enabled"))

    def test_monthly_plan_tiers_are_independently_managed(self):
        self.assertTrue(self.settings.is_visible("monthly_start"))
        self.assertTrue(self.settings.is_visible("monthly_pitstop"))
        self.settings.set_visibility("monthly_pitstop", False)
        self.assertFalse(self.settings.is_visible("monthly_pitstop"))
        self.assertTrue(self.settings.is_visible("monthly_start"))

    def test_tool_buttons_are_independently_managed(self):
        self.assertTrue(self.settings.is_visible("rank_tool"))
        self.assertTrue(self.settings.is_visible("taraz_tool"))
        self.settings.set_visibility("rank_tool", False)
        self.assertFalse(self.settings.is_visible("rank_tool"))
        self.assertTrue(self.settings.is_visible("taraz_tool"))

    def test_consultation_parent_blocks_children_without_erasing_child_state(self):
        self.settings.set_visibility("psychology_session", False)
        self.settings.set_visibility("consultation_plans", False)
        self.assertFalse(self.settings.is_visible("monthly_plan"))
        self.assertFalse(self.settings.is_visible("psychology_session"))
        self.settings.set_visibility("consultation_plans", True)
        self.assertTrue(self.settings.is_visible("monthly_plan"))
        self.assertFalse(self.settings.is_visible("psychology_session"))

    def test_unknown_item_is_rejected(self):
        with self.assertRaises(ValueError):
            self.settings.set_visibility("not_a_real_button", False)


if __name__ == "__main__":
    unittest.main()
