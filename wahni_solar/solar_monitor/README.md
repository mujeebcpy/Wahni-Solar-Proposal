# Solar Monitor — Phase 1

Open the Solar Monitor workspace, then Solar API Account. Create a Deye account with region, app ID, app secret, email, **normal password**, and company ID. Save and use **Test Connection**, then **Fetch Stations & Devices**. Workers must be running; inventory is fetched on the long queue. Dashboard navigation reads saved records only.

Company details are fetched once when missing during the first successful connection/fetch. Failed discovery does not break authentication or repeat automatically. Use **Fetch / Update Company Details** to retry or update. Company names are Deye-only display labels; API calls use company/station IDs and tokens.

Access and refresh tokens are encrypted Password values, never returned by dashboard methods. Access tokens are reused until five minutes before expiry. Phase 1 renews through the documented login endpoint with saved credentials; refresh-token exchange is intentionally not assumed. Tokens and inventory are never polled; see *API usage and daily refresh* for the scheduled production and alert refresh. API secrets and the site's encryption key must be included in appropriate protected backup procedures.

Solar Monitor Settings controls cooldown (120 seconds), renewal margin (300 seconds), and app/region request rate (30/minute). The configured rate applies across account records sharing application credentials. HTTP 429/5xx requests use bounded backoff. Pending inventory jobs are reused for up to two hours before stale job recovery.

System Managers manage credentials and fetch. Assign Solar Monitor Viewer (shipped as a Role fixture) for read-only inventory/dashboard access. This role grants site-wide Solar Monitor inventory visibility; Project-specific permissions are a later phase. Solarman accounts can be saved disabled for future use; its integration and Project mapping are not implemented yet. Deye and Enphase production snapshots are available as described below.

## Enphase (Monitoring API v4)

Create an account with provider **Enphase** and enter the **Client ID**, **Client Secret** and **API Key** of the application from the Enphase developer portal (the numeric application ID is not used by the API). Save, then click **Authorize with Enphase**: open the Enphase sign-in, log in with the installer (or system owner) Enlighten account, approve access and paste the code shown on the Enphase page (pasting the whole address from the browser bar also works). The account is now connected; use **Fetch Stations & Devices** as for Deye.

- **Automatic callback (optional):** set Redirect URI to `https://<site>/api/method/wahni_solar.solar_monitor.api.enphase_callback` and register the same URI on the Enphase application. Authorize then returns to the account form without pasting a code.
- **Partner plan (recommended, our plan):** fill Enlighten Username/Password with the installer login. The server then gets and renews tokens with the password grant on its own, so **Test Connection** works without the browser step and an expired refresh token never needs re-authorization.
- Access tokens last one day and are renewed with the refresh token (valid one month). If the refresh token expires (e.g. the account was not used for a month) without Partner credentials, the connection shows an error asking to authorize again.
- Each request sends the OAuth bearer token and the API key (`key` header). Requests are paced per application by **Enphase Requests Per Minute** (Solar Monitor Settings, default 300, the Partner plan limit). Per-minute 429s are retried with backoff. A 429 for the monthly quota is reported instead of retried.
- API usage: see *API usage and daily refresh* below. Mind the plan's monthly quota (Partner: 10,000 free hits per application).
- Production: power from the summary's `current_power` (W), today from `energy_today` (Wh), lifetime from `energy_lifetime` (until yesterday) + today, this month from lifetime until yesterday minus the cached lifetime before the 1st (`summary_date` = the 1st, read once a month, free on the 1st) + today; the `energy_lifetime` daily series is the fallback when that baseline is unusable. Installed capacity comes from the summary's `size_w` and is filled on the first production update. Enphase gateways report every 15 minutes, so readings are flagged stale only after 30 minutes.
- Alerts use `/open_alarms`, which returns every currently open alarm, so open Enphase alerts not returned anymore are closed (no lookback window). Severity: FATAL/ERROR → Critical, WARNING → Warning, others → Notice. Alarm names come from `/systems/event_types`, cached for a week for all accounts. A normal alert check reads `/systems` (status of up to 100 systems per hit) and calls `/open_alarms` only for systems that are not *normal* or still have open alerts; the Sunday scheduled check sweeps every system.
- Station connection shows the Enlighten system status (e.g. System Normal, Envoy Not Reporting); only System Normal counts as online.

Tests (inside the existing container):

```sh
docker exec -w /home/frappe/frappe-bench erp bench --site <site> run-tests --module wahni_solar.solar_monitor.tests.test_service
docker exec -w /home/frappe/frappe-bench erp bench --site <site> run-tests --module wahni_solar.solar_monitor.tests.test_production
docker exec -w /home/frappe/frappe-bench erp bench --site <site> run-tests --module wahni_solar.solar_monitor.tests.test_alerts
docker exec -w /home/frappe/frappe-bench erp bench --site <site> run-tests --module wahni_solar.solar_monitor.tests.test_enphase
docker exec -w /home/frappe/frappe-bench erp bench --site <site> run-tests --module wahni_solar.solar_monitor.tests.test_deye
docker exec -w /home/frappe/frappe-bench erp bench --site <site> run-tests --module wahni_solar.solar_monitor.tests.test_providers
docker exec -w /home/frappe/frappe-bench erp bench --site <site> run-tests --module wahni_solar.solar_monitor.tests.test_usage
```

