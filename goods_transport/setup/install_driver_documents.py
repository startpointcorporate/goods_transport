from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def execute():
	create_custom_fields({"Driver": [
		{"fieldname": "license_copy", "label": "Driving License Copy", "fieldtype": "Attach", "insert_after": "expiry_date", "no_copy": 1},
		{"fieldname": "national_id_section", "label": "National Identity Card", "fieldtype": "Section Break", "insert_after": "driving_license_category"},
		{"fieldname": "national_id_number", "label": "National ID Number", "fieldtype": "Data", "insert_after": "national_id_section", "no_copy": 1},
		{"fieldname": "national_id_issue_date", "label": "National ID Issue Date", "fieldtype": "Date", "insert_after": "national_id_number", "no_copy": 1},
		{"fieldname": "national_id_expiry_date", "label": "National ID Expiry Date", "fieldtype": "Date", "insert_after": "national_id_issue_date", "no_copy": 1},
		{"fieldname": "national_id_copy", "label": "National ID Copy", "fieldtype": "Attach", "insert_after": "national_id_expiry_date", "no_copy": 1},
	]})
