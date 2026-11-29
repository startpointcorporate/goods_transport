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

from goods_transport.patches.v1_3.add_trip_gps_unique_index import POSITION_UNIQUE_KEY
from frappe import _
from frappe.integrations.utils import make_get_request, make_post_request
from frappe.permissions import get_user_permissions
from frappe.utils import get_datetime, get_system_timezone, now_datetime

ACTIVE_STATUSES = {"In Transit", "Arrived", "Unloading"}
DEFAULT_AUTHORIZATION_SECONDS = 300
DEFAULT_OSMAND_PORT = 5055
DEFAULT_OSMAND_TIMEOUT = 10
GPS_MODELS = {
	"Teltonika FMB920": ("teltonika", 5027), "Teltonika FMC920": ("teltonika", 5027),
	"Teltonika FMC130": ("teltonika", 5027), "Teltonika FMC150": ("teltonika", 5027),
	"Teltonika FMC640": ("teltonika", 5027), "Teltonika FMB125": ("teltonika", 5027),
	"Teltonika FMB130": ("teltonika", 5027), "Queclink GV300": ("gl200", 5004),
	"Queclink GV300W": ("gl200", 5004), "Concox GT06N": ("gt06", 5023),
	"Meitrack T622": ("meitrack", 5020), "Sinotrack ST-901": ("h02", 5013),
	"Ruptela Smart5": ("ruptela", 5046), "Ruptela Pro5": ("ruptela", 5046),
	"Ruptela HCV5": ("ruptela", 5046), "Coban GPS303": ("gps103", 5001),
	"Coban GPS306": ("gps103", 5001),
}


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


def _technical_admin():
	return frappe.session.user == "Administrator" or "System Manager" in frappe.get_roles()


def _vehicle_context(name):
	return frappe.db.get_value(
		"Vehicle", name, ["name", "license_plate", "company", "gps_model", "gps_imei", "traccar_device_id", "gps_provisioning_status"],
		as_dict=True,
	)


def validate_vehicle_gps(doc, method=None):
	before = doc.get_doc_before_save()
	protected = ("gps_model", "gps_imei", "traccar_device_id", "gps_provisioning_status")
	defaults = {"gps_provisioning_status": "Not Configured"}
	if not _technical_admin() and any(
		(doc.get(field) or None) != ((before.get(field) if before else defaults.get(field)) or None)
		for field in protected
	):
		frappe.throw(_("Only Administrator or System Manager can change vehicle GPS fields."), frappe.PermissionError)
	if doc.gps_model and doc.gps_model not in GPS_MODELS:
		frappe.throw(_("Select a GPS model from the IT France catalogue."))
	if bool(doc.gps_model) != bool(doc.gps_imei):
		frappe.throw(_("GPS model and IMEI must be provided together."))
	if doc.gps_imei and not re.fullmatch(r"[0-9]{14,17}", doc.gps_imei):
		frappe.throw(_("GPS IMEI must contain 14 to 17 digits."))


def _device_belongs_to_vehicle(device, vehicle, company):
	attributes = device.get("attributes") or {}
	return (
		attributes.get("vehicle_id") == vehicle
		and attributes.get("tenant_id") == company
		and attributes.get("site_id") == frappe.local.site
	)


def provision_vehicle(doc, method=None):
	if not _configured():
		return
	vehicle = _vehicle_context(doc.name)
	if not vehicle or not vehicle.gps_model or not vehicle.gps_imei or not vehicle.company:
		return
	existing = _request("GET", "/api/devices?" + urlencode({"uniqueId": vehicle.gps_imei})) or []
	if existing and not _device_belongs_to_vehicle(existing[0], vehicle.name, vehicle.company):
		frappe.db.set_value("Vehicle", vehicle.name, "gps_provisioning_status", "Error", update_modified=False)
		frappe.throw(_("This IMEI belongs to another Traccar device. It was not reassigned."))
	device = existing[0] if existing else _request("POST", "/api/devices", {
		"name": vehicle.name, "uniqueId": vehicle.gps_imei,
		"model": vehicle.gps_model, "category": "truck",
		"attributes": {"tenant_id": vehicle.company, "site_id": frappe.local.site, "vehicle_id": vehicle.name},
	})
	device_id = str(device.get("id") or "")
	if not device_id:
		frappe.throw(_("Traccar did not return a device identifier."))
	# An older job can return after the IMEI has been edited.
	current = frappe.get_doc("Vehicle", vehicle.name, for_update=True)
	if any(current.get(field) != vehicle.get(field) for field in ("gps_model", "gps_imei", "company")):
		return
	if current.traccar_device_id != device_id:
		record_device_change("Vehicle", vehicle.name, vehicle.company, device_id)
	frappe.db.set_value("Vehicle", vehicle.name, {
		"traccar_device_id": device_id, "gps_provisioning_status": "Provisioned",
	}, update_modified=False)


