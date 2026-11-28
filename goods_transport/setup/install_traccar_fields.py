from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def execute():
	create_custom_fields({"Driver": [
		{"fieldname": "traccar_section", "label": "GPS Traccar", "fieldtype": "Section Break", "insert_after": "employee", "collapsible": 1},
		{"fieldname": "traccar_device_id", "label": "Traccar Device ID", "fieldtype": "Data", "insert_after": "traccar_section", "read_only": 1, "no_copy": 1},
		{"fieldname": "traccar_unique_id", "label": "GPS Unique ID", "fieldtype": "Data", "insert_after": "traccar_device_id", "read_only": 1, "no_copy": 1},
	],}, update=True)
