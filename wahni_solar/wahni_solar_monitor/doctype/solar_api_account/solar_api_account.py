import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils.password import set_encrypted_password

from wahni_solar.solar_monitor import providers


class SolarAPIAccount(Document):
	def validate(self):
		if self.enabled and self.provider not in providers.PROVIDERS:
			frappe.throw(
				_("Only {0} can be enabled. Disable this account to save future provider credentials.").format(
					", ".join(providers.PROVIDERS)
				)
			)
		if self.enabled:
			providers.connector(self.provider).validate_account(self)
		old = self.get_doc_before_save()
		if old:
			changed = any(
				self.get(k) != old.get(k)
				for k in (
					"provider",
					"app_id",
					"email",
					"region",
					"company_id",
					"client_id",
					"enphase_username",
				)
			)
			changed = changed or any(
				self.get(k) and not self.is_dummy_password(self.get(k))
				for k in ("password", "app_secret", "client_secret", "enphase_password")
			)
			if changed:
				self.expires_at = None
				self.connection_status = "Not connected"
				for key in ("access_token", "refresh_token"):
					set_encrypted_password(self.doctype, self.name, "", key)
			if any(self.get(k) != old.get(k) for k in ("provider", "email", "region", "company_id")):
				self.company_name = None
				self.company_details_fetched_at = None
				self.company_lookup_attempted = 0
				self.company_lookup_error = None
