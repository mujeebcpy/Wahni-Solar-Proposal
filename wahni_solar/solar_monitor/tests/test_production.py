from datetime import date, datetime
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase

from wahni_solar.solar_monitor import production as p


class TestProduction(IntegrationTestCase):
	def test_numeric_values_and_missing_readings(self):
		self.assertEqual(p.number("2.5"), 2.5)
		for x in [None, "", "NaN", "Infinity", True]:
			self.assertIsNone(p.number(x))

	def test_station_timezone_day_boundary(self):
		with patch.object(p.service, "utcnow", return_value=datetime(2026, 10, 6, 20)):
			self.assertEqual(p.local_date(frappe._dict(timezone="Asia/Kolkata")), date(2026, 10, 7))

	def test_enphase_production_cooldown_is_longer(self):
		with patch.object(p.service, "setting", side_effect=lambda key, default: default):
			self.assertEqual(p.refresh_cooldown("Enphase"), 900)
			self.assertEqual(p.refresh_cooldown("Deye"), 300)

	def test_previous_day_is_not_todays_production(self):
		row = frappe._dict(
			timezone="Asia/Kolkata",
			production_date="2026-09-30",
			has_power=1,
			has_daily=1,
			has_monthly=1,
			has_total=1,
			production_power_kw=2,
			daily_production_kwh=20,
			monthly_production_kwh=300,
			total_production_kwh=1000,
			last_production_fetch=None,
		)
		with patch.object(p, "local_date", return_value=date(2026, 10, 1)):
			result = p.display(row)
			self.assertIsNone(result.production_power_kw)
			self.assertIsNone(result.daily_production_kwh)
			self.assertIsNone(result.monthly_production_kwh)
			self.assertEqual(result.total_production_kwh, 1000)
			self.assertTrue(result.stale)

	def test_totals_include_all_readings_and_report_coverage(self):
		rows = [
			frappe._dict(
				capacity_kw=5,
				connection_status="NORMAL",
				stale=False,
				production_power_kw=1,
				daily_production_kwh=10,
				total_production_kwh=100,
			),
			frappe._dict(
				capacity_kw=3,
				connection_status="OFFLINE",
				stale=True,
				production_power_kw=None,
				daily_production_kwh=None,
				total_production_kwh=50,
			),
		]
		result = p.totals(rows)
		self.assertEqual(result["capacity_kw"], 8)
		self.assertEqual(result["daily_production_kwh"], 10)
		self.assertEqual(result["daily_production_kwh_coverage"], 1)
		self.assertEqual(result["total_production_kwh"], 150)
		self.assertEqual(result["stale_count"], 1)

	def test_recent_request_reuses_saved_readings(self):
		from contextlib import nullcontext
		from unittest.mock import MagicMock

		fake = MagicMock()
		fake.get_doc.return_value = frappe._dict(
			account="a",
			present=1,
			production_status="Completed",
			production_requested_at=datetime(2026, 10, 6, 12),
		)
		with (
			patch.object(p, "frappe", fake),
			patch.object(p.service, "account_doc", return_value=frappe._dict(provider="Deye")),
			patch.object(p.service, "lock", return_value=nullcontext()),
			patch.object(p.service, "now", return_value=datetime(2026, 10, 6, 12, 1)),
			patch.object(p.service, "setting", return_value=300),
		):
			result = p.enqueue("Station")
			self.assertEqual(result["status"], "Cached")
			fake.enqueue.assert_not_called()

	def test_pending_production_job_is_reused(self):
		from contextlib import nullcontext
		from unittest.mock import MagicMock

		fake = MagicMock()
		fake.get_doc.return_value = frappe._dict(
			account="a",
			present=1,
			production_status="Queued",
			production_requested_at=datetime(2026, 10, 6, 12),
		)
		with (
			patch.object(p, "frappe", fake),
			patch.object(p.service, "account_doc"),
			patch.object(p.service, "lock", return_value=nullcontext()),
			patch.object(p.service, "now", return_value=datetime(2026, 10, 6, 12, 1)),
		):
			self.assertEqual(p.enqueue("Station")["status"], "Queued")
			fake.enqueue.assert_not_called()
