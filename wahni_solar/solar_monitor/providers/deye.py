"""Server-only Deye Cloud developer API connector. Never expose provider response bodies in errors.

Tokens come from the login endpoint with the saved app secret, email, hashed password and company ID;
refresh-token exchange is intentionally not assumed. Every call is a JSON POST.
"""

import hashlib
from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import get_datetime

from wahni_solar.solar_monitor import alerts, production, service

BASE_URLS = {
	"India": "https://india-developer.deyecloud.com",
	"Europe": "https://eu1-developer.deyecloud.com",
	"Americas": "https://us1-developer.deyecloud.com",
}
APP_FIELDS = ("region", "app_id")
RATE_LIMIT = ("requests_per_minute", 30)
MONTHLY_BUDGET = None
PRODUCTION_COOLDOWN = ("production_refresh_cooldown", 300)
STALE_AFTER = 600
ONLINE_STATUS = "NORMAL"
IMPACT = {0: "No Impact", 1: "Production", 2: "Safety", 3: "Production & Safety"}
LEVEL = {0: "Notice", 1: "Warning", 2: "Failure"}


def app_identity(doc):
	return doc.region + ":" + doc.app_id


def validate_account(doc):
	for key in ("app_id", "email", "company_id"):
		if not doc.get(key):
			frappe.throw(_("Deye requires App ID, email and company ID."))
	if not str(doc.company_id).isdigit():
		frappe.throw(_("Deye Company ID must be numeric."))
	for key in ("app_secret", "password"):
		if not doc.get_password(key, raise_exception=False):
			frappe.throw(_("Deye requires an app secret and normal password."))


# Authentication and requests


def password_hash(password):
	return hashlib.sha256(password.encode("utf-8")).hexdigest()


def request(doc, path, body, token=None):
	response = service.send(
		doc,
		"POST",
		BASE_URLS[doc.region] + path,
		token=token,
		headers={"Content-Type": "application/json"},
		params={"appId": doc.app_id} if path.endswith("/token") else None,
		json=body,
	)
	data = service.json_body(response)
	if data.get("success") is not True:
		raise service.ProviderError(
			_("Provider rejected the request. Verify credentials, company membership and access permissions.")
		)
	return data


def renew_token(doc):
	data = request(
		doc,
		"/v1.0/account/token",
		{
			"appSecret": service.secret(doc, "app_secret"),
			"email": doc.email,
			"password": password_hash(service.secret(doc, "password")),
			"companyId": int(doc.company_id),
		},
	)
	return {
		"access_token": data.get("accessToken"),
		"refresh_token": data.get("refreshToken") or "",
		"expires_in": data.get("expiresIn"),
		"token_type": data.get("tokenType"),
		"scope": data.get("scope"),
		"uid": data.get("uid", ""),
	}


def company_details(name, manual=False):
	"""Company names are display labels only; API calls use company and station IDs."""
	with service.lock(
		"solar-monitor-company:" + name, 300, 15, _("Company details are already being fetched.")
	):
		doc = service.account_doc(name)
		if not manual and (doc.company_name or doc.company_lookup_attempted):
			return
		frappe.db.set_value(service.ACCOUNT, name, "company_lookup_attempted", 1)
		frappe.db.commit()
		try:
			data = service.authenticated(name, "/v1.0/account/info", {})
			organizations = data.get("orgInfoList")
			if not isinstance(organizations, list):
				raise service.ProviderError(_("Provider response is missing company memberships."))
			org = next(
				(x for x in organizations if str(x.get("companyId")) == str(int(doc.company_id))), None
			)
			if not org or not org.get("companyName"):
				raise service.ProviderError(_("No company name was returned for the configured Company ID."))
			frappe.db.set_value(
				service.ACCOUNT,
				name,
				{
					"company_name": org["companyName"],
					"company_details_fetched_at": service.now(),
					"company_lookup_error": "",
				},
			)
		except service.ProviderError as exc:
			frappe.db.set_value(service.ACCOUNT, name, "company_lookup_error", str(exc))
		frappe.db.commit()


# Inventory


def inventory(account, refresh_devices=False):
	"""Stations and their devices; Deye device lists are cheap, so every sync fetches them all."""
	stations = service.pages(account, "/v1.0/station/list", "stationList")
	devices = []
	for start in range(0, len(stations), 20):
		ids = [int(x["id"]) for x in stations[start : start + 20]]
		devices.extend(service.pages(account, "/v1.0/station/device", "deviceListItems", {"stationIds": ids}))
	return (
		[
			(
				row["id"],
				{
					"station_name": row.get("name"),
					"timezone": row.get("regionTimezone"),
					"capacity_kw": row.get("installedCapacity"),
					"connection_status": row.get("connectionStatus"),
					"location": row.get("locationAddress"),
					"operating_since": service.operating_date(row.get("startOperatingTime")),
				},
			)
			for row in stations
		],
		[(row["stationId"], row.get("deviceSn"), row.get("deviceType")) for row in devices],
		[],
	)


# Production


def energy(rows):
	values = [production.number(row.get("generationValue")) for row in rows]
	return sum(values) if values and all(x is not None for x in values) else None


def history(account, body):
	# History uses bounded date ranges, not the inventory page/size body fields.
	data = service.authenticated(account, "/v1.0/station/history", body)
	rows = data.get("stationDataItems")
	if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
		raise service.ProviderError(_("Provider returned invalid production history."))
	try:
		total = int(data["total"])
	except (KeyError, ValueError, TypeError):
		raise service.ProviderError(_("Provider history response is missing its total count.")) from None
	if total != len(rows):
		raise service.ProviderError(
			_("Provider returned incomplete production history. Saved readings were preserved.")
		)
	return rows