def schedule_vehicle_provisioning(doc, method=None):
	before = doc.get_doc_before_save()
	changed = not before or any(doc.get(field) != before.get(field) for field in ("gps_imei", "company"))
	if changed and before and before.traccar_device_id:
		record_device_change("Vehicle", doc.name, before.company, None)
		frappe.db.set_value("Vehicle", doc.name, "traccar_device_id", None, update_modified=False)
	if not doc.gps_model or not doc.gps_imei or not doc.company or not _configured():
		if changed and before and before.traccar_device_id:
			frappe.db.set_value("Vehicle", doc.name, "gps_provisioning_status", "Not Configured", update_modified=False)
		return
	if changed or not doc.traccar_device_id or before.gps_model != doc.gps_model:
		frappe.db.set_value("Vehicle", doc.name, "gps_provisioning_status", "Pending", update_modified=False)
		frappe.enqueue(provision_vehicle, doc=frappe._dict(name=doc.name), enqueue_after_commit=True)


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
		if driver.traccar_device_id != device_id:
			record_device_change("Driver", driver.name, employee.company, device_id)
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
	allowed = {row["doc"] for row in get_user_permissions(frappe.session.user).get("Company", ()) if row.get("applicable_for") in (None, "", "Driver")}
	if allowed and company not in allowed:
		frappe.throw(_("Not permitted."), frappe.PermissionError)


@frappe.whitelist(methods=["GET"])
def last_position(driver: str = None, vehicle: str = None):
	if vehicle:
		doc = _vehicle_context(vehicle)
		if not doc or not frappe.has_permission("Vehicle", "read", vehicle):
			frappe.throw(_("Not permitted."), frappe.PermissionError)
		allowed = {row["doc"] for row in get_user_permissions(frappe.session.user).get("Company", ()) if row.get("applicable_for") in (None, "", "Vehicle")}
		if allowed and doc.company not in allowed:
			frappe.throw(_("Not permitted."), frappe.PermissionError)
		if not doc.traccar_device_id:
			return {"active": True, "position": None}
		query = {"deviceId": doc.traccar_device_id}
		return {"active": True, "position": _latest_position(doc.traccar_device_id, query)}
	context = _driver_context(driver)
	if not context:
		frappe.throw(_("Driver not found."))
	doc, employee = context
	_assert_driver_access(doc.name, employee.company)
	active = frappe.db.get_value(
		"Transport Trip", {"driver": doc.name, "company": employee.company, "docstatus": 1, "status": ["in", list(ACTIVE_STATUSES)]},
		["name", "departure_time"], as_dict=True,
	)
	if not active or not doc.traccar_device_id:
		return {"active": False}
	start = _utc_datetime(active.departure_time)
	end = _utc_datetime(now_datetime())
	if not start or not end or start > end:
		return {"active": True, "trip": active.name, "position": None}
	query = {"deviceId": doc.traccar_device_id, "from": _utc_iso(start), "to": _utc_iso(end)}
	return {"active": True, "trip": active.name, "position": _latest_position(doc.traccar_device_id, query, start, end)}


def _latest_position(device_id, query, start=None, end=None):
	rows = _request("GET", "/api/positions?" + urlencode(query)) or []
	latest, latest_time = None, None
	for row in rows:
		fixed = _utc_datetime(row.get("fixTime"), external=True)
		if str(row.get("deviceId")) != str(device_id) or not fixed:
			continue
		if start is not None and not start <= fixed <= end:
			continue
		if latest_time is None or fixed > latest_time:
			latest, latest_time = row, fixed
	if latest is None:
		return None
	return {key: latest.get(key) for key in ("latitude", "longitude", "fixTime", "accuracy", "speed")}


def _targeted_devices(device_ids):
	"""Load only requested Traccar devices; never enumerate the global catalogue."""
	ids = sorted({str(device_id) for device_id in device_ids if device_id})
	if not ids:
		return {}
	query = urlencode([("id", device_id) for device_id in ids])
	return {str(row.get("id")): row for row in (_request("GET", "/api/devices?" + query) or []) if str(row.get("id")) in ids}


