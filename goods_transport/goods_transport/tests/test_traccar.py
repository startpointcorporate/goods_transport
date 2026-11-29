from unittest import TestCase
from datetime import datetime
from unittest.mock import Mock, patch

import frappe

from goods_transport.goods_transport.services import traccar
from goods_transport.setup.install_traccar_fields import GPS_MODELS as VEHICLE_GPS_MODEL_OPTIONS


class TestTraccar(TestCase):
	def test_vehicle_catalog_matches_board_contract(self):
		expected = {
			"Teltonika FMB920": ("teltonika", 5027), "Teltonika FMC920": ("teltonika", 5027),
			"Teltonika FMC130": ("teltonika", 5027), "Teltonika FMC150": ("teltonika", 5027),
			"Teltonika FMC640": ("teltonika", 5027), "Teltonika FMB125": ("teltonika", 5027),
			"Teltonika FMB130": ("teltonika", 5027), "Queclink GV300": ("gl200", 5004),
			"Queclink GV300W": ("gl200", 5004), "Concox GT06N": ("gt06", 5023),
			"Meitrack T622": ("meitrack", 5020), "Sinotrack ST-901": ("h02", 5013),
			"Ruptela Smart5": ("ruptela", 5046), "Ruptela Pro5": ("ruptela", 5046),
			"Ruptela HCV5": ("ruptela", 5046), "Coban GPS303": ("gps103", 5001),
			"Coban GPS306": ("gps103", 5001),
		}
		self.assertEqual(traccar.GPS_MODELS, expected)
		self.assertEqual(VEHICLE_GPS_MODEL_OPTIONS.splitlines(), ["", *expected])
		self.assertEqual(len({protocol for protocol, _port in expected.values()}), 7)
		self.assertNotIn("Ruptela Trace5", traccar.GPS_MODELS)

	def test_vehicle_provisioning_uses_imei_model_truck_and_tenant_attributes(self):
		vehicle = frappe._dict(name="VEH-1", license_plate="AB-123", company="Client A", gps_model="Teltonika FMB920", gps_imei="123456789012345", traccar_device_id=None)
		with (
			patch.object(traccar, "_vehicle_context", return_value=vehicle),
			patch.object(traccar, "_request", side_effect=[[], {"id": 77}]) as request,
			patch.object(frappe, "get_doc", return_value=vehicle),
			patch.object(traccar.frappe.db, "set_value") as set_value,
			patch.object(traccar.frappe.local, "site", "client-a.local"),
		):
			traccar.provision_vehicle(frappe._dict(name=vehicle.name))
		payload = request.call_args_list[1].args[2]
		self.assertEqual(payload["uniqueId"], vehicle.gps_imei)
		self.assertEqual(payload["model"], vehicle.gps_model)
		self.assertEqual(payload["category"], "truck")
		self.assertEqual(payload["attributes"], {"tenant_id": "Client A", "site_id": "client-a.local", "vehicle_id": "VEH-1"})
		set_value.assert_called_once_with("Vehicle", "VEH-1", {"traccar_device_id": "77", "gps_provisioning_status": "Provisioned"}, update_modified=False)

	def test_vehicle_provisioning_rejects_foreign_imei(self):
		vehicle = frappe._dict(name="VEH-1", company="Client A", gps_model="Teltonika FMB920", gps_imei="123456789012345")
		foreign = {"id": 88, "attributes": {"tenant_id": "Client B", "vehicle_id": "VEH-9"}}
		with patch.object(traccar, "_vehicle_context", return_value=vehicle), patch.object(traccar, "_request", return_value=[foreign]), self.assertRaises(Exception):
			traccar.provision_vehicle(frappe._dict(name=vehicle.name))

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
			patch.object(traccar, "_send_osmand_position") as request,
		):
			self.assertEqual(traccar.ingest_position("TRIP-1", 1, 2, "token", captured_at="2026-11-29T12:00:01.000Z"), {"accepted": True})
		self.assertEqual(request.call_args.args[0]["timestamp"], "2026-11-29T12:00:01Z")

	def test_osmand_configuration_is_separate_and_defaults_to_5055(self):
		with patch.object(traccar.frappe, "conf", {"goods_transport_traccar_osmand_url": "http://traccar.internal"}):
			self.assertEqual(traccar._osmand_config(), ("http://traccar.internal:5055", 10))

	def test_osmand_accepts_empty_success_without_rest_credentials(self):
		response = Mock(status_code=200, headers={"Content-Type": "text/plain"}, content=b"")
		with (
			patch.object(traccar, "_osmand_config", return_value=("http://traccar.internal:5055", 7)),
			patch.object(traccar.requests, "get", return_value=response) as request,
		):
			traccar._send_osmand_position({"id": "tenant:driver", "lat": 1, "lon": 2})
		request.assert_called_once_with(
			"http://traccar.internal:5055/?id=tenant%3Adriver&lat=1&lon=2", timeout=7, allow_redirects=False,
		)
		self.assertNotIn("auth", request.call_args.kwargs)

	def test_osmand_accepts_non_html_command_response(self):
		response = Mock(status_code=200, headers={"Content-Type": "text/plain"}, content=b"queued-command")
		with (
			patch.object(traccar, "_osmand_config", return_value=("http://traccar.internal:5055", 7)),
			patch.object(traccar.requests, "get", return_value=response),
		):
			traccar._send_osmand_position({"id": "driver"})

	def test_osmand_rejects_html_redirect_http_and_network_failures_as_recoverable(self):
		responses = (
			Mock(status_code=200, headers={"Content-Type": "text/html"}, content=b"<!doctype html>"),
			Mock(status_code=302, headers={"Location": "https://login.example"}, content=b""),
			Mock(status_code=500, headers={}, content=b""),
		)
		with patch.object(traccar, "_osmand_config", return_value=("http://traccar.internal:5055", 7)):
			for response in responses:
				with patch.object(traccar.requests, "get", return_value=response), self.assertRaises(Exception):
					traccar._send_osmand_position({"id": "driver"})
				self.assertEqual(traccar.frappe.local.response.get("http_status_code"), 502)
			with patch.object(traccar.requests, "get", side_effect=traccar.requests.ConnectionError), self.assertRaises(Exception):
				traccar._send_osmand_position({"id": "driver"})
			self.assertEqual(traccar.frappe.local.response.get("http_status_code"), 502)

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
			patch.object(traccar.frappe.db, "get_value", return_value=frappe._dict(name="TRIP-1", departure_time="2026-01-01T10:00:00")),
			patch.object(traccar, "now_datetime", return_value=datetime.fromisoformat("2026-01-01T11:00:00")),
			patch.object(traccar, "get_system_timezone", return_value="Europe/Paris"),
			patch.object(traccar, "_request", return_value=[]) as request,
		):
			result = traccar.last_position("DRV-1")
		self.assertIsNone(result["position"])
		self.assertIn("deviceId=42&from=2026-01-01T09%3A00%3A00Z&to=2026-01-01T10%3A00%3A00Z", request.call_args.args[1])


	def test_last_position_does_not_use_planned_departure_as_a_real_departure(self):
		driver = frappe._dict(name="DRV-1", traccar_device_id="42")
		employee = frappe._dict(company="Client A")
		active = frappe._dict(name="TRIP-1", departure_time=None, planned_departure_at="2026-01-01T10:00:00")
		with (
			patch.object(traccar, "_driver_context", return_value=(driver, employee)),
			patch.object(traccar, "_assert_driver_access"),
			patch.object(traccar.frappe.db, "get_value", return_value=active),
			patch.object(traccar, "now_datetime", return_value=datetime(2026, 1, 1, 11)),
			patch.object(traccar, "get_system_timezone", return_value="Africa/Brazzaville"),
			patch.object(traccar, "_request") as request,
		):
			self.assertEqual(traccar.last_position("DRV-1"), {"active": True, "trip": "TRIP-1", "position": None})
		request.assert_not_called()


	def test_driver_access_uses_current_user_company_permissions(self):
		with (
			patch.object(traccar.frappe, "has_permission", return_value=True),
			patch.object(traccar, "get_user_permissions", autospec=True, return_value={
				"Company": [{"doc": "Client A", "applicable_for": "Driver"}],
			}) as permissions,
		):
			traccar._assert_driver_access("DRV-1", "Client A")
			permissions.assert_called_once_with(frappe.session.user)
			with self.assertRaises(frappe.PermissionError):
				traccar._assert_driver_access("DRV-2", "Client B")

	def test_vehicle_ownership_includes_site(self):
		attrs = {"vehicle_id": "VEH-1", "tenant_id": "Company A", "site_id": "site-b.local"}
		with patch.object(frappe.local, "site", "site-a.local"):
			self.assertFalse(traccar._device_belongs_to_vehicle({"attributes": attrs}, "VEH-1", "Company A"))
			attrs["site_id"] = "site-a.local"
			self.assertTrue(traccar._device_belongs_to_vehicle({"attributes": attrs}, "VEH-1", "Company A"))

	def test_grouped_positions_request_contains_only_authorized_devices(self):
		rows = [
			{"deviceId": 42, "fixTime": "2026-11-29T10:05:00Z", "latitude": 1, "longitude": 2},
			{"deviceId": 77, "fixTime": "2026-11-29T10:06:00Z", "latitude": 3, "longitude": 4},
			{"deviceId": 99, "fixTime": "2026-11-29T10:07:00Z", "latitude": 5, "longitude": 6},
		]
		with patch.object(traccar, "_request", return_value=rows) as request:
			positions = traccar._latest_positions({"42", "77"}, datetime(2026, 11, 29, 10), datetime(2026, 11, 29, 11))
		path = request.call_args.args[1]
		self.assertIn("deviceId=42", path)
		self.assertIn("deviceId=77", path)
		self.assertNotIn("99", path)
		self.assertEqual(set(positions), {"42", "77"})

	def test_fleet_control_returns_two_one_or_no_owned_sources(self):
		trips = [
			frappe._dict(name="TRIP-2", company="Company A", status="In Transit", vehicle="VEH-2", driver="DRV-2", departure_time=datetime(2026, 11, 29, 10)),
			frappe._dict(name="TRIP-1", company="Company A", status="In Transit", vehicle="VEH-1", driver="DRV-1", departure_time=datetime(2026, 11, 29, 10)),
			frappe._dict(name="TRIP-0", company="Company A", status="In Transit", vehicle="VEH-0", driver="DRV-0", departure_time=datetime(2026, 11, 29, 10)),
		]
		for trip in trips:
			trip.update(vehicle_license_plate=None, driver_name=None, origin="A", destination="B")
		device_rows = {
			"42": {"id": 42, "attributes": {"tenant_id": "Company A", "driver_id": "DRV-2"}},
			"77": {"id": 77, "attributes": {"tenant_id": "Company A", "site_id": "site.local", "vehicle_id": "VEH-2"}},
			"43": {"id": 43, "attributes": {"tenant_id": "Company A", "driver_id": "DRV-1"}},
			"78": {"id": 78, "attributes": {"tenant_id": "Other", "site_id": "site.local", "vehicle_id": "VEH-1"}},
			"44": {"id": 44, "attributes": {"tenant_id": "Other", "driver_id": "DRV-0"}},
		}
		positions = {device_id: {"fixTime": "2026-11-29T10:30:00Z", "latitude": 1, "longitude": 2} for device_id in device_rows}

		def driver(name):
			index = name[-1]
			return frappe._dict(traccar_device_id={"2": "42", "1": "43", "0": "44"}[index]), frappe._dict(company="Company A")

		def vehicle(name):
			index = name[-1]
			return frappe._dict(name=name, company="Company A", traccar_device_id={"2": "77", "1": "78", "0": ""}[index])

		with (
			patch.object(frappe, "get_list", return_value=trips),
			patch.object(traccar, "_driver_context", side_effect=driver),
			patch.object(traccar, "_vehicle_context", side_effect=vehicle),
			patch.object(traccar, "_targeted_devices", return_value=device_rows),
			patch.object(traccar, "_latest_positions", return_value=positions) as latest,
			patch.object(traccar, "_trip_customer", return_value=None),
			patch.object(traccar, "now_datetime", return_value=datetime(2026, 11, 29, 11)),
			patch.object(traccar, "get_system_timezone", return_value="UTC"),
			patch.object(frappe.local, "site", "site.local"),
		):
			rows = traccar.fleet_control_data()["missions"]
		self.assertEqual(latest.call_args.args[0], {"42", "77", "43"})
		self.assertIsNotNone(rows[0]["driver_position"])
		self.assertIsNotNone(rows[0]["vehicle_position"])
		self.assertIsNotNone(rows[1]["driver_position"])
		self.assertIsNone(rows[1]["vehicle_position"])
		self.assertIsNone(rows[2]["driver_position"])
		self.assertIsNone(rows[2]["vehicle_position"])

	def test_history_reconciliation_restores_late_positions_without_deleting_history(self):
		trip = frappe._dict(name="TRIP-1", status="In Transit", company="Company A",
			departure_time=datetime(2026, 11, 29, 10), completion_time=None)
		stored = {"2": datetime(2026, 11, 29, 10, 10)}
		positions = [
			{"id": 1, "deviceId": 42, "fixTime": "2026-11-29T10:05:00Z"},
			{"id": 2, "deviceId": 42, "fixTime": "2026-11-29T10:10:00Z"},
			{"id": 3, "deviceId": 42, "fixTime": "2026-11-29T10:15:00Z"},
			{"id": 4, "deviceId": 42, "fixTime": "2026-11-29T10:25:00Z"},
		]

		def get_doc(doctype, name=None):
			if name:
				return trip
			def insert(**kwargs):
				position_id = doctype["traccar_position_id"]
				if position_id in stored:
					raise frappe.UniqueValidationError(doctype["doctype"], position_id,
						Exception(1062, "Duplicate entry for key 'uniq_trip_traccar_position'"))
				stored[position_id] = doctype["fix_time"]

			return Mock(insert=insert)

		with (
			patch.object(frappe, "get_doc", side_effect=get_doc),
			patch.object(frappe.db, "get_value", side_effect=lambda *args, **kwargs: max(stored.values())),
			patch.object(frappe.db, "set_value"),
			patch.object(traccar, "_trip_sources", return_value=[("Driver", "42", "DRV-1", None, trip.departure_time, None)]),
			patch.object(traccar, "_request", return_value=positions) as request,
			patch.object(traccar, "get_system_timezone", return_value="UTC"),
			patch.object(traccar, "now_datetime", return_value=datetime(2026, 11, 29, 10, 20)),
		):
			self.assertEqual(traccar.import_trip_positions(trip.name)["imported"], 1)
			self.assertIn("from=2026-11-29T10%3A10%3A00Z", request.call_args.args[1])
			self.assertEqual(set(stored), {"2", "3"})
			self.assertEqual(traccar.import_trip_positions(trip.name, reconcile=True)["imported"], 1)
			self.assertEqual(set(stored), {"1", "2", "3"})
			trip.status = "Delivered"
			trip.completion_time = datetime(2026, 11, 29, 10, 20)
			self.assertEqual(traccar.import_trip_positions(trip.name, full=True)["imported"], 0)
			self.assertEqual(set(stored), {"1", "2", "3"})

	def test_departure_capture_and_device_replacement_preserve_intervals(self):
		start = datetime(2026, 11, 29, 10)
		replacement = datetime(2026, 11, 29, 11)
		delivered = datetime(2026, 11, 29, 12)
		trip = frappe._dict(name="TRIP-1", company="Company A")
		rows = []

		def new_doc(values):
			def insert(**kwargs):
				rows.append(frappe._dict(values, name=str(len(rows) + 1), assigned_to=None))

			return Mock(insert=insert)

		def end_assignment(doctype, name, field, value):
			rows[int(name) - 1][field] = value

		with (
			patch.object(traccar, "_open_trip_devices", side_effect=lambda trip: [row for row in rows if not row.assigned_to]),
			patch.object(frappe, "get_doc", side_effect=new_doc),
			patch.object(frappe.db, "set_value", side_effect=end_assignment),
			patch.object(traccar, "_current_trip_devices", return_value={"Driver": ("DRV-1", "42"), "Vehicle": ("VEH-1", "77")}),
		):
			traccar.capture_trip_devices(trip, start)
			traccar.capture_trip_devices(trip, replacement, devices={"Vehicle": ("VEH-1", "88")})
			traccar.capture_trip_devices(trip, replacement, devices={"Vehicle": ("VEH-1", "88")})
			traccar.capture_trip_devices(trip, delivered, close=True)
		self.assertEqual([(row.traccar_device_id, row.assigned_from, row.assigned_to) for row in rows],
			[("42", start, delivered), ("77", start, replacement), ("88", replacement, delivered)])