The workspace route is `/app/solar-monitor`; its Dashboard shortcut opens the separate custom Page at `/app/solar-monitor-dashboard`.

## Code layout and adding a provider

Provider code lives in connectors, one module per provider in `solar_monitor/providers/` (`deye.py`, `enphase.py`). The shared modules never name a provider (a test enforces this):

- `service.py`: errors, locks, request pacing, monthly hit budgets, token storage and renewal, inventory sync.
- `production.py`: saving, displaying and totalling production readings, and the production jobs.
- `alerts.py`: saving and closing Solar Alerts, and the alert-check jobs.
- `providers/__init__.py`: the registry that maps a provider to its connector, and the contract a connector implements.

Imports only point one way: connectors import the shared modules, and the shared modules reach a connector through the registry at run time. Provider-specific values (rate limit, monthly budget, production cooldown, stale time, the online status label and the fields naming the developer application) are constants on each connector.

To add a provider (for example Solarman):

1. Write `providers/<name>.py` implementing the contract in the `providers/__init__.py` docstring. Use `service.send` for HTTP, `service.pages` for page/size lists, `production.completed` for readings, and `alerts.save` / `alerts.close_missing` for alerts.
2. Add it to `CONNECTORS` in `providers/__init__.py`.
3. Add its credential fields to Solar API Account (with `depends_on` on the provider), and any new rate or budget fields to Solar Monitor Settings.
4. Enable it in the dashboard's provider check (`solar_monitor_dashboard.js`).
5. Add `tests/test_<name>.py`. `tests/test_providers.py` checks the contract for every registered connector.

## Production dashboard

API accounts are named by their Account Label. Station names are used for station record names; device names use `device type - station name`. Collisions get a numeric suffix (`Plant-1`). The identity key still uses account plus external identifier, so repeat imports update existing records.

Fetch inventory after a reset, then click **Update production** to queue all enabled stations of the selected provider or use a station row's **Update** button. Click a station name for saved production details and its devices. Station forms also provide **Update Production**.

Cards aggregate all present stations in the selected account/provider, independent of the table's pagination or search. Readings show coverage and stale counts; missing energy is not displayed as zero. Today/month rollover follows station timezone. Individual updates use a configurable cooldown (Deye 300 seconds, Enphase 900 seconds) and pending-job reuse. Deye workers read latest power from a shared `/station/list` (cached four minutes per account) and the current month's daily energy; lifetime is the cached lifetime before this month plus this month, rebuilt from annual readings since commissioning (or year 2000) once a month. No production requests happen on navigation.

All timestamps are stored and shown in the site time zone (System Settings → Time Zone, e.g. Asia/Kolkata for UTC+05:30). Station today/month rollover still follows each station's own time zone.

## Alerts

The dashboard shows open alerts first. **Check alerts** queues one long-queue job per enabled Deye account (or the selected account) that calls `/v1.0/station/alertList` for every present station, covering the last *Alert Lookback* days (Solar Monitor Settings, default 30, Deye maximum 180). Alerts are saved as Solar Alert records; the daily refresh also checks them. A failing station is reported on the account without discarding the stations that succeeded.

Severity comes from Deye's `impact` (0 none, 1 production, 2 safety, 3 production & safety) and `level` (0 notice, 1 warning, 2 failure):

- **Critical** (needs immediate installer attention): safety impact (2 or 3) or failure level (2).
- **Warning**: production impact (1) or warning level (1).
- **Notice**: everything else.

Open alerts are listed Critical first, then newest first. Open alerts inside the checked window that Deye no longer returns are closed.

## API usage and daily refresh

Every provider request is counted per developer application (Enphase client ID, Deye region + app ID) for the calendar month and shown on the account (**API hits this month**). OAuth token requests are not counted. Once an Enphase application reaches **Enphase Monthly Hit Budget** (Solar Monitor Settings, default 9,000 of the Partner plan's 10,000 free hits), further Enphase calls fail with a clear message until next month.

A scheduled job (`wahni_solar.solar_monitor.schedule.daily_refresh`, 19:00 system time) queues a production update for every present station of each enabled account and a triaged alert check (a full sweep on Sundays). Accounts that are disabled or over budget are skipped. Turn off *Auto Daily Refresh* in Solar Monitor Settings to stop the job; updates then happen only on demand.

| Enphase action (N stations) | Calls |
| --- | --- |
| Fetch stations & devices | 1 per 100 systems + 1 per **new** system (**Refresh all devices**: + 1 per system) |
| Production update | 1 per station (+1 on the month's first update when it is not the 1st) |
| Alert check | 1 per 100 systems + 1 per station that is not normal or has open alerts (Sunday: + 1 per station) |

Example: 90 stations with the daily refresh use about 90 × 30 (production) + 90 (monthly baselines) + 30 × (1 + problem stations) + 4 × 90 (Sunday sweeps) ≈ 3,500 hits a month, against about 8,200 before these optimizations. Enphase has no multi-system production endpoint (`/systems/summary` returns 404), so production stays one call per station.

Deye: a production update costs one `/station/history` call per station plus one shared `/station/list` call per 200 stations (yearly history once a month); alerts cost one call per station per page.
