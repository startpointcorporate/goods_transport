from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

GPS_MODELS = "\n".join((
	"Teltonika FMB920", "Teltonika FMC920", "Teltonika FMC130", "Teltonika FMC150", "Teltonika FMC640",
	"Teltonika FMB125", "Teltonika FMB130", "Queclink GV300", "Queclink GV300W", "Concox GT06N",
	"Meitrack T622", "Sinotrack ST-901", "Ruptela Smart5", "Ruptela Pro5", "Ruptela HCV5",
	"Coban GPS303", "Coban GPS306",
))


def execute():
	create_custom_fields({"Driver": [
		{"fieldname": "traccar_section", "label": "GPS Traccar", "fieldtype": "Section Break", "insert_after": "employee", "collapsible": 1},
		{"fieldname": "traccar_device_id", "label": "Traccar Device ID", "fieldtype": "Data", "insert_after": "traccar_section", "read_only": 1, "no_copy": 1},
		{"fieldname": "traccar_unique_id", "label": "GPS Unique ID", "fieldtype": "Data", "insert_after": "traccar_device_id", "read_only": 1, "no_copy": 1},
	], "Transport Trip": [
		{"fieldname": "gps_import_section", "label": "GPS Import", "fieldtype": "Section Break", "insert_after": "completion_time", "collapsible": 1},
		{"fieldname": "gps_import_status", "label": "GPS Import Status", "fieldtype": "Select", "options": "Not Started\nCompleted\nPartial\nSkipped\nError", "default": "Not Started", "insert_after": "gps_import_section", "read_only": 1},
		{"fieldname": "gps_imported_at", "label": "GPS Imported At", "fieldtype": "Datetime", "insert_after": "gps_import_status", "read_only": 1},
		{"fieldname": "gps_import_result", "label": "GPS Import Result", "fieldtype": "Small Text", "insert_after": "gps_imported_at", "read_only": 1},
	], "Vehicle": [
		{"fieldname": "gps_section", "label": "GPS Traccar", "fieldtype": "Section Break", "insert_after": "volume_capacity", "collapsible": 1},
		{"fieldname": "gps_model", "label": "GPS Device Model", "fieldtype": "Select", "options": GPS_MODELS, "insert_after": "gps_section"},
		{"fieldname": "gps_imei", "label": "GPS IMEI", "fieldtype": "Data", "insert_after": "gps_model", "unique": 1},
		{"fieldname": "gps_column_break", "fieldtype": "Column Break", "insert_after": "gps_imei"},
		{"fieldname": "traccar_device_id", "label": "Traccar Device ID", "fieldtype": "Data", "insert_after": "gps_column_break", "read_only": 1, "no_copy": 1},
		{"fieldname": "gps_provisioning_status", "label": "GPS Provisioning Status", "fieldtype": "Select", "options": "Not Configured\nPending\nProvisioned\nError", "default": "Not Configured", "insert_after": "traccar_device_id", "read_only": 1, "no_copy": 1},
	],}, update=True)
