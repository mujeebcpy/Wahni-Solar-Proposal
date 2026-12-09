"""Shared provider plumbing: errors, locks, pacing, hit budgets, tokens and inventory sync.

Provider-specific calls live in the connectors of the providers package; this module looks them up
through the registry and never names a provider. Never expose provider response bodies in errors.
"""

import hashlib
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import frappe
import requests
from frappe import _
from frappe.query_builder.functions import Coalesce
from frappe.utils import get_datetime, now_datetime
from frappe.utils.password import get_decrypted_password, set_encrypted_password
from redis.exceptions import LockError

from wahni_solar.solar_monitor import providers

ACCOUNT = "Solar API Account"
PROVIDERS = providers.PROVIDERS


class ProviderError(frappe.ValidationError):
	pass


class ProviderHTTPError(ProviderError):
	def __init__(self, message, status):
		super().__init__(message)
		self.status = status


class InvalidToken(ProviderError):
	pass


class Busy(ProviderError):
	pass


def now():
	"""Current time in the site's System Settings time zone, used for all stored Datetime values."""
	return now_datetime()


def utcnow():
	"""Naive UTC, only for instants compared with provider timestamps or station time zones."""
	return datetime.now(timezone.utc).replace(tzinfo=None)


@contextmanager
def lock(key, timeout, blocking_timeout, message=None):
	"""Redis lock that reports a held lock as a user-friendly Busy error instead of LockError."""
	held = frappe.cache().lock(key, timeout=timeout, blocking_timeout=blocking_timeout)
	if not held.acquire():
		raise Busy(message or _("This action is already in progress. Please wait a moment and try again."))
	try:
		yield
	finally:
		try:
			held.release()
		except LockError:
			# Lock expired after its timeout; nothing left to release.
			pass


def setting(key, default):
	return int(frappe.db.get_single_value("Solar Monitor Settings", key) or default)


def bearer(token):
	token = token.strip()
	if token.lower().startswith("bearer "):
		token = token[7:].strip()
	if not token or token.lower() == "bearer":
		raise ProviderError(_("Provider returned an empty access token."))
	return "Bearer " + token


def token_expiry(value, started):
	try:
		seconds = int(value)
	except (ValueError, TypeError, OverflowError):
		raise ProviderError(_("Provider returned an invalid token expiry.")) from None
	if seconds <= 0:
		raise ProviderError(_("Provider returned an invalid token expiry."))
	try:
		return started + timedelta(seconds=seconds)
	except OverflowError:
		raise ProviderError(_("Provider returned an invalid token expiry.")) from None


def account_doc(name):
	doc = frappe.get_doc(ACCOUNT, name)
	if not doc.enabled or doc.provider not in PROVIDERS:
		raise ProviderError(_("This account is disabled or its provider is not implemented."))
	return doc


def secret(doc, field):
	return get_decrypted_password(ACCOUNT, doc.name, field)


def app_identity(doc):
	"""Provider quotas belong to the developer application, shared by accounts using the same app."""
	return providers.connector(doc.provider).app_identity(doc)


def month_period():
	return now().strftime("%Y-%m")


def _hits_key(doc, period):
	digest = hashlib.sha256(app_identity(doc).encode()).hexdigest()
	return frappe.cache().make_key(f"solar-monitor-hits:{period}:{digest}")


def month_hits(doc):
	"""Hits counted this calendar month for the account's application."""
	period = month_period()
	value = frappe.cache().get(_hits_key(doc, period))
	if value is None:
		# Redis was cleared: fall back to the counter saved on the account.
		return int(doc.month_hits or 0) if doc.month_hits_period == period else 0
	return int(value)


def monthly_budget(provider):
	"""The provider's monthly hit budget per application, or None when it has none."""
	if provider not in PROVIDERS:
		return None
	budget = providers.connector(provider).MONTHLY_BUDGET
	return setting(*budget) if budget else None


def check_budget(doc):
	budget = monthly_budget(doc.provider)
	if budget is None:
		return
	if month_hits(doc) >= budget:
		raise ProviderError(
			_(
				"This {0} application used its monthly budget of {1} API hits. Updates resume next month."
			).format(doc.provider, budget)
		)


def count_hit(doc):
	period = month_period()
	key = _hits_key(doc, period)
	cache = frappe.cache()
	cache.set(key, month_hits(doc), nx=True, ex=40 * 86400)
	value = cache.incr(key)
	Account = frappe.qb.DocType(ACCOUNT)
	same_app = Account.provider == doc.provider
	for field in providers.connector(doc.provider).APP_FIELDS:
		same_app &= getattr(Account, field) == doc.get(field)
	frappe.qb.update(Account).set(Account.month_hits, value).set(Account.month_hits_period, period).where(
		same_app
	).run()


