import frappe

POSITION_UNIQUE_KEY = "uniq_trip_traccar_position"


def execute():
	"""The Traccar position id is unique within the shared Traccar instance."""
	frappe.db.add_unique(
		"Transport Trip GPS Position", ["transport_trip", "traccar_position_id"],
		constraint_name=POSITION_UNIQUE_KEY,
	)
	frappe.db.add_index("Transport Trip GPS Position", ["transport_trip", "fix_time"], "idx_trip_gps_fix_time")
	frappe.db.add_index("Transport Trip GPS Assignment", ["transport_trip", "assigned_to"], "idx_trip_open_gps_assignment")
