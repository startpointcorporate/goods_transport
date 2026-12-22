import frappe
from frappe import _
from frappe.utils import cint

COPY_FIELDS = ("license_copy", "national_id_copy")


def validate_driver(doc, method=None):
	for field in COPY_FIELDS:
		url = doc.get(field)
		if url and (not url.startswith("/private/files/") or not frappe.db.exists(
			"File", {"file_url": url, "is_private": 1}
		)):
			frappe.throw(_("Driver documents must be private files."))


def validate_file(doc, method=None):
	if doc.attached_to_doctype == "Driver" and doc.attached_to_field in COPY_FIELDS:
		if not cint(doc.is_private):
			frappe.throw(_("Driver documents must be private files."))
