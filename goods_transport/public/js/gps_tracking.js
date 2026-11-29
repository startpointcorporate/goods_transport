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
	const { message } = await frappe.call("goods_transport.goods_transport.services.traccar.last_position", args);
	if (!message.position) return frappe.msgprint(__("No GPS position has been received yet."));
	const p = message.position;
	const url = `https://www.openstreetmap.org/?mlat=${encodeURIComponent(p.latitude)}&mlon=${encodeURIComponent(p.longitude)}#map=16/${encodeURIComponent(p.latitude)}/${encodeURIComponent(p.longitude)}`;
	frappe.msgprint({ title: __("Live GPS"), message: `<p>${frappe.utils.escape_html(p.fixTime || "")}</p><p><a class="btn btn-primary" target="_blank" rel="noopener" href="${url}">${__("Open map")}</a></p>` });
};
