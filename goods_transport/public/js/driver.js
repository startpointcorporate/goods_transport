// Surfaces the Employee link requirement and outstanding advances on Driver.
frappe.ui.form.on("Driver", {
	refresh(frm) {
		if (frm.is_new()) return;

		if (!frm.doc.employee) {
			frm.dashboard.set_headline_alert(
				__("This Driver has no Employee record linked. Trip earnings cannot be paid through payroll until one is set."),
				"orange"
			);
		}

		frm.add_custom_button(__("Trip Earnings"), () => {
			frappe.set_route("List", "Driver Trip Earning", { driver: frm.doc.name });
		}, __("View"));

		frm.add_custom_button(__("Advance Recovery Status"), () => {
			frappe.set_route("query-report", "Driver Advance Recovery Status", { driver: frm.doc.name });
		}, __("View"));

		if (frm.doc.traccar_device_id) {
			frm.add_custom_button(__("Live GPS"), async () => {
				const { message } = await frappe.call("goods_transport.goods_transport.services.traccar.last_position", { driver: frm.doc.name });
				if (!message.active) return frappe.msgprint(__("This driver has no active mission."));
				if (!message.position) return frappe.msgprint(__("No GPS position has been received yet."));
				const p = message.position;
				const url = `https://www.openstreetmap.org/?mlat=${encodeURIComponent(p.latitude)}&mlon=${encodeURIComponent(p.longitude)}#map=16/${encodeURIComponent(p.latitude)}/${encodeURIComponent(p.longitude)}`;
				frappe.msgprint({ title: __("Live GPS · {0}", [message.trip]), message: `<p>${frappe.utils.escape_html(p.fixTime || "")}</p><p><a class="btn btn-primary" target="_blank" rel="noopener" href="${url}">${__("Open map")}</a></p>` });
			}, __("View"));
		}
	},
});