def pace(doc, count=True):
	"""Wait for the application's request slot; `count` records a provider API hit against the budget."""
	if count:
		check_budget(doc)
	per_minute = setting(*providers.connector(doc.provider).RATE_LIMIT)
	interval = 60 / per_minute
	key = "solar-monitor-rate:" + hashlib.sha256(app_identity(doc).encode()).hexdigest()
	cache = frappe.cache()
	busy = _("Application request queue is busy. Please try again shortly.")
	with lock(key + ":lock", 20 + interval, 15 + 2 * interval, busy):
		delay = max(0, float(cache.get_value(key) or 0) - time.time())
		if delay > 10 + interval:
			raise ProviderError(busy)
		time.sleep(delay)
		cache.set_value(key, time.time() + interval, expires_in_sec=120 + int(interval))
	Account = frappe.qb.DocType(ACCOUNT)
	frappe.qb.update(Account).set(Account.request_count, Coalesce(Account.request_count, 0) + 1).where(
		Account.name == doc.name
	).run()
	if count:
		count_hit(doc)


def send(doc, method, url, token=None, headers=None, count=True, **kwargs):
	"""Paced HTTP request with bounded 429/5xx backoff. Returns the successful response.

	OAuth token requests pass count=False: they are not Monitoring API hits.
	"""
	for attempt in range(3):
		pace(doc, count)
		request_headers = dict(headers or {})
		if token:
			request_headers["Authorization"] = bearer(token)
		try:
			response = requests.request(
				method, url, headers=request_headers, timeout=(10, 30), allow_redirects=False, **kwargs
			)
		except requests.RequestException:
			raise ProviderError(_("Provider request failed or timed out.")) from None
		if response.status_code == 401 and token:
			raise InvalidToken(_("Provider rejected the access token."))
		if response.status_code == 429 and quota_period(response) == "month":
			raise ProviderError(_("Provider monthly request quota is exhausted. Try again next month."))
		if response.status_code == 429 or response.status_code >= 500:
			if attempt < 2:
				try:
					delay = float(response.headers.get("Retry-After", 2 ** (attempt + 1)))
				except ValueError:
					delay = 2 ** (attempt + 1)
				if delay > 30:
					raise ProviderError(_("Provider requested a longer retry delay. Try again later."))
				time.sleep(max(0, delay))
				continue
		if response.status_code == 403:
			raise ProviderHTTPError(
				_("Provider denied access (HTTP 403). The API plan may not include this data."), 403
			)
		if not 200 <= response.status_code < 300:
			raise ProviderHTTPError(
				_("Provider returned HTTP {0}.").format(response.status_code), response.status_code
			)
		return response
	raise ProviderError(_("Provider is temporarily unavailable or rate limited."))


def quota_period(response):
	try:
		data = response.json()
	except ValueError:
		return None
	return str(data.get("period") or "").lower() if isinstance(data, dict) else None


def json_body(response):
	try:
		data = response.json()
	except ValueError:
		raise ProviderError(_("Provider returned invalid JSON.")) from None
	if not isinstance(data, dict):
		raise ProviderError(_("Provider returned an unexpected response."))
	return data


def save_token(name, data, started):
	"""Validate and store a normalized token response; returns the access token."""
	token = data.get("access_token")
	if not isinstance(token, str):
		raise ProviderError(_("Provider response is missing the access token."))
	bearer(token)
	expiry = token_expiry(data.get("expires_in"), started)
	refresh = data.get("refresh_token") or ""
	if not isinstance(refresh, str):
		raise ProviderError(_("Provider returned an invalid refresh token."))
	set_encrypted_password(ACCOUNT, name, token, "access_token")
	set_encrypted_password(ACCOUNT, name, refresh, "refresh_token")
	frappe.db.set_value(
		ACCOUNT,
		name,
		{
			"expires_at": expiry,
			"token_type": data.get("token_type"),
			"scope": data.get("scope"),
			"provider_user_id": str(data.get("uid") or ""),
			"last_authentication": started,
			"connection_status": "Connected",
			"authentication_error": "",
		},
	)
	frappe.db.commit()
	return token


def token_lock(name):
	return lock(
		"solar-monitor-token:" + name, 240, 15, _("Authentication is already in progress. Try again shortly.")
	)


