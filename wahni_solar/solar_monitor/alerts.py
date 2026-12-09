"""Station alerts, fetched by user actions and the daily refresh. Each provider's connector reads its
alerts (see providers.check_station); this module saves them and runs the account-level check."""

import hashlib
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.utils import get_datetime, get_system_timezone

from wahni_solar.solar_monitor import providers, service

ALERT = "Solar Alert"
PRIORITY = {"Critical": 3, "Warning": 2, "Notice": 1}
FIELDS = [
	"name",
	"account",
	"station",
	"alert_name",
	"severity",
	"impact",
	"level",
	"alert_code",
	"protocol_name",
	"device_sn",
	"device_type",
	"alert_start",
]


def integer(value):
	try:
		return int(value)
	except (TypeError, ValueError):
		return None


def site_datetime(value):
	"""Provider epoch (seconds, or milliseconds) as a naive datetime in the site time zone."""
	seconds = integer(value)
	if not seconds or seconds < 0:
		return None
	if seconds > 10**11:
		seconds //= 1000
	try:
		instant = datetime.fromtimestamp(seconds, timezone.utc)
	except (OverflowError, OSError, ValueError):
		return None
	return instant.astimezone(ZoneInfo(get_system_timezone())).replace(tzinfo=None)


def hashed(account, identity):
	return hashlib.sha256((account + "\0" + str(identity)).encode()).hexdigest()


def save(account, station, key, values, seen):
	name = frappe.db.get_value(ALERT, {"alert_key": key}, "name")
	doc = frappe.get_doc(ALERT, name) if name else frappe.new_doc(ALERT)
	doc.update(dict(values, account=account, station=station, alert_key=key, last_seen=seen))
	doc.save(ignore_permissions=True)


def close_missing(station, seen, since=None):
	"""Close open alerts (optionally only those started since a window start) not returned in this check."""
	table = frappe.qb.DocType(ALERT)
	condition = (table.station == station) & (table.status == "Open") & (table.last_seen < seen)
	if since is not None:
		condition &= table.alert_start >= since
	frappe.qb.update(table).set(table.status, "Closed").where(condition).run()


def enqueue(account, full=False):
	"""Queue an alert check. Providers with triage check only stations needing it unless `full` (weekly sweep)."""
	with service.lock("solar-monitor-alerts-enqueue:" + account, 30, 5):
		doc = service.account_doc(account)
		elapsed = (
			(service.now() - get_datetime(doc.alert_started_at)).total_seconds()
			if doc.alert_started_at
			else 999999
		)
		if doc.alert_status in ("Queued", "Running") and elapsed < 7200:
			return {"status": doc.alert_status}
		cooldown = service.setting("refresh_cooldown", 120)
		if elapsed < cooldown:
			return {"status": "Cached", "retry_after": int(cooldown - elapsed) + 1}
		frappe.db.set_value(
			service.ACCOUNT,
			account,
			{"alert_status": "Queued", "alert_started_at": service.now(), "alert_error": ""},
		)
		frappe.enqueue(
			"wahni_solar.solar_monitor.alerts.alerts_job",
			queue="long",
			timeout=7200,
			account=account,
			full=full,
			enqueue_after_commit=True,
		)
		return {"status": "Queued"}


def alerts_job(account, full=False):
	try:
		with service.lock("solar-monitor-alerts:" + account, 7200, 1):
			_check(account, full)
	except service.Busy:
		# Another worker is already checking this account; it will update the status.
		pass


def _check(account, full=False):
	try:
		doc = service.account_doc(account)
		frappe.db.set_value(service.ACCOUNT, account, "alert_status", "Running")
		frappe.db.commit()
		checker = providers.connector(doc.provider).check_station
		end = int(time.time())
		start = end - service.setting("alert_lookback_days", 30) * 86400
		stations = frappe.get_all(
			"Solar Station", filters={"account": account, "present": 1}, fields=["name", "external_id"]
		)
		triage = providers.optional(doc.provider, "triage")
		if triage and not full:
			stations = triage(account, stations)
		failed = []
		for station in stations:
			try:
				checker(account, station, start, end)
				# Commit per station so one failing station does not discard the others.
				frappe.db.commit()
			except Exception as exc:
				frappe.db.rollback()
				if not isinstance(exc, service.ProviderError):
					frappe.log_error(title=f"Solar Monitor alert check failed: {station.name}")
				failed.append(station.name)
		if stations and len(failed) == len(stations):
			raise service.ProviderError(_("Alerts could not be fetched for any station."))
		frappe.db.set_value(
			service.ACCOUNT,
			account,
			{
				"alert_status": "Completed",
				"last_alert_sync": service.now(),
				"alert_error": _("Alerts could not be fetched for: {0}").format(", ".join(failed))
				if failed
				else "",
			},
		)
		frappe.db.commit()
	except Exception as exc:
		frappe.db.rollback()
		if not isinstance(exc, service.ProviderError):
			frappe.log_error(title=f"Solar Monitor alert check failed: {account}")
		message = (
			str(exc)
			if isinstance(exc, service.ProviderError)
			else _("Alert check failed. Check configuration and worker availability.")
		)
		frappe.db.set_value(service.ACCOUNT, account, {"alert_status": "Failed", "alert_error": message})
		frappe.db.commit()
