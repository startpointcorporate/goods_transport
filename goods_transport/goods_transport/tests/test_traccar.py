from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from goods_transport.goods_transport.services import traccar


class TestTraccar(TestCase):
	def test_provisioning_is_idempotent_and_tenant_scoped(self):
		driver = frappe._dict(name="DRV 1", full_name="Marie", employee="EMP-1", status="Active", traccar_device_id=None, traccar_unique_id=None)
		employee = frappe._dict(company="Client A", user_id="driver@example.com", status="Active")
		with (
			patch.object(traccar, "_driver_context", return_value=(driver, employee)),
			patch.object(traccar.frappe, "get_roles", return_value=["Fleet Driver"]),
			patch.object(traccar, "_request", return_value=[{"id": 42}]) as request,
			patch.object(traccar.frappe.db, "set_value") as set_value,
		):
			traccar.provision_driver(frappe._dict(name=driver.name))
		unique_id = f"Client-A-{traccar.hashlib.sha256(b'Client A').hexdigest()[:12]}:DRV-1"
		request.assert_called_once_with("GET", "/api/devices?" + traccar.urlencode({"uniqueId": unique_id}))
		set_value.assert_called_once_with("Driver", "DRV 1", {"traccar_device_id": "42", "traccar_unique_id": unique_id}, update_modified=False)

	def test_tenant_identifier_is_stable_and_collision_resistant(self):
		self.assertEqual(traccar._tenant_identifier("Client A"), traccar._tenant_identifier("Client A"))
		self.assertNotEqual(traccar._tenant_identifier("Client A"), traccar._tenant_identifier("Client-A"))

	def test_provisioning_preserves_existing_identifier(self):
		driver = frappe._dict(name="DRV 1", full_name="Marie", employee="EMP-1", status="Active", traccar_device_id="42", traccar_unique_id="Client-A:DRV-1")
		employee = frappe._dict(company="Client A", user_id="driver@example.com", status="Active")
		with (
			patch.object(traccar, "_driver_context", return_value=(driver, employee)),
			patch.object(traccar.frappe, "get_roles", return_value=["Fleet Driver"]),
			patch.object(traccar, "_request", return_value=[{"id": 42}]) as request,
			patch.object(traccar.frappe.db, "set_value") as set_value,
		):
			traccar.provision_driver(frappe._dict(name=driver.name))
		request.assert_called_once_with("GET", "/api/devices?uniqueId=Client-A%3ADRV-1")
		set_value.assert_not_called()

	def test_ingestion_rejects_position_outside_active_mission(self):
		trip = frappe._dict(name="TRIP-1", status="Delivered", driver="DRV-1")
		with patch("goods_transport.goods_transport.services.fleet_driver._assigned_trip", return_value=trip):
			with self.assertRaises(frappe.PermissionError):
				traccar.ingest_position("TRIP-1", 1, 2)

	def test_last_position_returns_only_minimal_projection(self):
		driver = frappe._dict(name="DRV-1", traccar_device_id="42")
		employee = frappe._dict(company="Client A")
		with (
			patch.object(traccar, "_driver_context", return_value=(driver, employee)),
			patch.object(traccar, "_assert_driver_access"),
			patch.object(traccar.frappe.db, "get_value", return_value="TRIP-1"),
			patch.object(traccar, "_request", return_value=[{"latitude": 1, "longitude": 2, "fixTime": "now", "attributes": {"secret": True}}]),
		):
			result = traccar.last_position("DRV-1")
		self.assertEqual(result["position"], {"latitude": 1, "longitude": 2, "fixTime": "now", "accuracy": None, "speed": None})