def _latest_positions(device_ids, start, end):
	ids = sorted({str(device_id) for device_id in device_ids if device_id})
	if not ids or not start or not end or start > end:
		return {}
	query = [("deviceId", device_id) for device_id in ids]
	query.extend((("from", _utc_iso(start)), ("to", _utc_iso(end))))
	rows = _request("GET", "/api/positions?" + urlencode(query)) or []
	latest = {}
	for row in rows:
		device_id = str(row.get("deviceId"))
		fixed = _utc_datetime(row.get("fixTime"), external=True)
		if device_id not in ids or not fixed or not start <= fixed <= end:
			continue
		if device_id not in latest or fixed > latest[device_id][0]:
			latest[device_id] = (fixed, {key: row.get(key) for key in ("latitude", "longitude", "fixTime", "accuracy", "speed")})
	return {device_id: value[1] for device_id, value in latest.items()}


def _trip_customer(trip):
	row = frappe.db.get_value("Bilty", {"transport_trip": trip, "docstatus": ["!=", 2]}, ["customer", "customer_name"], as_dict=True)
	return (row.customer_name or row.customer) if row else None


@frappe.whitelist(methods=["GET"])
def trip_live_positions(trip):
	doc = frappe.get_doc("Transport Trip", trip)
	doc.check_permission("read")
	result = {"driver": None, "vehicle": None}
	if doc.docstatus != 1 or doc.status not in ACTIVE_STATUSES or not doc.departure_time:
		return result
	driver = _driver_context(doc.driver) if doc.driver else None
	vehicle = _vehicle_context(doc.vehicle) if doc.vehicle else None
	ids = {
		"driver": str(driver[0].traccar_device_id or "") if driver and driver[1].company == doc.company else "",
		"vehicle": str(vehicle.traccar_device_id or "") if vehicle and vehicle.company == doc.company else "",
	}
	devices = _targeted_devices(ids.values())
	authorized = set()
	if ids["driver"] in devices and _device_belongs_to_driver(devices[ids["driver"]], doc.driver, doc.company):
		authorized.add(ids["driver"])
	if ids["vehicle"] in devices and _device_belongs_to_vehicle(devices[ids["vehicle"]], doc.vehicle, doc.company):
		authorized.add(ids["vehicle"])
	start, end = _utc_datetime(doc.departure_time), _utc_datetime(now_datetime())
	positions = _latest_positions(authorized, start, end)
	for source in result:
		result[source] = positions.get(ids[source]) if ids[source] in authorized else None
	return result


@frappe.whitelist(methods=["GET"])
def fleet_control_data():
	"""Return current, readable missions and targeted live positions for this site."""
	trips = frappe.get_list(
		"Transport Trip",
		filters={"docstatus": 1, "status": ["in", sorted(ACTIVE_STATUSES)]},
		fields=["name", "company", "status", "vehicle", "vehicle_license_plate", "driver", "driver_name", "origin", "destination", "departure_time"],
		order_by="departure_time asc, name asc",
		limit_page_length=0,
	)
	contexts, requested = [], set()
	for trip in trips:
		if not trip.vehicle or not trip.driver or not trip.departure_time:
			continue
		driver = _driver_context(trip.driver)
		vehicle = _vehicle_context(trip.vehicle)
		if not driver or driver[1].company != trip.company or not vehicle or vehicle.company != trip.company:
			continue
		devices = {"driver": str(driver[0].traccar_device_id or ""), "vehicle": str(vehicle.traccar_device_id or "")}
		requested.update(value for value in devices.values() if value)
		contexts.append((trip, devices))
	devices = _targeted_devices(requested)
	authorized = set()
	for trip, ids in contexts:
		if ids["driver"] and ids["driver"] in devices and _device_belongs_to_driver(devices[ids["driver"]], trip.driver, trip.company):
			authorized.add(ids["driver"])
		if ids["vehicle"] and ids["vehicle"] in devices and _device_belongs_to_vehicle(devices[ids["vehicle"]], trip.vehicle, trip.company):
			authorized.add(ids["vehicle"])
	end = _utc_datetime(now_datetime())
	starts = [_utc_datetime(trip.departure_time) for trip, _ids in contexts]
	starts = [value for value in starts if value]
	positions = _latest_positions(authorized, min(starts) if starts else None, end)
	result = []
	for trip, ids in contexts:
		start = _utc_datetime(trip.departure_time)
		row = {key: trip.get(key) for key in ("name", "status", "vehicle", "vehicle_license_plate", "driver", "driver_name", "origin", "destination")}
		row["customer"] = _trip_customer(trip.name)
		for source in ("driver", "vehicle"):
			position = positions.get(ids[source]) if ids[source] in authorized else None
			fixed = _utc_datetime(position.get("fixTime"), external=True) if position else None
			row[source + "_position"] = position if start and fixed and start <= fixed <= end else None
		result.append(row)
	return {"missions": result, "refreshed_at": _utc_iso(end)}


