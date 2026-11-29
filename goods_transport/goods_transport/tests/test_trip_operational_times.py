from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import DEFAULT, Mock, patch

import frappe

from goods_transport.goods_transport.doctype.transport_trip import transport_trip
from goods_transport.goods_transport.services import fleet_driver, traccar, trip_inspection


class TestTripOperationalTimes(TestCase):
	def setUp(self):
		self.capture = self.enterContext(patch.object(traccar, "capture_trip_devices"))
		self.now = datetime(2026, 11, 29, 13)
		self.trip = frappe._dict(name="TRIP-1", status="Vehicle Assigned", docstatus=1, driver="DRV-1")
		self.trip.db_set = Mock(side_effect=self.trip.update)
		self.trip.check_permission = Mock()
		self.trip.validate_delivery = Mock()
		self.trip.refresh_orders = Mock()
		self.trip.add_comment = Mock()
		self.enterContext(patch.multiple(
			transport_trip, validate_assignment=DEFAULT, check_departure=DEFAULT,
			record_uninspected_readings=DEFAULT, now_datetime=Mock(side_effect=lambda: self.now),
		))

	def test_office_transitions_store_actual_times_and_preserve_duration(self):
		milestones = (
			("At Loading Point", "reporting_time"), ("Loaded", "loading_time"),
			("In Transit", "departure_time"), ("Arrived", "arrival_time"),
			("Unloading", "unloading_time"), ("Delivered", "completion_time"),
		)
		with patch.object(transport_trip.frappe, "get_doc", return_value=self.trip) as get_doc:
			for status, field in milestones:
				self.assertEqual(transport_trip.advance_status(self.trip.name, status), status)
				self.trip.db_set.assert_called_with({"status": status, field: self.now})
				self.now += timedelta(hours=1)
		get_doc.assert_called_with("Transport Trip", self.trip.name, for_update=True)
		self.trip.check_permission.assert_called_with("write")
		self.assertEqual(self.trip.arrival_time - self.trip.departure_time, timedelta(hours=1))
		self.assertEqual(self.trip.completion_time - self.trip.reporting_time, timedelta(hours=5))
		self.assertEqual(self.capture.call_args_list[0].args, (self.trip, self.trip.departure_time))
		self.capture.assert_called_with(self.trip, self.trip.completion_time, close=True)

	def test_fleet_departure_drives_gps_window_and_retry_preserves_time(self):
		self.trip.status = "Loaded"
		with (
			patch.object(fleet_driver, "_assigned_trip", return_value=self.trip),
			patch.object(fleet_driver, "_field_event_exists", side_effect=[False, True]),
			patch.object(trip_inspection, "check_departure"),
		):
			self.assertEqual(fleet_driver.record_field_event(self.trip.name, "departed"), "In Transit")
			departure = self.trip.departure_time
			self.now += timedelta(minutes=2)
			self.assertEqual(fleet_driver.record_field_event(self.trip.name, "departed"), "In Transit")
		self.assertEqual(self.trip.departure_time, departure)
		self.trip.db_set.assert_called_once_with({"status": "In Transit", "departure_time": departure})
		driver = frappe._dict(name=self.trip.driver, traccar_device_id="42")
		employee = frappe._dict(company="Transporter")
		rows = [
			{"deviceId": 42, "fixTime": "2026-11-29T11:59:59Z", "latitude": 10},
			{"deviceId": 42, "fixTime": "2026-11-29T12:01:00Z", "latitude": 20},
		]
		with (
			patch.object(traccar, "_driver_context", return_value=(driver, employee)),
			patch.object(traccar, "_assert_driver_access"),
			patch.object(frappe.db, "get_value", return_value=self.trip),
			patch.object(traccar, "get_system_timezone", return_value="Africa/Brazzaville"),
			patch.object(traccar, "now_datetime", return_value=self.now),
			patch.object(traccar, "_request", return_value=rows) as request,
		):
			self.assertEqual(traccar.last_position(driver.name)["position"]["latitude"], 20)
		self.assertIn("from=2026-11-29T12%3A00%3A00Z", request.call_args.args[1])

	def test_existing_actual_time_and_skipped_steps_are_preserved(self):
		self.trip.departure_time = self.now - timedelta(hours=1)
		self.assertEqual(transport_trip._advance_status(self.trip, "In Transit"), "In Transit")
		self.trip.db_set.assert_called_once_with({"status": "In Transit"})
		self.assertEqual(self.trip.departure_time, self.now - timedelta(hours=1))
		self.assertIsNone(self.trip.reporting_time)
		self.assertIsNone(self.trip.loading_time)

	def test_rejected_transition_does_not_store_an_actual_time(self):
		transport_trip.check_departure.side_effect = frappe.ValidationError
		with self.assertRaises(frappe.ValidationError):
			transport_trip._advance_status(self.trip, "In Transit")
		self.assertEqual(self.trip.status, "Vehicle Assigned")
		self.assertIsNone(self.trip.departure_time)
		self.trip.db_set.assert_not_called()

