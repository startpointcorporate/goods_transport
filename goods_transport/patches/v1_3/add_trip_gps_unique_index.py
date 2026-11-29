import frappe


def execute():
	"""The Traccar position id is unique within the shared Traccar instance."""
	if not frappe.db.table_exists("Transport Trip GPS Position"):
		return
	frappe.db.add_unique(
		"Transport Trip GPS Position", ["transport_trip", "traccar_position_id"],
		constraint_name="uniq_trip_traccar_position",
	)
	frappe.db.add_index("Transport Trip GPS Position", ["transport_trip", "fix_time"], "idx_trip_gps_fix_time")
