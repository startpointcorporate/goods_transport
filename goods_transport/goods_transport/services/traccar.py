"""Tenant-safe Traccar provisioning, ingestion and last-position projection."""

import hashlib
import re
from urllib.parse import urlencode

import frappe
from frappe import _
from frappe.integrations.utils import make_get_request, make_post_request
from frappe.permissions import get_user_permissions

ACTIVE_STATUSES = {"In Transit", "Arrived", "Unloading"}


def _configured():
	return all(frappe.conf.get(key) for key in (
		"goods_transport_traccar_url", "goods_transport_traccar_user", "goods_transport_traccar_password",
	))


def _config():
	url = (frappe.conf.get("goods_transport_traccar_url") or "").rstrip("/")
	user = frappe.conf.get("goods_transport_traccar_user")
	password = frappe.conf.get("goods_transport_traccar_password")
	if not url or not user or not password:
		frappe.throw(_("Traccar integration is not configured."))
	return url, {"auth": (user, password)}


def _request(method, path, data=None):
	url, kwargs = _config()
	if method == "GET":
		return make_get_request(url + path, **kwargs)
	return make_post_request(url + path, json=data, **kwargs)


def _driver_context(name):
	driver = frappe.db.get_value("Driver", name, ["name", "full_name", "employee", "status", "traccar_device_id", "traccar_unique_id"], as_dict=True)
	if not driver or not driver.employee:
		return None
	employee = frappe.db.get_value("Employee", driver.employee, ["company", "user_id", "status"], as_dict=True)
	if not employee or not employee.company:
		return None
	return driver, employee


def _identifier(value):
	return re.sub(r"[^a-zA-Z0-9_.-]+", "-", value).strip("-")


def _tenant_identifier(value):
	digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]
	return f"{_identifier(value) or 'tenant'}-{digest}"


def provision_driver(doc, method=None):
	if not _configured():
		return
	context = _driver_context(doc.name)
	if not context:
		return
	driver, employee = context
	if driver.status != "Active" or employee.status != "Active" or not employee.user_id or "Fleet Driver" not in frappe.get_roles(employee.user_id):
		return
	# Keep identifiers already issued to Traccar stable. New identifiers include a
	# digest of the exact tenant name so similarly slugged companies cannot collide.
	unique_id = driver.traccar_unique_id or f"{_tenant_identifier(employee.company)}:{_identifier(driver.name)}"
	existing = _request("GET", "/api/devices?" + urlencode({"uniqueId": unique_id})) or []
	device = existing[0] if existing else _request("POST", "/api/devices", {
		"name": driver.full_name or driver.name,
		"uniqueId": unique_id,
		"category": "person",
		"attributes": {"tenant_id": employee.company, "driver_id": driver.name, "source": "smartphone"},
	})
	device_id = str(device.get("id"))
	if device_id and (driver.traccar_device_id != device_id or driver.traccar_unique_id != unique_id):
		frappe.db.set_value("Driver", driver.name, {"traccar_device_id": device_id, "traccar_unique_id": unique_id}, update_modified=False)


def provision_user_drivers(doc, method=None):
	if not _configured():
		return
	if "Fleet Driver" not in frappe.get_roles(doc.name):
		return
	for employee in frappe.get_all("Employee", filters={"user_id": doc.name, "status": "Active"}, pluck="name"):
		for driver in frappe.get_all("Driver", filters={"employee": employee, "status": "Active"}, pluck="name"):
			provision_driver(frappe._dict(name=driver))


def schedule_driver_provisioning(doc, method=None):
	if _configured():
		frappe.enqueue(provision_driver, doc=frappe._dict(name=doc.name), enqueue_after_commit=True)


def schedule_user_provisioning(doc, method=None):
	if _configured() and "Fleet Driver" in frappe.get_roles(doc.name):
		frappe.enqueue(provision_user_drivers, doc=frappe._dict(name=doc.name), enqueue_after_commit=True)


@frappe.whitelist(methods=["POST"])
def ingest_position(trip: str, latitude, longitude, accuracy=None, altitude=None, speed=None, captured_at=None):
	from .fleet_driver import _assigned_trip

	doc = _assigned_trip(trip)
	if doc.status not in ACTIVE_STATUSES:
		frappe.throw(_("GPS collection is only allowed during an active mission."), frappe.PermissionError)
	context = _driver_context(doc.driver)
	if not context or not context[0].traccar_unique_id:
		frappe.throw(_("The driver's GPS device is not provisioned."))
	lat, lon = float(latitude), float(longitude)
	if not (-90 <= lat <= 90 and -180 <= lon <= 180):
		frappe.throw(_("Invalid GPS coordinates."))
	params = {"id": context[0].traccar_unique_id, "lat": lat, "lon": lon, "timestamp": captured_at}
	for key, value in (("accuracy", accuracy), ("altitude", altitude), ("speed", speed)):
		if value is not None:
			params[key] = value
	url, kwargs = _config()
	make_get_request(url + "/?" + urlencode({k: v for k, v in params.items() if v not in (None, "")}), **kwargs)
	return {"accepted": True}


def _assert_driver_access(driver, company):
	if not frappe.has_permission("Driver", "read", driver):
		frappe.throw(_("Not permitted."), frappe.PermissionError)
	allowed = {row["doc"] for row in get_user_permissions().get("Company", ()) if row.get("applicable_for") in (None, "", "Driver")}
	if allowed and company not in allowed:
		frappe.throw(_("Not permitted."), frappe.PermissionError)


@frappe.whitelist(methods=["GET"])
def last_position(driver: str):
	context = _driver_context(driver)
	if not context:
		frappe.throw(_("Driver not found."))
	doc, employee = context
	_assert_driver_access(doc.name, employee.company)
	active = frappe.db.get_value("Transport Trip", {"driver": doc.name, "company": employee.company, "docstatus": 1, "status": ["in", list(ACTIVE_STATUSES)]}, "name")
	if not active or not doc.traccar_device_id:
		return {"active": False}
	rows = _request("GET", "/api/positions?" + urlencode({"deviceId": doc.traccar_device_id})) or []
	if not rows:
		return {"active": True, "trip": active, "position": None}
	position = rows[-1]
	return {"active": True, "trip": active, "position": {key: position.get(key) for key in ("latitude", "longitude", "fixTime", "accuracy", "speed")}}
