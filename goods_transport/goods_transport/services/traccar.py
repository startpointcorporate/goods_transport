"""Tenant-safe Traccar provisioning, ingestion and last-position projection."""

import hashlib
import hmac
import json
import re
from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import timedelta
from urllib.parse import urlencode

import frappe
from frappe import _
from frappe.integrations.utils import make_get_request, make_post_request
from frappe.permissions import get_user_permissions
from frappe.utils import get_datetime, now_datetime

ACTIVE_STATUSES = {"In Transit", "Arrived", "Unloading"}
DEFAULT_AUTHORIZATION_SECONDS = 300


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


def _driver_identifier(value):
	digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]
	return f"{_identifier(value) or 'driver'}-{digest}"


def _device_belongs_to_driver(device, driver, company):
	attributes = device.get("attributes") or {}
	return attributes.get("driver_id") == driver and attributes.get("tenant_id") == company


def provision_driver(doc, method=None):
	if not _configured():
		return
	context = _driver_context(doc.name)
	if not context:
		return
	driver, employee = context
	if driver.status != "Active" or employee.status != "Active" or not employee.user_id or "Fleet Driver" not in frappe.get_roles(employee.user_id):
		return
	# Keep an issued identifier only when Traccar confirms that it belongs to this
	# exact driver and tenant. Never silently claim a legacy collision.
	unique_id = driver.traccar_unique_id or f"{_tenant_identifier(employee.company)}:{_driver_identifier(driver.name)}"
	existing = _request("GET", "/api/devices?" + urlencode({"uniqueId": unique_id})) or []
	if existing and not _device_belongs_to_driver(existing[0], driver.name, employee.company):
		frappe.throw(_("The saved GPS identifier belongs to another driver. Resolve the Traccar collision before provisioning."))
	device = existing[0] if existing else _request("POST", "/api/devices", {
		"name": driver.full_name or driver.name,
		"uniqueId": unique_id,
		"category": "person",
		"attributes": {"tenant_id": employee.company, "driver_id": driver.name, "source": "smartphone"},
	})
	device_id = str(device.get("id") or "")
	if not device_id:
		frappe.throw(_("Traccar did not return a device identifier."))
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


def _authorization_seconds():
	try:
		return max(60, min(int(frappe.conf.get("goods_transport_gps_authorization_seconds") or DEFAULT_AUTHORIZATION_SECONDS), 3600))
	except (TypeError, ValueError):
		return DEFAULT_AUTHORIZATION_SECONDS


def _authorization_secret():
	secret = frappe.conf.get("goods_transport_fleet_cache_key") or frappe.conf.get("encryption_key")
	if not secret:
		frappe.throw(_("Fleet GPS authorization is unavailable. Contact support."))
	return secret.encode()


def _encode_authorization(payload):
	body = urlsafe_b64encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()).rstrip(b"=")
	signature = urlsafe_b64encode(hmac.digest(_authorization_secret(), b"goods-transport:gps:v1:" + body, "sha256")).rstrip(b"=")
	return (body + b"." + signature).decode()


def _decode_authorization(token):
	try:
		body, supplied = token.encode().split(b".", 1)
		expected = urlsafe_b64encode(hmac.digest(_authorization_secret(), b"goods-transport:gps:v1:" + body, "sha256")).rstrip(b"=")
		if not hmac.compare_digest(supplied, expected):
			raise ValueError
		return json.loads(urlsafe_b64decode(body + b"=" * (-len(body) % 4)))
	except (AttributeError, ValueError, TypeError, json.JSONDecodeError):
		frappe.throw(_("Invalid GPS authorization."), frappe.PermissionError)


def gps_authorization(trip, driver):
	issued = now_datetime().replace(microsecond=0)
	expires = issued + timedelta(seconds=_authorization_seconds())
	payload = {"trip": trip, "driver": driver, "user": frappe.session.user, "issued_at": issued.isoformat(), "expires_at": expires.isoformat()}
	return {"token": _encode_authorization(payload), "expires_at": payload["expires_at"]}


@frappe.whitelist(methods=["POST"])
def ingest_position(trip: str, latitude, longitude, authorization: str, accuracy=None, altitude=None, speed=None, captured_at=None):
	from .fleet_driver import _assigned_trip

	doc = _assigned_trip(trip)
	if doc.status not in ACTIVE_STATUSES:
		frappe.throw(_("GPS collection is only allowed during an active mission."), frappe.PermissionError)
	payload = _decode_authorization(authorization)
	captured = get_datetime(captured_at) if captured_at else None
	if (
		payload.get("trip") != doc.name or payload.get("driver") != doc.driver
		or payload.get("user") != frappe.session.user or captured is None
		or not get_datetime(payload.get("issued_at")) <= captured <= get_datetime(payload.get("expires_at"))
	):
		frappe.throw(_("The GPS position is outside its authorized collection window."), frappe.PermissionError)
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
	active = frappe.db.get_value(
		"Transport Trip", {"driver": doc.name, "company": employee.company, "docstatus": 1, "status": ["in", list(ACTIVE_STATUSES)]},
		["name", "departure_time", "planned_departure_at"], as_dict=True,
	)
	if not active or not doc.traccar_device_id:
		return {"active": False}
	window_start = active.departure_time or active.planned_departure_at
	start = get_datetime(window_start) if window_start else None
	end = now_datetime()
	if not start or start > end:
		return {"active": True, "trip": active.name, "position": None}
	query = {"deviceId": doc.traccar_device_id, "from": start.isoformat(), "to": end.isoformat()}
	rows = _request("GET", "/api/positions?" + urlencode(query)) or []
	rows = [row for row in rows if str(row.get("deviceId")) == str(doc.traccar_device_id) and row.get("fixTime") and start <= get_datetime(row["fixTime"]) <= end]
	if not rows:
		return {"active": True, "trip": active.name, "position": None}
	position = max(rows, key=lambda row: get_datetime(row["fixTime"]))
	return {"active": True, "trip": active.name, "position": {key: position.get(key) for key in ("latitude", "longitude", "fixTime", "accuracy", "speed")}}