def schedule_trip_position_import(trip, full=False, reconcile=False):
	frappe.enqueue(import_trip_positions, trip=trip, full=full, reconcile=reconcile, enqueue_after_commit=True)


ASSIGNMENT = "Transport Trip GPS Assignment"


def _trip_sources(doc):
	for row in frappe.get_all(
		ASSIGNMENT, filters={"transport_trip": doc.name, "company": doc.company},
		fields=["source", "traccar_device_id", "driver", "vehicle", "assigned_from", "assigned_to"],
		order_by="assigned_from asc, name asc",
	):
		yield row.source, row.traccar_device_id, row.driver, row.vehicle, row.assigned_from, row.assigned_to


def _current_trip_devices(doc):
	driver = _driver_context(doc.driver) if doc.driver else None
	vehicle = _vehicle_context(doc.vehicle) if doc.vehicle else None
	return {
		"Driver": (doc.driver, driver[0].traccar_device_id if driver and driver[1].company == doc.company else None),
		"Vehicle": (doc.vehicle, vehicle.traccar_device_id if vehicle and vehicle.company == doc.company else None),
	}


def _open_trip_devices(doc):
	assignment = frappe.qb.DocType(ASSIGNMENT)
	return (
		frappe.qb.from_(assignment)
		.select(assignment.name, assignment.source, assignment.driver, assignment.vehicle,
			assignment.traccar_device_id, assignment.assigned_from)
		.where((assignment.transport_trip == doc.name) & (assignment.company == doc.company) & assignment.assigned_to.isnull())
		.for_update()
		.run(as_dict=True)
	)


def capture_trip_devices(doc, at, *, close=False, devices=None):
	"""Update assignments while the caller holds the mission row lock."""
	if not at:
		return
	devices = {} if close else (_current_trip_devices(doc) if devices is None else devices)
	active = _open_trip_devices(doc)
	for row in active:
		if not close and row.source not in devices:
			continue
		entity, device_id = devices.get(row.source, (None, None))
		if (entity, str(device_id)) == (row.get(row.source.lower()), row.traccar_device_id):
			del devices[row.source]
			continue
		frappe.db.set_value(ASSIGNMENT, row.name, "assigned_to", max(at, row.assigned_from))
	for source, (entity, device_id) in devices.items():
		if device_id:
			frappe.get_doc({
				"doctype": ASSIGNMENT, "transport_trip": doc.name, "company": doc.company,
				"source": source, source.lower(): entity, "traccar_device_id": str(device_id), "assigned_from": at,
			}).insert(ignore_permissions=True)


def record_device_change(source, entity, company, device_id):
	if not company:
		return
	filters = {
		source.lower(): entity, "company": company,
		"status": ["in", sorted(ACTIVE_STATUSES | {"Vehicle Assigned", "At Loading Point", "Loaded"})], "docstatus": 1,
	}
	for name in frappe.get_all("Transport Trip", filters=filters, pluck="name", order_by="name"):
		trip = frappe.get_doc("Transport Trip", name, for_update=True)
		if trip.docstatus == 1 and trip.status in ACTIVE_STATUSES and trip.company == company and trip.get(source.lower()) == entity and trip.departure_time:
			capture_trip_devices(trip, now_datetime(), devices={source: (entity, device_id)})


