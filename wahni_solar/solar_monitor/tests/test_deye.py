import hashlib
from datetime import date, datetime
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase

from wahni_solar.solar_monitor.providers import deye as d


class TestDeyeAccount(IntegrationTestCase):
	def test_hash_preserves_password(self):
		value = " pass  café "
		self.assertEqual(d.password_hash(value), hashlib.sha256(value.encode()).hexdigest())
		self.assertNotEqual(d.password_hash(value), d.password_hash(value.strip()))

	def test_company_skipped_when_saved_or_attempted(self):
		cache = MagicMock()
		for name, attempted in [("Saved", 0), ("", 1)]:
			doc = MagicMock(company_name=name, company_lookup_attempted=attempted)
			with (
				patch.object(d.frappe, "cache", return_value=cache),
				patch.object(d.service, "account_doc", return_value=doc),
				patch.object(d.service, "authenticated") as call,
			):
				d.company_details("a")
				call.assert_not_called()

	def test_manual_company_lookup_matches_id(self):
		cache = MagicMock()
		doc = MagicMock(company_name="Old", company_lookup_attempted=1, company_id="123")
		with (
			patch.object(d.frappe, "cache", return_value=cache),
			patch.object(d.frappe, "db", new=MagicMock()) as db,
			patch.object(d.service, "account_doc", return_value=doc),
			# now() reads the system time zone through the mocked database.
			patch.object(d.service, "now", return_value=datetime(2026, 1, 1)),
			patch.object(
				d.service,
				"authenticated",
				return_value={
					"orgInfoList": [
						{"companyId": 99, "companyName": "Other"},
						{"companyId": 123, "companyName": "Correct"},
					]
				},
			),
		):
			d.company_details("a", manual=True)
			self.assertEqual(db.set_value.call_args.args[2]["company_name"], "Correct")

	def test_failed_company_lookup_keeps_authentication(self):
		cache = MagicMock()
		doc = MagicMock(company_name="", company_lookup_attempted=0, company_id="123")
		with (
			patch.object(d.frappe, "cache", return_value=cache),
			patch.object(d.frappe, "db", new=MagicMock()) as db,
			patch.object(d.service, "account_doc", return_value=doc),
			patch.object(d.service, "authenticated", side_effect=d.service.ProviderError("Unavailable")),
		):
			d.company_details("a")
			self.assertEqual(db.set_value.call_args.args[2], "company_lookup_error")


class TestDeyeProduction(IntegrationTestCase):
	def test_energy_needs_every_reading(self):
		self.assertIsNone(d.energy([]))
		self.assertIsNone(d.energy([{"generationValue": None}]))
		self.assertEqual(d.energy([{"generationValue": 0}]), 0)

	def test_snapshot_uses_station_list_and_reads_years_once_a_month(self):
		station = frappe._dict(
			account="account", external_id="123", timezone="Asia/Kolkata", operating_since="2024-01-01"
		)
		days = [
			{"year": 2026, "month": 10, "day": 5, "generationValue": 10},
			{"year": 2026, "month": 10, "day": 6, "generationValue": 20},
		]
		years = [
			{"year": 2024, "generationValue": 100},
			{"year": 2025, "generationValue": 200},
			{"year": 2026, "generationValue": 30},
		]
		listed = {"123": {"generationPower": 2500, "lastUpdateTime": 123}}
		with (
			patch.object(d.production, "local_date", return_value=date(2026, 10, 6)),
			patch.object(d, "station_list", return_value=listed),
			patch.object(d.service, "authenticated") as single,
			patch.object(d, "history", side_effect=[days, years]) as history,
		):
			data = d.snapshot(station)
			single.assert_not_called()
			self.assertEqual(data["production_power_kw"], 2.5)
			self.assertEqual(data["daily_production_kwh"], 20)
			self.assertEqual(data["monthly_production_kwh"], 30)
			self.assertEqual(data["total_production_kwh"], 330)
			self.assertEqual(data["lifetime_before_month_kwh"], 300)
			self.assertEqual(data["lifetime_baseline_month"], date(2026, 10, 1))
			self.assertEqual(data["source_updated_at"], "123")
			self.assertEqual(history.call_args_list[0].args[1]["endAt"], "2026-10-07")
			self.assertEqual(history.call_args_list[1].args[1]["startAt"], "2024")

		# Later in the month the cached baseline replaces the yearly history call.
		station.update(lifetime_before_month_kwh=300, lifetime_baseline_month="2026-10-01")
		with (
			patch.object(d.production, "local_date", return_value=date(2026, 10, 6)),
			patch.object(d, "station_list", return_value=listed),
			patch.object(d, "history", return_value=days) as history,
		):
			data = d.snapshot(station)
			self.assertEqual(history.call_count, 1)
			self.assertEqual(data["total_production_kwh"], 330)

	def test_station_missing_from_list_uses_latest(self):
		station = frappe._dict(
			account="account",
			external_id="9",
			timezone="Asia/Kolkata",
			lifetime_before_month_kwh=5,
			lifetime_baseline_month="2026-10-01",
		)
		with (
			patch.object(d.production, "local_date", return_value=date(2026, 10, 6)),
			patch.object(d, "station_list", return_value={}),
			patch.object(d.service, "authenticated", return_value={"generationPower": 1000}) as single,
			patch.object(d, "history", return_value=[]),
		):
			data = d.snapshot(station)
		self.assertEqual(single.call_args.args[1], "/v1.0/station/latest")
		self.assertEqual(data["production_power_kw"], 1)

	def test_station_list_is_shared_between_stations(self):
		cache = MagicMock()
		cache.get_value.side_effect = [None, None, {"1": {}}]
		with (
			patch.object(d.frappe, "cache", return_value=cache),
			patch.object(d.service, "lock"),
			patch.object(d.service, "pages", return_value=[{"id": 1, "generationPower": 5}]) as pages,
		):
			self.assertEqual(d.station_list("acc"), {"1": {"generationPower": 5, "lastUpdateTime": None}})
			self.assertEqual(d.station_list("acc"), {"1": {}})
		self.assertEqual(pages.call_count, 1)
		self.assertEqual(cache.set_value.call_args.kwargs["expires_in_sec"], 240)

	def test_history_omits_inventory_pagination_and_rejects_truncation(self):
		body = {"stationId": 123, "granularity": 2, "startAt": "2026-10-01", "endAt": "2026-10-07"}
		with patch.object(
			d.service,
			"authenticated",
			return_value={"total": 1, "stationDataItems": [{"generationValue": 1}]},
		) as call:
			self.assertEqual(len(d.history("a", body)), 1)
			self.assertEqual(call.call_args.args[2], body)
			self.assertNotIn("size", call.call_args.args[2])
		with patch.object(d.service, "authenticated", return_value={"total": 2, "stationDataItems": []}):
			with self.assertRaises(d.service.ProviderError):
				d.history("a", body)


