import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, now_datetime

from goods_transport.goods_transport.services.cargo_measurements import assigned_measurements
from goods_transport.goods_transport.services.fleet_availability import reservation_window, validate_assignment
from goods_transport.goods_transport.services.trip_inspection import (
	check_departure,
	check_return,
	latest,
	policy,
	protect_trip,
	snapshot_policy,
)
from goods_transport.goods_transport.services.fleet_odometer import (
	record_trip_readings,
	validate_trip_readings,
)


TRIP_STATUS_ORDER = [
	"Planned",
	"Vehicle Assigned",
	"At Loading Point",
	"Loaded",
	"In Transit",
	"Arrived",
	"Unloading",
	"Delivered",
	"Settled",
	"Closed",
]


ACTUAL_TIME_FIELDS = {
	"At Loading Point": "reporting_time",
	"Loaded": "loading_time",
	"In Transit": "departure_time",
	"Arrived": "arrival_time",
	"Unloading": "unloading_time",
	"Delivered": "completion_time",
}


class TransportTrip(Document):
	def validate(self):
		validate_trip_readings(self)
		reservation_window(self)
		self._validate_vehicle_company()
		self._validate_order_allocations()
		self._default_currency()
		self._compute_estimated_cost()
		self._compute_load_from_bilties()
		self._validate_capacity()
		self._set_status_draft_time()

	def before_submit(self):
		validate_assignment(self)
		snapshot_policy(self)
		if not self.vehicle_license_plate and self.vehicle:
			plate = frappe.db.get_value("Vehicle", self.vehicle, "license_plate")
			if plate:
				self.vehicle_license_plate = plate

	def on_submit(self):
		self.db_set("status", "Vehicle Assigned")

	def before_update_after_submit(self):
		validate_trip_readings(self)
		before = self.get_doc_before_save()
		protect_trip(self, before)
		if before and (before.vehicle != self.vehicle or before.status != self.status):
			frappe.throw(_("Use the trip lifecycle to change a submitted assignment."))

	def on_update_after_submit(self):
		record_uninspected_readings(self)
		before = self.get_doc_before_save()
		if before and before.driver != self.driver and self.departure_time:
			from goods_transport.goods_transport.services.traccar import ACTIVE_STATUSES, capture_trip_devices

			if self.status in ACTIVE_STATUSES:
				capture_trip_devices(self, now_datetime())

	def on_cancel(self):
		if self.odometer_recorded_at:
			frappe.throw(_("Correct the verified odometer entry before cancelling this Trip."))
		bilty_count = frappe.db.count("Bilty", {"transport_trip": self.name, "docstatus": ["!=", 2]})
		if bilty_count:
			frappe.throw(
				_("Cannot cancel Transport Trip {0}: {1} active Bilty record(s) reference it. Cancel them first.").format(
					self.name, bilty_count
				)
			)
		self.db_set("status", "Cancelled")

	# --- helpers ---------------------------------------------------------

	def _validate_vehicle_company(self):
		if self.vehicle and self.company:
			company = frappe.db.get_value("Vehicle", self.vehicle, "company")
			if company and company != self.company:
				frappe.throw(_("Select a vehicle for the trip company."))

	def _validate_order_allocations(self):
		orders = set()
		weights, volumes = [], []
		for row in self.order_allocations:
			order = frappe.get_doc("Transport Order", row.transport_order)
			order.check_permission("read")
			if order.docstatus != 1 or order.company != self.company:
				frappe.throw(_("Select a submitted order for the trip company."))
			if row.transport_order in orders:
				frappe.throw(_("Order {0} is already allocated on this trip.").format(order.name))
			if not 0 < flt(row.quantity) <= flt(order.quantity):
				frappe.throw(_("Allocate a positive quantity within the quantity on order {0}.").format(order.name))
			orders.add(order.name)
			weight, volume = assigned_measurements(order, row.quantity, row)
			weights.append(weight)
			volumes.append(volume)
		if orders:
			self.planned_cargo_weight = sum(weights) if all(weights) else 0
			self.planned_cargo_volume = sum(volumes) if all(volumes) else 0
		elif (before := self.get_doc_before_save()) and before.order_allocations:
			self.planned_cargo_weight = self.planned_cargo_volume = 0

	def _default_currency(self):
		if not self.currency and self.company:
			self.currency = frappe.get_cached_value("Company", self.company, "default_currency")

	def _compute_estimated_cost(self):
		self.estimated_cost = flt(self.agreed_vehicle_hire) + flt(self.driver_allowance)

	def _compute_load_from_bilties(self):
		if not self.name:
			return
		rows = frappe.db.sql(
			"""
			SELECT docstatus, total_gross_weight, total_cargo_volume
			FROM `tabBilty`
			WHERE transport_trip = %s AND docstatus < 2
			FOR UPDATE
			""",
			(self.name,),
			as_dict=1,
		)
		issued = [row for row in rows if row.docstatus == 1]
		wt = sum(flt(row.total_gross_weight) for row in issued)
		volumes = [flt(row.total_cargo_volume) for row in issued]
		self.loaded_cargo_volume = sum(volumes) if all(volumes) else 0
		volume_capacity = flt(frappe.db.get_value("Vehicle", self.vehicle, "volume_capacity")) if self.vehicle else 0
		self.volume_utilization = 100 * self.loaded_cargo_volume / volume_capacity if volume_capacity else 0
		self.loaded_weight = wt
		self.bilty_count = len(rows)
		if self.vehicle_capacity:
			self.capacity_utilization = min(wt / flt(self.vehicle_capacity) * 100, 999.99)
		else:
			self.capacity_utilization = 0

	def _validate_capacity(self):
		if not (self.vehicle_capacity and self.loaded_weight):
			return
		if flt(self.loaded_weight) > flt(self.vehicle_capacity) * 1.001:  # 0.1% tolerance
			frappe.msgprint(
				_("Loaded weight {0} kg exceeds vehicle capacity {1} kg.").format(
					self.loaded_weight, self.vehicle_capacity
				),
				alert=True,
				indicator="orange",
			)

	def _set_status_draft_time(self):
		if self.docstatus == 0 and (self.status or "") in ("", "Draft"):
			self.status = "Planned"
		elif self.docstatus == 2:
			self.status = "Cancelled"

	def validate_delivery(self):
		from goods_transport.goods_transport.services.billing import validate_bilty_delivery

		bilties = frappe.get_all("Bilty", filters={"transport_trip": self.name, "docstatus": ["<", 2]},
			fields=["name", "docstatus", "pod_required", "total_quantity", "sales_invoice"])
		for bilty in bilties:
			if bilty.docstatus != 1:
				frappe.throw(_("Submit Bilty {0} before marking the Trip delivered.").format(bilty.name))
			validate_bilty_delivery(bilty, trip_delivered=True)
		return bilties

	def refresh_orders(self):
		orders = frappe.get_all("Bilty", filters={"transport_trip": self.name, "docstatus": 1},
			pluck="transport_order", distinct=True)
		for order in filter(None, orders):
			frappe.get_doc("Transport Order", order).refresh_progress()

	def validate_closure(self):
		if self.status != "Settled" or not frappe.db.exists("Trip Settlement", {
			"name": self.trip_settlement, "trip": self.name, "docstatus": 1,
		}):
			frappe.throw(_("Submit the Trip Settlement before closing the Trip."))
		for bilty in self.validate_delivery():
			if not bilty.sales_invoice or frappe.db.get_value("Sales Invoice", bilty.sales_invoice, "docstatus") != 1:
				frappe.throw(_("Submit the Sales Invoice for Bilty {0} before closing the Trip.").format(bilty.name))

	# --- called by Bilty controller --------------------------------------

	def refresh_load(self):
		self._compute_load_from_bilties()
		frappe.db.set_value(
			"Transport Trip",
			self.name,
			{
				"loaded_weight": self.loaded_weight,
				"loaded_cargo_volume": self.loaded_cargo_volume,
				"volume_utilization": self.volume_utilization,
				"bilty_count": self.bilty_count,
				"capacity_utilization": self.capacity_utilization,
			},
			update_modified=False,
		)


