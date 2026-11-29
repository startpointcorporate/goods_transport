import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { runInNewContext } from "node:vm";

const python = await readFile(new URL("../goods_transport/goods_transport/services/traccar.py", import.meta.url), "utf8");
const page = await readFile(new URL("../goods_transport/goods_transport/page/fleet_control_center/fleet_control_center.js", import.meta.url), "utf8");

test("server targets authorized mission devices before requesting positions", () => {
	assert.match(python, /frappe\.get_list\([\s\S]*ACTIVE_STATUSES/);
	assert.match(python, /"\/api\/devices\?" \+ urlencode\(\{"id": device_id\}\)/);
	assert.match(python, /_device_belongs_to_driver/);
	assert.match(python, /_device_belongs_to_vehicle/);
	assert.match(python, /site_id[\s\S]*_latest_position\(device_id, query, start, end\)/);
	assert.doesNotMatch(python, /_request\("GET", "\/api\/devices"\)/);
});

test("visible page refreshes manually and every five minutes, without overlap or hidden polling", async () => {
	const wrapper = {};
	const listeners = {};
	let interval, tick, manual, requests = 0, finish;
	const element = {
		attr() { return this; }, appendTo() { return this; }, addClass() { return this; },
		css() { return this; }, text() { return this; },
		on(event, callback) { listeners[event] = callback; return this; },
	};
	const frappe = {
		pages: { "fleet-control-center": {} },
		ui: { make_app_page: () => ({ set_primary_action: (_label, cb) => { manual = cb; } }) },
		datetime: { str_to_user: (value) => value },
		xcall: async () => { requests++; return new Promise(resolve => { finish = resolve; }); },
	};
	runInNewContext(page, {
		frappe, goods_transport: { map_surface: { liveTimestamp: (value) => value } }, $: () => element, __: (value) => value,
		setInterval: (callback, ms) => { tick = callback; interval = ms; return 1; },
		clearInterval: () => { interval = null; },
	});
	const hooks = frappe.pages["fleet-control-center"];
	hooks.on_page_load(wrapper);
	wrapper.fleet_control.render = async () => {};
	hooks.on_page_show(wrapper);
	assert.equal(interval, 300000);
	assert.equal(requests, 1);
	await manual();
	assert.equal(requests, 1);
	finish({ refreshed_at: "now" });
	await new Promise(setImmediate);
	const refresh = tick();
	assert.equal(requests, 2);
	finish({ refreshed_at: "now" });
	await new Promise(setImmediate);
	await refresh;
	const last = manual();
	assert.equal(requests, 3);
	listeners.hide();
	assert.equal(interval, null);
	await tick();
	assert.equal(requests, 3);
	finish({ refreshed_at: "now" });
	await last;
});

test("Traccar ISO timestamps keep hours, minutes and seconds in both GPS views", async () => {
	const source = await readFile(new URL("../goods_transport/public/js/map_surface.js", import.meta.url), "utf8");
	const goods_transport = { map_surface: {} };
	runInNewContext(source, { goods_transport, frappe: { provide() {}, boot: { time_zone: { user: "UTC" } } } });
	assert.match(goods_transport.map_surface.liveTimestamp("2026-11-29T10:26:42Z"), /10:26:42/);
});
