frappe.ui.form.on("Transport Trip", {
	refresh(frm) {
		if (frm.doc.__islocal || frm.doc.docstatus !== 1) return;
		if (frm.perm[0]?.write) frm.add_custom_button(__("Retrieve GPS positions"), async () => {
			await frappe.call({
				method: "goods_transport.goods_transport.services.traccar.reconcile_trip_positions",
				args: { trip: frm.doc.name }, freeze: true,
			});
			frappe.show_alert({ message: __("GPS reconciliation queued."), indicator: "green" });
		}, __("Actions"));
		frm.add_custom_button(__("GPS route map"), async () => {
			const [{ message: actual }, plannedResult, liveResult] = await Promise.all([
				frappe.call({ method: "goods_transport.goods_transport.services.traccar.trip_map_data", type: "GET", args: { trip: frm.doc.name } }),
				frappe.call({ method: "goods_transport.goods_transport.services.fleet_map.mission", type: "GET", args: { trip_name: frm.doc.name } }).catch(() => null),
				frappe.call({ method: "goods_transport.goods_transport.services.traccar.trip_live_positions", type: "GET", args: { trip: frm.doc.name } }),
			]);
			const mission = plannedResult?.message;
			const live = liveResult.message;
			await frappe.require(["leaflet.bundle.js", "leaflet.bundle.css", "/assets/goods_transport/js/map_surface.js"]);
			const dialog = new frappe.ui.Dialog({ title: __("Mission GPS route"), size: "extra-large", fields: [{ fieldname: "map", fieldtype: "HTML" }] });
			const canvas = $("<div>").css({ height: "420px", background: "#edf2f6" }).appendTo(dialog.fields_dict.map.$wrapper);
			$("<p>").text(__("Blue: planned route · Green: driver · Orange: vehicle")).appendTo(dialog.fields_dict.map.$wrapper);
			dialog.show();
			const map = goods_transport.map_surface.create(canvas[0]);
			const layers = [];
			const planned = mission?.routes?.truck || mission?.routes?.car;
			if (planned?.geometry?.coordinates?.length) layers.push(goods_transport.map_surface.path(map, planned.geometry.coordinates, { color: "#1765ab", weight: 4, dashArray: "5,5" }));
			for (const [source, color] of [["driver", "#27834a"], ["vehicle", "#d77612"]]) {
				const coordinates = (actual[source] || []).map(row => [row.longitude, row.latitude]);
				if (coordinates.length === 1) layers.push(L.circleMarker([coordinates[0][1], coordinates[0][0]], { color }).addTo(map));
				if (coordinates.length > 1) layers.push(goods_transport.map_surface.path(map, coordinates, { color, weight: 5 }));
				const position = live?.[source + "_position"];
				if (position) {
					const symbol = source === "driver" ? "●" : "▣";
					const label = [source === "driver" ? __("Driver") : __("Vehicle"), frappe.datetime.str_to_user(position.fixTime)].join(" · ");
					layers.push(L.marker([position.latitude, position.longitude], { title: label, icon: L.divIcon({ className: "", html: `<span style="font-size:24px;color:${color}">${symbol}</span>` }) }).bindPopup($("<span>").text(label)[0]).addTo(map));
				}
			}
			if (layers.length) map.fitBounds(L.featureGroup(layers).getBounds(), { padding: [20, 20] });
			else $("<p>").text(__("No planned or imported GPS positions are available.")).appendTo(dialog.fields_dict.map.$wrapper);
		}, __("View"));
	},
});