def station_list(account):
	"""Latest power and update time of every station of an account, keyed by station ID.

	One /station/list hit per 200 stations replaces a /station/latest hit per station; a short cache
	lets every production job of one account update reuse the same list.
	"""
	key = "solar-monitor-deye-stations:" + account
	cache = frappe.cache()
	rows = cache.get_value(key)
	if rows is None:
		with service.lock(key + ":lock", 120, 60):
			rows = cache.get_value(key)
			if rows is None:
				rows = {
					str(row.get("id")): {k: row.get(k) for k in ("generationPower", "lastUpdateTime")}
					for row in service.pages(account, "/v1.0/station/list", "stationList")
				}
				cache.set_value(key, rows, expires_in_sec=240)
	return rows


def latest(station):
	row = station_list(station.account).get(str(station.external_id))
	if row is None:
		# Not in the cached list (e.g. added since): ask for this station only.
		row = service.authenticated(
			station.account, "/v1.0/station/latest", {"stationId": int(station.external_id)}
		)
	return row


def snapshot(station):
	"""Usually one station-specific hit (this month's daily history). Lifetime energy is the cached
	lifetime before this month plus this month; the yearly history is read once per month."""
	today = production.local_date(station)
	first = today.replace(day=1)
	sid = int(station.external_id)
	current = latest(station)
	days = history(
		station.account,
		{"stationId": sid, "granularity": 2, "startAt": str(first), "endAt": str(today + timedelta(days=1))},
	)
	# Deye sample specifies endAt is excluded.
	daily_rows = [
		row
		for row in days
		if str(row.get("year")) == str(today.year)
		and str(row.get("month")) == str(today.month)
		and str(row.get("day")) == str(today.day)
	]
	month_rows = [
		row
		for row in days
		if str(row.get("year")) == str(today.year) and str(row.get("month")) == str(today.month)
	]
	month = energy(month_rows)
	baseline = None
	if str(station.get("lifetime_baseline_month") or "") == str(first):
		baseline = production.number(station.get("lifetime_before_month_kwh"))
	if baseline is None and month is not None:
		# Annual rows provide lifetime energy without polling devices or deriving it from power.
		start_year = get_datetime(station.operating_since).year if station.operating_since else 2000
		years = history(
			station.account,
			{"stationId": sid, "granularity": 4, "startAt": str(start_year), "endAt": str(today.year + 1)},
		)
		lifetime = energy(years)
		baseline = None if lifetime is None or lifetime < month else lifetime - month
	values = {
		"production_power_kw": production.number(current.get("generationPower")),
		"daily_production_kwh": energy(daily_rows),
		"monthly_production_kwh": month,
		"total_production_kwh": None if baseline is None or month is None else baseline + month,
	}
	if baseline is not None:
		values.update(lifetime_before_month_kwh=baseline, lifetime_baseline_month=first)
	# Deye power is in W; energy values are in kWh.
	if values["production_power_kw"] is not None:
		values["production_power_kw"] /= 1000
	return production.completed(values, today, current.get("lastUpdateTime"))


# Alerts


def severity(impact, level):
	"""Critical alerts need immediate installer attention: any safety impact or a failure."""
	if impact in (2, 3) or level == 2:
		return "Critical"
	if impact == 1 or level == 1:
		return "Warning"
	return "Notice"


def station_alerts(account, station_id, start, end):
	result = []
	for page in range(1, 1001):
		data = service.authenticated(
			account,
			"/v1.0/station/alertList",
			{
				"stationId": int(station_id),
				"startTimestamp": start,
				"endTimestamp": end,
				"page": page,
				"size": 200,
			},
		)
		items = data.get("stationAlertItems") or []
		if not isinstance(items, list) or any(not isinstance(x, dict) for x in items):
			raise service.ProviderError(_("Provider returned an invalid alert list."))
		result.extend(items)
		total = alerts.integer(data.get("total")) or 0
		if not items or len(result) >= total:
			return result
	raise service.ProviderError(_("Provider alert list exceeded the pagination safety limit."))


def alert_key(account, row):
	identity = (
		row.get("alertId") or f"{row.get('deviceSn')}:{row.get('alertCode')}:{row.get('alertStartTime')}"
	)
	return alerts.hashed(account, identity)


def alert_values(row):
	impact, level = alerts.integer(row.get("impact")), alerts.integer(row.get("level"))
	rank = severity(impact, level)
	return {
		"alert_id": str(row.get("alertId") or ""),
		"alert_name": str(row.get("alertName") or row.get("protocolName") or _("Unnamed alert"))[:140],
		"alert_code": str(row.get("alertCode") or ""),
		"protocol_name": str(row.get("protocolName") or ""),
		"device_sn": str(row.get("deviceSn") or ""),
		"device_type": str(row.get("deviceType") or ""),
		"impact": IMPACT.get(impact, ""),
		"level": LEVEL.get(level, ""),
		"severity": rank,
		"priority": alerts.PRIORITY[rank],
		"status": "Open" if alerts.integer(row.get("status")) == 1 else "Closed",
		"alert_start": alerts.site_datetime(row.get("alertStartTime")),
		"alert_end": alerts.site_datetime(row.get("alertEndTime")),
	}


def check_station(account, station, start, end):
	seen = service.now()
	for row in station_alerts(account, station.external_id, start, end):
		alerts.save(account, station.name, alert_key(account, row), alert_values(row), seen)
	# Open alerts inside the checked window that the provider no longer returns are gone.
	alerts.close_missing(station.name, seen, since=alerts.site_datetime(start))