@frappe.whitelist(methods=["POST"])
def advance_status(trip: str, to_status: str) -> str:
	"""Advance a submitted Trip through the operational milestones."""
	doc = frappe.get_doc("Transport Trip", trip, for_update=True)
	doc.check_permission("write")
	return _advance_status(doc, to_status)


def _advance_status(doc, to_status):
	if doc.docstatus != 1:
		frappe.throw(_("Trip must be submitted before advancing status."))
	if to_status not in TRIP_STATUS_ORDER:
		frappe.throw(_("Unknown status {0}.").format(to_status))
	current_idx = TRIP_STATUS_ORDER.index(doc.status) if doc.status in TRIP_STATUS_ORDER else -1
	target_idx = TRIP_STATUS_ORDER.index(to_status)
	if target_idx <= current_idx:
		frappe.throw(_("Cannot move Trip status from {0} back to {1}.").format(doc.status, to_status))
	if current_idx < TRIP_STATUS_ORDER.index("In Transit") <= target_idx:
		validate_assignment(doc, departing=True)
		check_departure(doc)
	if to_status == "Settled":
		frappe.throw(_("Submit a Trip Settlement to settle the Trip."))
	if to_status == "Closed":
		check_return(doc)
		doc.validate_closure()
	if to_status == "Delivered":
		doc.validate_delivery()
	updates = {"status": to_status}
	time_field = ACTUAL_TIME_FIELDS.get(to_status)
	if time_field and not doc.get(time_field):
		updates[time_field] = now_datetime()
	doc.db_set(updates)
	record_uninspected_readings(doc)
	from goods_transport.goods_transport.services.traccar import capture_trip_devices, schedule_trip_position_import

	if current_idx < TRIP_STATUS_ORDER.index("In Transit") <= target_idx and doc.departure_time:
		capture_trip_devices(doc, doc.departure_time)
	if to_status == "Delivered":
		capture_trip_devices(doc, doc.completion_time, close=True)
	if doc.departure_time:
		schedule_trip_position_import(doc.name, full=to_status == "Delivered")
	if to_status == "Delivered":
		doc.refresh_orders()
	return to_status

def record_uninspected_readings(trip):
	if not policy(trip).get("required") and not latest(trip, "Departure", submitted=True):
		record_trip_readings(trip)
