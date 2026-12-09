"""Provider registry: the only place that maps a Solar API Account provider to its connector module.

Shared code (service, production, alerts) looks connectors up here and never names a provider, so
connectors can import the shared modules without an import cycle. Connectors are imported on first
use, not when this package loads.

Adding a provider: write a module in this package that implements the contract below, add it to
CONNECTORS, and add the provider to the Provider options of Solar API Account (and the dashboard).

Every connector defines:

	APP_FIELDS           Account fields naming the developer application. Accounts sharing them share
	                     the application's rate limit and monthly hit counter.
	RATE_LIMIT           (Solar Monitor Settings field, default) requests per minute per application.
	MONTHLY_BUDGET       (Solar Monitor Settings field, default) API hits per month per application, or
	                     None when the provider has no monthly quota worth enforcing.
	PRODUCTION_COOLDOWN  (Solar Monitor Settings field, default) seconds between manual production
	                     updates of one station.
	STALE_AFTER          Seconds after which a saved reading counts as stale.
	ONLINE_STATUS        The station connection status that counts as online.

	app_identity(doc)                      Stable text naming the application (see APP_FIELDS).
	validate_account(doc)                  Throw when an enabled account lacks required credentials.
	renew_token(doc)                       Get a new token: a dict with access_token, refresh_token,
	                                       expires_in, token_type, scope and uid (see service.save_token).
	request(doc, path, body, token)        One authenticated API call through service.send; returns the
	                                       response dict. A rejected token raises service.InvalidToken.
	inventory(account, refresh_devices)    ([(station_id, station values)], [(station_id, serial, device
	                                       type)], [station ids whose device list was not fetched]).
	snapshot(station)                      Production values for a Solar Station, built with
	                                       production.completed().
	check_station(account, station, start, end)
	                                       Save the station's alerts with alerts.save() and close those
	                                       that are gone with alerts.close_missing().

and optionally:

	company_details(name, manual=False)    Fetch account details after a successful connection.
	triage(account, stations)              The stations a routine (not full) alert check must visit.
"""

from importlib import import_module

import frappe
from frappe import _

CONNECTORS = {
	"Deye": "wahni_solar.solar_monitor.providers.deye",
	"Enphase": "wahni_solar.solar_monitor.providers.enphase",
}
PROVIDERS = tuple(CONNECTORS)


def connector(provider):
	"""The connector module of an implemented provider."""
	path = CONNECTORS.get(provider)
	if not path:
		raise frappe.ValidationError(_("Provider {0} is not implemented.").format(provider))
	return import_module(path)


def optional(provider, name):
	"""An optional connector function, or None when the provider does not need it."""
	return getattr(connector(provider), name, None)


def online_statuses():
	return tuple(connector(provider).ONLINE_STATUS for provider in PROVIDERS)
