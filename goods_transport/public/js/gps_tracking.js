frappe.ui.form.on("Vehicle", {
	refresh(frm) {
		const technical = frappe.session.user === "Administrator" || frappe.user.has_role("System Manager");
		for (const field of ["gps_model", "gps_imei"]) frm.set_df_property(field, "read_only", !technical);
		if (!frm.is_new() && frm.doc.traccar_device_id) {
			frm.add_custom_button(__("Live GPS"), () => goods_transport_gps.show_last_position({ vehicle: frm.doc.name }), __("View"));
		}
	},
});

frappe.provide("goods_transport_gps");
goods_transport_gps.show_last_position = async function (args) {
	const { message } = await frappe.call({
		method: "goods_transport.goods_transport.services.traccar.last_position", type: "GET", args,
	});
	if (!message.active) return frappe.msgprint(__("No active GPS mission."));
	if (!message.position) return frappe.msgprint(__("No GPS position has been received yet."));
	await frappe.require(["leaflet.bundle.js", "leaflet.bundle.css", "/assets/goods_transport/js/map_surface.js"]);
	const dialog = new frappe.ui.Dialog({
		title: __("Live GPS"), size: "large", fields: [{ fieldname: "map", fieldtype: "HTML" }],
	});
	const { latitude, longitude, fixTime } = message.position;
	const wrapper = dialog.fields_dict.map.$wrapper;
	$("<p>").text(fixTime || "").appendTo(wrapper);
	const canvas = $("<div>").css("height", "360px").appendTo(wrapper);
	dialog.$wrapper.one("shown.bs.modal", () => {
		const map = goods_transport.map_surface.create(canvas[0]).setView([latitude, longitude], 16);
		L.marker([latitude, longitude]).addTo(map);
		dialog.$wrapper.one("hidden.bs.modal", () => map.remove());
	});
	dialog.show();
};
