frappe.pages["fleet-control-center"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Fleet Control Center"), single_column: true });
	wrapper.fleet_control = new FleetControl(page);
	$(wrapper).on("hide", () => wrapper.fleet_control.stop());
};

frappe.pages["fleet-control-center"].on_page_show = function (wrapper) { wrapper.fleet_control.start(); };

class FleetControl {
	constructor(page) {
		this.page = page;
		this.page.set_primary_action(__("Refresh"), () => this.refresh());
		this.status = $("<p>").attr("role", "status").appendTo(page.main);
		this.table = $("<div>").addClass("table-responsive mb-3").appendTo(page.main);
		this.canvas = $("<div>").css({ height: "min(58vh, 620px)", minHeight: "320px", background: "#edf2f6" }).appendTo(page.main);
	}

	start() {
		if (this.timer) return;
		this.active = true;
		this.refresh();
		this.timer = setInterval(() => this.refresh(), 5 * 60 * 1000);
	}

	stop() {
		this.active = false;
		clearInterval(this.timer);
		this.timer = null;
	}

	async refresh() {
		if (!this.active || this.loading) return;
		this.loading = true;
		this.status.text(__("Refreshing current missions…"));
		try {
			const data = await frappe.xcall("goods_transport.goods_transport.services.traccar.fleet_control_data", {}, "GET");
			if (!this.active) return;
			await this.render(data);
			if (!this.active) return;
			this.status.text(__("Updated {0}", [goods_transport.map_surface.liveTimestamp(data.refreshed_at)]));
		} catch {
			this.status.text(__("Fleet positions could not be refreshed."));
		} finally {
			this.loading = false;
		}
	}

	position(row, source) {
		const value = row[source + "_position"];
		return value ? [value.latitude, value.longitude, goods_transport.map_surface.liveTimestamp(value.fixTime)].join(" · ") : __("Unavailable");
	}

	async render(data) {
		await frappe.require(["leaflet.bundle.js", "leaflet.bundle.css", "/assets/goods_transport/js/map_surface.js"]);
		if (!this.active) return;
		const headings = ["Mission", "Customer", "Vehicle", "Driver", "Origin", "Destination", "Status", "Driver position", "Vehicle position"];
		const table = $("<table>").addClass("table table-bordered table-hover");
		$("<thead>").append($("<tr>").append(headings.map(label => $("<th>").text(__(label))))).appendTo(table);
		const body = $("<tbody>").appendTo(table);
		for (const row of data.missions) {
			const values = [row.name, row.customer, row.vehicle_license_plate || row.vehicle, row.driver_name || row.driver, row.origin, row.destination, __(row.status), this.position(row, "driver"), this.position(row, "vehicle")];
			const line = $("<tr>").append(values.map(value => $("<td>").text(value || "—"))).appendTo(body);
			line.css("cursor", "pointer").on("click", () => frappe.set_route("Form", "Transport Trip", row.name));
		}
		this.table.empty().append(table);
		if (this.map) this.map.remove();
		this.map = goods_transport.map_surface.create(this.canvas[0]);
		const markers = [];
		for (const row of data.missions) for (const source of ["driver", "vehicle"]) {
			const name = source === "driver" ? row.driver_name || row.driver : row.vehicle_license_plate || row.vehicle;
			const marker = goods_transport.map_surface.liveMarker(this.map, source, row[source + "_position"], name);
			if (marker) markers.push(marker);
		}
		if (markers.length) this.map.fitBounds(L.featureGroup(markers).getBounds(), { padding: [20, 20], maxZoom: 14 });
		else this.map.setView([-4.3, 13.5], 7);
	}
}