def ensure_token(name, rejected_token=None):
	with token_lock(name):
		doc = account_doc(name)
		token = get_decrypted_password(ACCOUNT, name, "access_token", raise_exception=False)
		valid = (
			token
			and doc.expires_at
			and get_datetime(doc.expires_at) > now() + timedelta(seconds=setting("token_renewal_margin", 300))
		)
		if valid and (rejected_token is None or token != rejected_token):
			return token
		started = now()
		data = providers.connector(doc.provider).renew_token(doc)
		return save_token(name, data, started)


def authenticated(name, path, body):
	"""Provider call with one token renewal on rejection; the connector decides how `body` is sent."""
	token = ensure_token(name)
	doc = account_doc(name)
	try:
		return providers.connector(doc.provider).request(doc, path, body, token)
	except InvalidToken:
		token = ensure_token(name, rejected_token=token)
		doc = account_doc(name)
		return providers.connector(doc.provider).request(doc, path, body, token)


def company_details(name, manual=False):
	"""Account details fetched after authentication, for providers that have them."""
	fetch = providers.optional(account_doc(name).provider, "company_details")
	if fetch:
		fetch(name, manual)


def pages(name, path, key, body=None):
	result = []
	for page in range(1, 10001):
		data = authenticated(name, path, {**(body or {}), "page": page, "size": 100})
		items = data.get(key)
		if not isinstance(items, list) or any(not isinstance(x, dict) for x in items):
			raise ProviderError(_("Provider inventory response has an invalid list."))
		result.extend(items)
		try:
			total = int(data["total"])
		except (KeyError, TypeError, ValueError):
			raise ProviderError(_("Provider inventory response is missing its total count.")) from None
		if len(result) >= total:
			return result
		if not items:
			raise ProviderError(_("Provider pagination ended before all records were returned."))
	raise ProviderError(_("Provider inventory exceeded the pagination safety limit."))


def inventory_key(account, external_id):
	return hashlib.sha256((account + "\0" + str(external_id)).encode()).hexdigest()


def upsert(doctype, account, external_id, values, seen):
	key = inventory_key(account, external_id)
	name = frappe.db.get_value(doctype, {"inventory_key": key}, "name")
	doc = frappe.get_doc(doctype, name) if name else frappe.new_doc(doctype)
	doc.update(
		dict(
			account=account,
			external_id=str(external_id),
			inventory_key=key,
			present=1,
			last_seen=seen,
			**values,
		)
	)
	doc.save(ignore_permissions=True)
	return doc.name


def sync_job(account, refresh_devices=False):
	try:
		with lock("solar-monitor-inventory:" + account, 7200, 1):
			_sync(account, refresh_devices)
	except Busy:
		# Another worker is already syncing this account; it will update the status.
		pass


def _sync(account, refresh_devices=False):
	try:
		doc = account_doc(account)
		frappe.db.set_value(ACCOUNT, account, "sync_status", "Running")
		frappe.db.commit()
		ensure_token(account)
		company_details(account)
		stations, devices, skipped = providers.connector(doc.provider).inventory(account, refresh_devices)
		seen = now()
		station_names = {}
		for external_id, values in stations:
			station_names[str(external_id)] = upsert("Solar Station", account, external_id, values, seen)
		# Devices of stations whose device list was not fetched this time stay as they are.
		kept = [station_names[str(x)] for x in skipped]
		for station_id, serial, device_type in devices:
			station = station_names.get(str(station_id))
			if not station or not serial:
				raise ProviderError(_("Provider returned a device with an unknown station or empty serial."))
			upsert("Solar Device", account, serial, {"station": station, "device_type": device_type}, seen)
		for dt in ("Solar Station", "Solar Device"):
			table = frappe.qb.DocType(dt)
			missing = (table.account == account) & (table.last_seen.isnull() | (table.last_seen < seen))
			if dt == "Solar Device" and kept:
				missing &= table.station.notin(kept)
			frappe.qb.update(table).set(table.present, 0).where(missing).run()
		frappe.db.set_value(
			ACCOUNT, account, {"sync_status": "Completed", "last_successful_sync": seen, "sync_error": ""}
		)
		frappe.db.commit()
	except Exception as exc:
		frappe.db.rollback()
		if not isinstance(exc, ProviderError):
			frappe.log_error(title=f"Solar Monitor inventory sync failed: {account}")
		message = (
			str(exc)
			if isinstance(exc, ProviderError)
			else _("Inventory synchronization failed. Check configuration and worker availability.")
		)
		frappe.db.set_value(ACCOUNT, account, {"sync_status": "Failed", "sync_error": message})
		frappe.db.commit()


def operating_date(value):
	if not value:
		return None
	try:
		return datetime.fromtimestamp(float(value), timezone.utc).date()
	except (ValueError, TypeError, OverflowError, OSError):
		return None