class TestDeyeAlerts(IntegrationTestCase):
	def test_severity_puts_safety_and_failures_first(self):
		self.assertEqual(d.severity(2, 1), "Critical")
		self.assertEqual(d.severity(3, 0), "Critical")
		self.assertEqual(d.severity(0, 2), "Critical")
		self.assertEqual(d.severity(1, 0), "Warning")
		self.assertEqual(d.severity(0, 1), "Warning")
		self.assertEqual(d.severity(0, 0), "Notice")
		self.assertEqual(d.severity(None, None), "Notice")

	def test_station_alerts_paginate_and_accept_empty_list(self):
		pages = [
			{"stationAlertItems": [{"alertId": "1"}], "total": 2},
			{"stationAlertItems": [{"alertId": "2"}], "total": 2},
		]
		with patch.object(d.service, "authenticated", side_effect=pages) as call:
			self.assertEqual(len(d.station_alerts("acc", "12", 1, 2)), 2)
			body = call.call_args.args[2]
			self.assertEqual((body["stationId"], body["page"], body["size"]), (12, 2, 200))
		with patch.object(d.service, "authenticated", return_value={"stationAlertItems": None, "total": 0}):
			self.assertEqual(d.station_alerts("acc", "12", 1, 2), [])
		with patch.object(d.service, "authenticated", return_value={"stationAlertItems": "bad", "total": 1}):
			with self.assertRaises(d.service.ProviderError):
				d.station_alerts("acc", "12", 1, 2)

	def test_alert_key_is_stable_without_provider_id(self):
		row = {"deviceSn": "SN1", "alertCode": "35", "alertStartTime": 100}
		self.assertEqual(d.alert_key("acc", row), d.alert_key("acc", dict(row)))
		self.assertNotEqual(d.alert_key("acc", row), d.alert_key("other", row))

	def test_check_station_saves_alerts_and_closes_missing_in_window(self):
		station = frappe._dict(name="Home", external_id="12")
		row = {"alertId": "7", "impact": 2, "level": 0, "status": 1, "alertName": "Grid fault"}
		with (
			patch.object(d.service, "now", return_value=datetime(2026, 10, 6, 12)),
			patch.object(d, "station_alerts", return_value=[row]),
			patch.object(d.alerts, "site_datetime", return_value=None),
			patch.object(d.alerts, "save") as save,
			patch.object(d.alerts, "close_missing") as close,
		):
			d.check_station("acc", station, 100, 200)
		values = save.call_args.args[3]
		self.assertEqual((values["severity"], values["priority"], values["status"]), ("Critical", 3, "Open"))
		self.assertEqual(save.call_args.args[2], d.alert_key("acc", row))
		close.assert_called_once_with("Home", datetime(2026, 10, 6, 12), since=None)
