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
})
