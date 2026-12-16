"""Check-in / check-out for the session employee (HRMS Employee Checkin, normal permissions).

Mirrors the HRMS mobile app's check-in panel: HR Settings decide whether
check-in from the app is allowed and whether location is required, and the
Employee Checkin controller keeps shift, duplicate-log and shift-location
radius validation. This API only scopes logs to the session employee and
stamps the time on the server, so a wrong device clock cannot move a log.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt, now_datetime

from wahni_solar.field_portal.access import require_field_user
from wahni_solar.field_portal.utils import idempotent_insert

DOCTYPE = "Employee Checkin"
LOG_TYPES = ("IN", "OUT")
DEVICE_ID = "Wahni Field"
LOG_FIELDS = ["name", "log_type", "time", "latitude", "longitude", "shift", "device_id"]


def require_checkin_enabled():
    if "hrms" not in frappe.get_installed_apps():
        frappe.throw(_("Check-in needs the HRMS app to be installed."))
    return require_field_user()


def checkin_settings():
    settings = frappe.db.get_singles_dict("HR Settings", cast=True)
    return frappe._dict(
        enabled=bool(settings.allow_employee_checkin_from_mobile_app),
        location_required=bool(settings.allow_geolocation_tracking),
    )


def status_payload(employee):
    settings = checkin_settings()
    data = {**settings, "last": None, "next_log_type": "IN"}
    if not settings.enabled:
        return data
    last = frappe.get_list(
        DOCTYPE, filters={"employee": employee}, fields=LOG_FIELDS, order_by="time desc", limit_page_length=1
    )
    if last:
        data["last"] = last[0]
        data["next_log_type"] = "OUT" if last[0].log_type == "IN" else "IN"
    return data


def coordinate(value, limit):
    if value in (None, ""):
        return None
    number = flt(value)
    if abs(number) > limit:
        frappe.throw(_("Invalid location coordinates."))
    return number


@frappe.whitelist(methods=["GET"])
def get_checkin_status():
    return status_payload(require_checkin_enabled())


@frappe.whitelist(methods=["GET"])
def list_checkins(start=0, page_length=20):
    """The session employee's check-in history, newest first."""
    employee = require_checkin_enabled()
    return frappe.get_list(
        DOCTYPE, filters={"employee": employee}, fields=LOG_FIELDS, order_by="time desc",
        limit_start=max(0, cint(start)), limit_page_length=min(50, max(1, cint(page_length) or 20)),
    )


@frappe.whitelist(methods=["POST"])
def mark_checkin(log_type, latitude=None, longitude=None, client_token=None):
    employee = require_checkin_enabled()
    settings = checkin_settings()
    if not settings.enabled:
        frappe.throw(_("Check-in from the app is turned off in HR Settings."), frappe.PermissionError)
    if log_type not in LOG_TYPES:
        frappe.throw(_("Log type must be IN or OUT."))
    latitude, longitude = coordinate(latitude, 90), coordinate(longitude, 180)
    if settings.location_required and (latitude is None or longitude is None):
        frappe.throw(_("Your location is required to check in. Allow location access and try again."))

    def build():
        return frappe.get_doc({
            "doctype": DOCTYPE,
            "employee": employee,
            "log_type": log_type,
            "time": now_datetime(),
            "device_id": DEVICE_ID,
            "latitude": latitude if settings.location_required else None,
            "longitude": longitude if settings.location_required else None,
        })

    doc = idempotent_insert(client_token, build)
    return {"log": {field: doc.get(field) for field in LOG_FIELDS}, **status_payload(employee)}
