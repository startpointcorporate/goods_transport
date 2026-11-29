frappe.provide("goods_transport.map_surface");

goods_transport.map_surface.create = function (container, onTileError) {
	const map = L.map(container, { maxZoom: 19 });
	const tiles = frappe.boot.goods_transport_map_tiles || {};
	const attribution = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>';
	const layer = L.tileLayer(tiles.url || "https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
		maxZoom: 19,
		attribution: attribution + (tiles.attribution ? " · " + frappe.utils.escape_html(tiles.attribution) : ""),
		referrerPolicy: "strict-origin-when-cross-origin",
		updateWhenIdle: true,
	});
	if (onTileError) layer.on("tileerror", onTileError);
	layer.addTo(map);
	return map;
};

goods_transport.map_surface.path = function (map, coordinates, style) {
	return L.polyline(coordinates.map(([lon, lat]) => [lat, lon]), style).addTo(map);
};

goods_transport.map_surface.liveTimestamp = function (value) {
	const timestamp = new Date(value);
	if (!value || Number.isNaN(timestamp.getTime())) return "";
	return new Intl.DateTimeFormat(undefined, {
		dateStyle: "short", timeStyle: "medium", timeZone: frappe.boot.time_zone?.user || undefined,
	}).format(timestamp);
};

goods_transport.map_surface.liveMarker = function (map, source, position, name) {
	if (!position) return null;
	const symbol = source === "driver" ? "👤" : "🚚";
	const label = [source === "driver" ? __("Driver") : __("Vehicle"), name,
		goods_transport.map_surface.liveTimestamp(position.fixTime)].filter(Boolean).join(" · ");
	const popup = document.createElement("span");
	popup.textContent = label;
	return L.marker([position.latitude, position.longitude], {
		title: label, icon: L.divIcon({ className: "goods-transport-live-gps", html: symbol, iconSize: [32, 32] }),
	}).bindPopup(popup).addTo(map);
};
