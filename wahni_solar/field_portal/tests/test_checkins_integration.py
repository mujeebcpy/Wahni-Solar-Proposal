"""Wahni Field check-in/out against installed HRMS; test records are rolled back.

bench --site <site> execute wahni_solar.field_portal.tests.test_checkins_integration.run
"""

import unittest

import frappe

from wahni_solar.field_portal import checkins
from wahni_solar.field_portal.tests.test_access_integration import TestFieldAccess


class TestFieldCheckins(TestFieldAccess):
    def setUp(self):
        super().setUp()
        if "hrms" not in frappe.get_installed_apps():
            self.skipTest("HRMS is not installed")
        self.settings(1, 0)

    def settings(self, enabled, location):
        frappe.db.set_single_value("HR Settings", {
            "allow_employee_checkin_from_mobile_app": enabled, "allow_geolocation_tracking": location,
        })

    def employee_user(self):
        user, employee = self.field_user()
        # HRMS scopes Employee-role users to their own records with this permission.
        frappe.get_doc({"doctype": "User Permission", "user": user, "allow": "Employee", "for_value": employee,
                        "apply_to_all_doctypes": 1}).insert(ignore_permissions=True)
        return user, employee

    def test_check_in_then_out_for_session_employee(self):
        user, employee = self.employee_user()
        frappe.set_user(user)
        status = checkins.get_checkin_status()
        self.assertTrue(status["enabled"])
        self.assertEqual(status["next_log_type"], "IN")

        status = checkins.mark_checkin("IN")
        log = frappe.get_doc("Employee Checkin", status["log"]["name"])
        self.assertEqual((log.employee, log.log_type, log.device_id), (employee, "IN", checkins.DEVICE_ID))
        self.assertEqual(status["next_log_type"], "OUT")

        frappe.db.set_value("Employee Checkin", log.name, "time", frappe.utils.add_to_date(log.time, minutes=-5))
        status = checkins.mark_checkin("OUT")
        self.assertEqual(status["next_log_type"], "IN")
        self.assertEqual(status["last"]["log_type"], "OUT")
        history = checkins.list_checkins()
        self.assertEqual([row.log_type for row in history], ["OUT", "IN"])
        self.assertEqual([row.log_type for row in checkins.list_checkins(start=1, page_length=1)], ["IN"])

    def test_retry_with_same_token_does_not_duplicate(self):
        user, _employee = self.employee_user()
        frappe.set_user(user)
        first = checkins.mark_checkin("IN", client_token=f"chk-{self.token}")
        second = checkins.mark_checkin("IN", client_token=f"chk-{self.token}")
        self.assertEqual(first["log"]["name"], second["log"]["name"])

    def test_location_required_when_tracking_enabled(self):
        user, _employee = self.employee_user()
        self.settings(1, 1)
        frappe.set_user(user)
        self.assertTrue(checkins.get_checkin_status()["location_required"])
        with self.assertRaises(frappe.ValidationError):
            checkins.mark_checkin("IN")
        with self.assertRaises(frappe.ValidationError):
            checkins.mark_checkin("IN", latitude=120, longitude=76)
        status = checkins.mark_checkin("IN", latitude="10.5276", longitude="76.2144")
        self.assertEqual((status["log"]["latitude"], status["log"]["longitude"]), (10.5276, 76.2144))

    def test_disabled_or_invalid(self):
        user, _employee = self.employee_user()
        frappe.set_user(user)
        with self.assertRaises(frappe.ValidationError):
            checkins.mark_checkin("LUNCH")
        frappe.set_user("Administrator")
        self.settings(0, 0)
        frappe.set_user(user)
        self.assertFalse(checkins.get_checkin_status()["enabled"])
        with self.assertRaises(frappe.PermissionError):
            checkins.mark_checkin("IN")

    def test_history_is_own_logs_only(self):
        user, _employee = self.employee_user()
        other_user, _other = self.employee_user()
        frappe.set_user(other_user)
        theirs = checkins.mark_checkin("IN")["log"]["name"]
        frappe.set_user(user)
        mine = checkins.mark_checkin("IN")["log"]["name"]
        names = [row.name for row in checkins.list_checkins()]
        self.assertEqual(names, [mine])
        self.assertNotIn(theirs, names)

    def test_requires_field_user(self):
        frappe.set_user(self.user("Employee").name)
        with self.assertRaises(frappe.PermissionError):
            checkins.get_checkin_status()
        with self.assertRaises(frappe.PermissionError):
            checkins.list_checkins()


def run():
    names = sorted(name for name in vars(TestFieldCheckins) if name.startswith("test_"))
    result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(TestFieldCheckins(name) for name in names))
    if not result.wasSuccessful():
        raise AssertionError("Field check-in integration checks failed")
    return {"passed": result.testsRun, "site": frappe.local.site, "test_records": "rolled back"}
