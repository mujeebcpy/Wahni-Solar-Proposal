"""The provider registry and the contract every connector must meet."""

import ast
import inspect
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from wahni_solar.solar_monitor import alerts, production, providers, service

REQUIRED_CONSTANTS = (
	"APP_FIELDS",
	"RATE_LIMIT",
	"MONTHLY_BUDGET",
	"PRODUCTION_COOLDOWN",
	"STALE_AFTER",
	"ONLINE_STATUS",
)
REQUIRED_FUNCTIONS = {
	"app_identity": 1,
	"validate_account": 1,
	"renew_token": 1,
	"request": 4,
	"inventory": 2,
	"snapshot": 1,
	"check_station": 4,
}


def account(**values):
	return frappe._dict(
		dict(name="acc", provider="Enphase", client_id="client", region="India", app_id="app"), **values
	)


class TestProviders(IntegrationTestCase):
	def test_every_connector_meets_the_contract(self):
		for provider in providers.PROVIDERS:
			connector = providers.connector(provider)
			for name in REQUIRED_CONSTANTS:
				self.assertTrue(hasattr(connector, name), f"{provider} is missing {name}")
			for name, arity in REQUIRED_FUNCTIONS.items():
				function = getattr(connector, name, None)
				self.assertTrue(callable(function), f"{provider} is missing {name}()")
				parameters = inspect.signature(function).parameters
				self.assertGreaterEqual(
					len(parameters), arity, f"{provider}.{name}() takes too few arguments"
				)
			self.assertIsInstance(connector.APP_FIELDS, tuple)
			for setting in (connector.RATE_LIMIT, connector.PRODUCTION_COOLDOWN, connector.MONTHLY_BUDGET):
				if setting is not None:
					self.assertEqual(len(setting), 2, f"{provider}: settings are (field, default) pairs")

	def test_unknown_provider_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			providers.connector("Solarman")
		self.assertIsNone(service.monthly_budget("Solarman"))
		self.assertEqual(production.stale_after("Solarman"), 600)

	def test_shared_modules_never_name_a_provider(self):
		"""Provider names belong in connectors; shared code only asks the registry."""
		for module in (service, alerts, production):
			names = {
				node.value
				for node in ast.walk(ast.parse(inspect.getsource(module)))
				if isinstance(node, ast.Constant) and isinstance(node.value, str)
			}
			self.assertFalse(names & set(providers.PROVIDERS), f"{module.__name__} names a provider")

	def test_provider_settings_keep_their_values(self):
		with patch.object(service, "setting", side_effect=lambda key, default: default):
			self.assertEqual(service.monthly_budget("Enphase"), 9000)
			self.assertIsNone(service.monthly_budget("Deye"))
			self.assertEqual(production.refresh_cooldown("Enphase"), 900)
			self.assertEqual(production.refresh_cooldown("Deye"), 300)
		self.assertEqual(production.stale_after("Enphase"), 1800)
		self.assertEqual(production.stale_after("Deye"), 600)
		self.assertEqual(set(providers.online_statuses()), {"NORMAL", "System Normal"})

	def test_application_identity_is_unchanged(self):
		"""Rate-limit and monthly hit keys hash this text; changing it would reset the counters."""
		self.assertEqual(service.app_identity(account()), "enphase:client")
		self.assertEqual(service.app_identity(account(provider="Deye")), "India:app")
