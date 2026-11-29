import assert from "node:assert/strict"
import { readFile } from "node:fs/promises"
import test from "node:test"

const apiSource = await readFile(new URL("../hrms_mobile/fleetApi.js", import.meta.url), "utf8")
const gpsSource = await readFile(new URL("../hrms_mobile/fleetGps.js", import.meta.url), "utf8")
const pythonSource = await readFile(new URL("../goods_transport/goods_transport/services/traccar.py", import.meta.url), "utf8")

test("GPS client and Python service share the Traccar ingestion contract", () => {
	assert.match(apiSource, /goods_transport\.goods_transport\.services\.traccar\./)
	assert.match(gpsSource, /postTraccarData\("ingest_position", value\)/)
	assert.match(pythonSource, /@frappe\.whitelist\(methods=\["POST"\]\)\s+def ingest_position\(/)
	assert.match(gpsSource, /authorization: authorization\.token/)
	assert.match(pythonSource, /issued <= captured <= expires/)
	assert.match(pythonSource, /_utc_datetime\(captured_at, external=True\)/)
	assert.match(pythonSource, /goods_transport_traccar_osmand_url/)
	assert.match(pythonSource, /allow_redirects=False/)
	assert.match(pythonSource, /_send_osmand_position\(/)
	assert.doesNotMatch(pythonSource, /requests\.get\([^\n]+auth=/)
})

test("GPS collection expires offline and renews only from a server mission response", () => {
	assert.match(gpsSource, /authorizationExpired\(authorization\)/)
	assert.match(gpsSource, /setTimeout\(stopFleetGps, delay\)/)
	assert.match(gpsSource, /authorization\?\.token === currentAuthorization/)
})

test("Traccar position lookup is device and mission-window bounded", () => {
	assert.match(pythonSource, /query = \{"deviceId": doc\.traccar_device_id, "from": _utc_iso\(start\), "to": _utc_iso\(end\)\}/)
	assert.match(pythonSource, /_utc_datetime\(row\.get\("fixTime"\), external=True\)/)
	assert.match(pythonSource, /start <= fixed <= end/)
	assert.match(pythonSource, /str\(row\.get\("deviceId"\)\) != str\(device_id\)/)
})
