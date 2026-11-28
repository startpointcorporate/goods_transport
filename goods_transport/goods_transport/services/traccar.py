"""Tenant-safe Traccar provisioning, ingestion and last-position projection."""

import hashlib
import hmac
import json
import re
import requests
from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import frappe
from frappe import _
from frappe.integrations.utils import make_get_request, make_post_request
from frappe.permissions import get_user_permissions
from frappe.utils import get_datetime, get_system_timezone, now_datetime

ACTIVE_STATUSES = {"In Transit", "Arrived", "Unloading"}
DEFAULT_AUTHORIZATION_SECONDS = 300
DEFAULT_OSMAND_PORT = 5055
DEFAULT_OSMAND_TIMEOUT = 10


def _site_timezone():
	"""Return the IANA timezone Frappe uses for naive database datetimes."""
	name = get_system_timezone()
	try:
		return ZoneInfo(name)
	except (TypeError, ZoneInfoNotFoundError):
		frappe.throw(_("The site timezone is invalid."))


def _utc_datetime(value, *, external=False):
	"""Normalize a Frappe or external timestamp to an aware UTC datetime.

	Frappe database datetimes are naive and represent wall time in the site's
	timezone. External timestamps must carry an explicit offset. During a DST
	fold, Frappe cannot retain the fold bit, so the first occurrence (fold=0) is
	used consistently; nonexistent local wall times are rejected.
	"""
	if value in (None, ""):
		return None
	try:
		parsed = value if isinstance(value, datetime) else get_datetime(value)
	except (TypeError, ValueError, OverflowError):
		return None
	if parsed.tzinfo is not None:
		return parsed.astimezone(timezone.utc)
	if external:
		return None
	zone = _site_timezone()
	local = parsed.replace(tzinfo=zone, fold=0)
	# A nonexistent local time is changed by a UTC round trip. Ambiguous times
	# round-trip unchanged and intentionally retain the documented first fold.
	if local.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) != parsed:
		return None
	return local.astimezone(timezone.utc)


def _utc_iso(value, *, external=False):
	parsed = _utc_datetime(value, external=external)
	return parsed.isoformat().replace("+00:00", "Z") if parsed else None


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


def _osmand_config():
	"""Return the dedicated OsmAnd endpoint without REST credentials."""
	value = (frappe.conf.get("goods_transport_traccar_osmand_url") or "").rstrip("/")
	try:
		parsed = urlsplit(value)
		if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
			raise ValueError
		port = parsed.port or DEFAULT_OSMAND_PORT
		host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
		url = urlunsplit((parsed.scheme, f"{host}:{port}", parsed.path or "", "", ""))
	except (TypeError, ValueError):
		frappe.throw(_("The Traccar OsmAnd ingestion URL is invalid or missing."))
	try:
		timeout = max(1, min(int(frappe.conf.get("goods_transport_traccar_osmand_timeout") or DEFAULT_OSMAND_TIMEOUT), 60))
	except (TypeError, ValueError):
		timeout = DEFAULT_OSMAND_TIMEOUT
	return url, timeout


def _send_osmand_position(params):
	url, timeout = _osmand_config()
	try:
		response = requests.get(url + "/?" + urlencode(params), timeout=timeout, allow_redirects=False)
	except requests.RequestException:
		frappe.local.response["http_status_code"] = 502
		frappe.throw(_("Traccar OsmAnd ingestion is temporarily unavailable."))
	content_type = response.headers.get("Content-Type", "").lower()
	body = response.content.lstrip().lower()
	if response.status_code != 200 or "text/html" in content_type or body.startswith((b"<!doctype html", b"<html")):
		frappe.local.response["http_status_code"] = 502
		frappe.throw(_("Traccar OsmAnd ingestion returned an invalid response."))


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
	issued = _utc_datetime(now_datetime()).replace(microsecond=0)
	expires = issued + timedelta(seconds=_authorization_seconds())
	payload = {"trip": trip, "driver": driver, "user": frappe.session.user, "issued_at": _utc_iso(issued), "expires_at": _utc_iso(expires)}
	return {"token": _encode_authorization(payload), "expires_at": payload["expires_at"]}


@frappe.whitelist(methods=["POST"])
def ingest_position(trip: str, latitude, longitude, authorization: str, accuracy=None, altitude=None, speed=None, captured_at=None):
	from .fleet_driver import _assigned_trip

	doc = _assigned_trip(trip)
	if doc.status not in ACTIVE_STATUSES:
		frappe.throw(_("GPS collection is only allowed during an active mission."), frappe.PermissionError)
	payload = _decode_authorization(authorization)
	captured = _utc_datetime(captured_at, external=True)
	issued = _utc_datetime(payload.get("issued_at"), external=True)
	expires = _utc_datetime(payload.get("expires_at"), external=True)
	if (
		payload.get("trip") != doc.name or payload.get("driver") != doc.driver
		or payload.get("user") != frappe.session.user or captured is None
		or issued is None or expires is None or not issued <= captured <= expires
	):
		frappe.throw(_("The GPS position is outside its authorized collection window."), frappe.PermissionError)
	context = _driver_context(doc.driver)
	if not context or not context[0].traccar_unique_id:
		frappe.throw(_("The driver's GPS device is not provisioned."))
	lat, lon = float(latitude), float(longitude)
	if not (-90 <= lat <= 90 and -180 <= lon <= 180):
		frappe.throw(_("Invalid GPS coordinates."))
	params = {"id": context[0].traccar_unique_id, "lat": lat, "lon": lon, "timestamp": _utc_iso(captured)}
	for key, value in (("accuracy", accuracy), ("altitude", altitude), ("speed", speed)):
		if value is not None:
			params[key] = value
	_send_osmand_position({k: v for k, v in params.items() if v not in (None, "")})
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
	start = _utc_datetime(window_start)
	end = _utc_datetime(now_datetime())
	if not start or start > end:
		return {"active": True, "trip": active.name, "position": None}
	query = {"deviceId": doc.traccar_device_id, "from": _utc_iso(start), "to": _utc_iso(end)}
	rows = _request("GET", "/api/positions?" + urlencode(query)) or []
	valid_rows = []
	for row in rows:
		fixed = _utc_datetime(row.get("fixTime"), external=True)
		if str(row.get("deviceId")) == str(doc.traccar_device_id) and fixed and start <= fixed <= end:
			valid_rows.append((fixed, row))
	if not valid_rows:
		return {"active": True, "trip": active.name, "position": None}
	position = max(valid_rows, key=lambda item: item[0])[1]
	return {"active": True, "trip": active.name, "position": {key: position.get(key) for key in ("latitude", "longitude", "fixTime", "accuracy", "speed")}}
