import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const python = await readFile(new URL("../goods_transport/goods_transport/services/traccar.py", import.meta.url), "utf8");
const page = await readFile(new URL("../goods_transport/goods_transport/page/fleet_control_center/fleet_control_center.js", import.meta.url), "utf8");

test("server targets authorized mission devices before requesting positions", () => {
	assert.match(python, /frappe\.get_list\([\s\S]*ACTIVE_STATUSES/);
	assert.match(python, /_targeted_devices\(requested\)/);
	assert.match(python, /_device_belongs_to_driver/);
	assert.match(python, /_device_belongs_to_vehicle/);
	assert.match(python, /_latest_positions\(authorized/);
	assert.doesNotMatch(python, /_request\("GET", "\/api\/devices"\)/);
});

test("page refreshes every five minutes, stops when hidden, and prevents overlap", () => {
	assert.match(page, /5 \* 60 \* 1000/);
	assert.match(page, /on_page_hide[\s\S]*\.stop\(\)/);
	assert.match(page, /if \(this\.loading\) return/);
	assert.match(page, /clearInterval\(this\.timer\)/);
	assert.match(page, /if \(!this\.active\) return/);
});
