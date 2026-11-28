from unittest import TestCase
from datetime import datetime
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
			patch.object(traccar, "_request", return_value=[{"id": 42, "attributes": {"tenant_id": "Client A", "driver_id": "DRV 1"}}]) as request,
			patch.object(traccar.frappe.db, "set_value") as set_value,
		):
			traccar.provision_driver(frappe._dict(name=driver.name))
		unique_id = f"Client-A-{traccar.hashlib.sha256(b'Client A').hexdigest()[:12]}:DRV-1-{traccar.hashlib.sha256(b'DRV 1').hexdigest()[:12]}"
		request.assert_called_once_with("GET", "/api/devices?" + traccar.urlencode({"uniqueId": unique_id}))
		set_value.assert_called_once_with("Driver", "DRV 1", {"traccar_device_id": "42", "traccar_unique_id": unique_id}, update_modified=False)

	def test_tenant_identifier_is_stable_and_collision_resistant(self):
		self.assertEqual(traccar._tenant_identifier("Client A"), traccar._tenant_identifier("Client A"))
		self.assertNotEqual(traccar._tenant_identifier("Client A"), traccar._tenant_identifier("Client-A"))
		self.assertNotEqual(traccar._driver_identifier("DRV 1"), traccar._driver_identifier("DRV-1"))
		self.assertEqual(traccar._driver_identifier("DRV/1"), traccar._driver_identifier("DRV/1"))

	def test_provisioning_preserves_existing_identifier(self):
		driver = frappe._dict(name="DRV 1", full_name="Marie", employee="EMP-1", status="Active", traccar_device_id="42", traccar_unique_id="Client-A:DRV-1")
		employee = frappe._dict(company="Client A", user_id="driver@example.com", status="Active")
		with (
			patch.object(traccar, "_driver_context", return_value=(driver, employee)),
			patch.object(traccar.frappe, "get_roles", return_value=["Fleet Driver"]),
			patch.object(traccar, "_request", return_value=[{"id": 42, "attributes": {"tenant_id": "Client A", "driver_id": "DRV 1"}}]) as request,
			patch.object(traccar.frappe.db, "set_value") as set_value,
		):
			traccar.provision_driver(frappe._dict(name=driver.name))
		request.assert_called_once_with("GET", "/api/devices?uniqueId=Client-A%3ADRV-1")
		set_value.assert_not_called()

	def test_provisioning_rejects_legacy_identifier_owned_by_another_driver(self):
		driver = frappe._dict(name="DRV-1", full_name="Marie", employee="EMP-1", status="Active", traccar_device_id="42", traccar_unique_id="Client-A:DRV-1")
		employee = frappe._dict(company="Client A", user_id="driver@example.com", status="Active")
		with (
			patch.object(traccar, "_driver_context", return_value=(driver, employee)),
			patch.object(traccar.frappe, "get_roles", return_value=["Fleet Driver"]),
			patch.object(traccar, "_request", return_value=[{"id": 42, "attributes": {"tenant_id": "Client A", "driver_id": "DRV 1"}}]),
			patch.object(traccar.frappe.db, "set_value") as set_value,
			self.assertRaises(Exception),
		):
			traccar.provision_driver(frappe._dict(name=driver.name))
		set_value.assert_not_called()

	def test_ingestion_rejects_position_outside_active_mission(self):
		trip = frappe._dict(name="TRIP-1", status="Delivered", driver="DRV-1")
		with patch("goods_transport.goods_transport.services.fleet_driver._assigned_trip", return_value=trip):
			with self.assertRaises(frappe.PermissionError):
				traccar.ingest_position("TRIP-1", 1, 2, "token")

	def test_ingestion_rejects_expired_collection_window(self):
		trip = frappe._dict(name="TRIP-1", status="In Transit", driver="DRV-1")
		payload = {"trip": "TRIP-1", "driver": "DRV-1", "user": "driver@example.com", "issued_at": "2026-01-01T10:00:00Z", "expires_at": "2026-01-01T10:05:00Z"}
		with (
			patch("goods_transport.goods_transport.services.fleet_driver._assigned_trip", return_value=trip),
			patch.object(traccar, "_decode_authorization", return_value=payload),
			patch.object(traccar.frappe.session, "user", "driver@example.com"),
			self.assertRaises(frappe.PermissionError),
		):
			traccar.ingest_position("TRIP-1", 1, 2, "token", captured_at="2026-01-01T10:05:01.000Z")

	def test_ingestion_accepts_browser_z_timestamp_against_aware_lease(self):
		trip = frappe._dict(name="TRIP-1", status="In Transit", driver="DRV-1")
		driver = frappe._dict(name="DRV-1", traccar_unique_id="tenant:driver")
		payload = {"trip": "TRIP-1", "driver": "DRV-1", "user": "driver@example.com", "issued_at": "2026-11-29T12:00:00+00:00", "expires_at": "2026-11-29T12:05:00Z"}
		with (
			patch("goods_transport.goods_transport.services.fleet_driver._assigned_trip", return_value=trip),
			patch.object(traccar, "_decode_authorization", return_value=payload),
			patch.object(traccar, "_driver_context", return_value=(driver, frappe._dict(company="Client A"))),
			patch.object(traccar.frappe.session, "user", "driver@example.com"),
			patch.object(traccar, "_config", return_value=("https://traccar.example", {})),
			patch.object(traccar, "make_get_request") as request,
		):
			self.assertEqual(traccar.ingest_position("TRIP-1", 1, 2, "token", captured_at="2026-11-29T12:00:01.000Z"), {"accepted": True})
		self.assertIn("timestamp=2026-11-29T12%3A00%3A01Z", request.call_args.args[0])

	def test_time_normalization_uses_site_timezone_and_external_offsets(self):
		with patch.object(traccar, "get_system_timezone", return_value="Europe/Paris"):
			self.assertEqual(traccar._utc_iso("2026-01-02 00:00:00"), "2026-01-01T23:00:00Z")
			self.assertEqual(traccar._utc_iso("2026-03-29 02:30:00"), None)  # nonexistent DST wall time
			self.assertEqual(traccar._utc_iso("2026-10-25 02:30:00"), "2026-10-25T00:30:00Z")  # fold=0
		with patch.object(traccar, "get_system_timezone", return_value="Africa/Brazzaville"):
			self.assertEqual(traccar._utc_iso("2026-01-02 00:00:00"), "2026-01-01T23:00:00Z")
		self.assertEqual(traccar._utc_iso("2026-01-02T00:00:00+01:00", external=True), "2026-01-01T23:00:00Z")
		self.assertIsNone(traccar._utc_datetime("2026-01-02T00:00:00", external=True))
		self.assertIsNone(traccar._utc_datetime("invalid", external=True))
		self.assertIsNone(traccar._utc_datetime(None, external=True))

	def test_last_position_returns_only_minimal_projection(self):
		driver = frappe._dict(name="DRV-1", traccar_device_id="42")
		employee = frappe._dict(company="Client A")
		with (
			patch.object(traccar, "_driver_context", return_value=(driver, employee)),
			patch.object(traccar, "_assert_driver_access"),
			patch.object(traccar.frappe.db, "get_value", return_value=frappe._dict(name="TRIP-1", departure_time="2026-01-01T10:00:00", planned_departure_at=None)),
			patch.object(traccar, "now_datetime", return_value=datetime.fromisoformat("2026-01-01T11:00:00")),
			patch.object(traccar, "get_system_timezone", return_value="Africa/Brazzaville"),
			patch.object(traccar, "_request", return_value=[
				{"deviceId": 99, "latitude": 9, "longitude": 9, "fixTime": "2026-01-01T09:59:00Z"},
				{"deviceId": 42, "latitude": 0, "longitude": 0, "fixTime": "2026-01-01T08:59:00Z"},
				{"deviceId": 42, "latitude": 1, "longitude": 2, "fixTime": "2026-01-01T10:30:00+01:00", "attributes": {"secret": True}},
			]),
		):
			result = traccar.last_position("DRV-1")
		self.assertEqual(result["position"], {"latitude": 1, "longitude": 2, "fixTime": "2026-01-01T10:30:00+01:00", "accuracy": None, "speed": None})

	def test_last_position_empty_response_uses_bounded_traccar_query(self):
		driver = frappe._dict(name="DRV-1", traccar_device_id="42")
		employee = frappe._dict(company="Client A")
		with (
			patch.object(traccar, "_driver_context", return_value=(driver, employee)),
			patch.object(traccar, "_assert_driver_access"),
			patch.object(traccar.frappe.db, "get_value", return_value=frappe._dict(name="TRIP-1", departure_time=None, planned_departure_at="2026-01-01T10:00:00")),
			patch.object(traccar, "now_datetime", return_value=datetime.fromisoformat("2026-01-01T11:00:00")),
			patch.object(traccar, "get_system_timezone", return_value="Europe/Paris"),
			patch.object(traccar, "_request", return_value=[]) as request,
		):
			result = traccar.last_position("DRV-1")
		self.assertIsNone(result["position"])
		self.assertIn("deviceId=42&from=2026-01-01T09%3A00%3A00Z&to=2026-01-01T10%3A00%3A00Z", request.call_args.args[1])
