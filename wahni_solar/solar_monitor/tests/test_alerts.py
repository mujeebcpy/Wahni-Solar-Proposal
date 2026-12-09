from contextlib import nullcontext
from datetime import datetime
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase

from wahni_solar.solar_monitor import alerts as a


class TestAlerts(IntegrationTestCase):
	def test_provider_timestamps_accept_seconds_and_milliseconds(self):
		with patch.object(a, "get_system_timezone", return_value="Asia/Kolkata"):
			self.assertEqual(a.site_datetime(1767225600), datetime(2026, 1, 1, 5, 30))
			self.assertEqual(a.site_datetime(1767225600000), datetime(2026, 1, 1, 5, 30))
			for value in [None, "", "bad", 0, -5]:
				self.assertIsNone(a.site_datetime(value))

	def test_pending_alert_check_is_reused(self):
		doc = frappe._dict(alert_status="Running", alert_started_at=datetime(2026, 10, 6, 12))
		fake = MagicMock()
		with (
			patch.object(a, "frappe", fake),
			patch.object(a.service, "lock", return_value=nullcontext()),
			patch.object(a.service, "account_doc", return_value=doc),
			patch.object(a.service, "now", return_value=datetime(2026, 10, 6, 12, 5)),
		):
			self.assertEqual(a.enqueue("acc")["status"], "Running")
			fake.enqueue.assert_not_called()

	def test_one_failing_station_does_not_discard_others(self):
		from wahni_solar.solar_monitor.providers import deye

		stations = [frappe._dict(name="A", external_id="1"), frappe._dict(name="B", external_id="2")]
		with (
			patch.object(a.frappe, "db", new=MagicMock()) as db,
			patch.object(a.frappe, "get_all", return_value=stations),
			patch.object(a.service, "account_doc", return_value=frappe._dict(provider="Deye")),
			patch.object(a.service, "setting", return_value=30),
			patch.object(a.service, "now", return_value=datetime(2026, 10, 6, 12)),
			patch.object(deye, "check_station", side_effect=[a.service.ProviderError("down"), None]),
		):
			a._check("acc")
			final = db.set_value.call_args.args[2]
			self.assertEqual(final["alert_status"], "Completed")
			self.assertIn("A", final["alert_error"])

	def test_enphase_checks_triaged_stations_unless_full_sweep(self):
		from wahni_solar.solar_monitor.providers import enphase

		stations = [frappe._dict(name="A", external_id="1"), frappe._dict(name="B", external_id="2")]
		for full, expected in ((False, ["B"]), (True, ["A", "B"])):
			with (
				patch.object(a.frappe, "db", new=MagicMock()),
				patch.object(a.frappe, "get_all", return_value=stations),
				patch.object(a.service, "account_doc", return_value=frappe._dict(provider="Enphase")),
				patch.object(a.service, "setting", return_value=30),
				patch.object(a.service, "now", return_value=datetime(2026, 10, 6, 12)),
				patch.object(enphase, "triage", return_value=stations[1:]) as triage,
				patch.object(enphase, "check_station") as check,
			):
				a._check("acc", full=full)
			self.assertEqual([c.args[1].name for c in check.call_args_list], expected)
			self.assertEqual(triage.called, not full)