def import_trip_positions(trip, full=False, reconcile=False):
	doc = frappe.get_doc("Transport Trip", trip)
	start = _utc_datetime(doc.departure_time)
	full = full or doc.status in {"Delivered", "Settled", "Closed"}
	end = _utc_datetime(doc.completion_time if full else now_datetime())
	if not start or not end or start > end:
		result = {"status": "Skipped", "imported": 0, "reason": "missing actual period"}
		frappe.db.set_value("Transport Trip", trip, {"gps_import_status": result["status"], "gps_imported_at": now_datetime(), "gps_import_result": json.dumps(result)}, update_modified=False)
		return result
	pending, errors = [], []
	for source, device_id, driver, vehicle, assigned_from, assigned_to in _trip_sources(doc):
		try:
			source_start = max(start, _utc_datetime(assigned_from) or start)
			source_end = min(end, _utc_datetime(assigned_to) or end)
			if not full and not reconcile:
				cursor = frappe.db.get_value(
					"Transport Trip GPS Position",
					{"transport_trip": trip, "source": source, "traccar_device_id": str(device_id)},
					"fix_time", order_by="fix_time desc",
				)
				if cursor:
					# GPS fix times are stored in UTC. Include the cursor for simultaneous fixes.
					source_start = max(source_start, get_datetime(cursor).replace(tzinfo=timezone.utc))
			if source_start > source_end:
				continue
			rows = _request("GET", "/api/positions?" + urlencode({"deviceId": device_id, "from": _utc_iso(source_start), "to": _utc_iso(source_end)})) or []
			positions = []
			for row in rows:
				fixed = _utc_datetime(row.get("fixTime"), external=True)
				if str(row.get("deviceId")) == str(device_id) and fixed and source_start <= fixed <= source_end:
					positions.append((fixed, row))
			for fixed, row in positions:
				position_id = str(row.get("id") or "")
				if position_id:
					pending.append({
						"doctype": "Transport Trip GPS Position", "transport_trip": trip, "company": doc.company,
						"source": source, "driver": driver, "vehicle": vehicle, "traccar_device_id": str(device_id),
						"traccar_position_id": position_id, "fix_time": fixed.replace(tzinfo=None), "latitude": row.get("latitude"),
						"longitude": row.get("longitude"), "speed": row.get("speed"), "accuracy": row.get("accuracy"),
						"metadata": json.dumps(row.get("attributes") or {}, separators=(",", ":"), sort_keys=True),
					})
		except Exception as exc:
			errors.append(f"{source}: {exc}")
	imported = 0
	# All concurrent import modes acquire unique keys in the same order.
	for position in sorted(pending, key=lambda row: row["traccar_position_id"]):
		try:
			frappe.get_doc(position).insert(ignore_permissions=True)
			imported += 1
		except frappe.UniqueValidationError as exc:
			# Frappe preserves the original MariaDB exception as its third argument.
			detail = str(exc.args[2]) if len(exc.args) == 3 else ""
			key = re.search(r"for key '([^']+)'", detail)
			if not key or key[1].rsplit(".", 1)[-1] != POSITION_UNIQUE_KEY:
				raise
	result = {"status": "Partial" if errors else "Completed", "imported": imported, "errors": errors}
	frappe.db.set_value("Transport Trip", trip, {"gps_import_status": result["status"], "gps_imported_at": now_datetime(), "gps_import_result": json.dumps(result)}, update_modified=False)
	return result


@frappe.whitelist(methods=["POST"])
def reconcile_trip_positions(trip):
	doc = frappe.get_doc("Transport Trip", trip)
	doc.check_permission("write")
	schedule_trip_position_import(doc.name, full=doc.status in {"Delivered", "Settled", "Closed"}, reconcile=True)
	return {"queued": True}


@frappe.whitelist(methods=["GET"])
def trip_map_data(trip):
	doc = frappe.get_doc("Transport Trip", trip)
	doc.check_permission("read")
	rows = frappe.get_all("Transport Trip GPS Position", filters={"transport_trip": trip},
		fields=["source", "fix_time", "latitude", "longitude", "driver", "vehicle"], order_by="fix_time asc")
	return {"driver": [row for row in rows if row.source == "Driver"], "vehicle": [row for row in rows if row.source == "Vehicle"]}


def gps_position_query(user=None):
	user = user or frappe.session.user
	if user == "Administrator" or "System Manager" in frappe.get_roles(user):
		return None
	return "`tabTransport Trip GPS Position`.`transport_trip` in (select name from `tabTransport Trip` where company in (select for_value from `tabUser Permission` where user=%s and allow='Company'))" % frappe.db.escape(user)


def gps_position_permission(doc, ptype="read", user=None):
	return frappe.has_permission("Transport Trip", ptype, doc.transport_trip, user=user)


def gps_assignment_query(user=None):
	condition = gps_position_query(user)
	return condition.replace("Transport Trip GPS Position", "Transport Trip GPS Assignment") if condition else None


def gps_assignment_permission(doc, ptype="read", user=None):
	return frappe.has_permission("Transport Trip", ptype, doc.transport_trip, user=user)
