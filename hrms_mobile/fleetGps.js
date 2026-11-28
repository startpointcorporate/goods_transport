import { postTraccarData } from "./fleetApi"
import { fleetStorageIndex, fleetVaultUnlocked, openFleetData, sealFleetData } from "./fleetVault"
import { gpsActiveStatuses } from "./missionFlow.mjs"

export { gpsActiveStatuses }
const databaseName = "goods-transport-fleet-gps-v1"
const purpose = "goods-transport:fleet-gps:v1"
let watchId = null
let currentTrip = null

function store(mode = "readonly") {
	return new Promise((resolve, reject) => {
		const request = indexedDB.open(databaseName, 1)
		request.onupgradeneeded = () => request.result.createObjectStore("positions", { keyPath: "key" })
		request.onsuccess = () => resolve(request.result.transaction("positions", mode).objectStore("positions"))
		request.onerror = () => reject(request.error)
	})
}

async function all() {
	const source = await store()
	return new Promise((resolve, reject) => {
		const request = source.getAll()
		request.onsuccess = () => resolve(request.result)
		request.onerror = () => reject(request.error)
	})
}

async function change(action, value) {
	const source = await store("readwrite")
	return new Promise((resolve, reject) => {
		const request = source[action](value)
		request.onsuccess = () => resolve()
		request.onerror = () => reject(request.error)
	})
}

async function capture(position, trip) {
	if (!fleetVaultUnlocked() || trip !== currentTrip) return
	const value = { trip, latitude: position.coords.latitude, longitude: position.coords.longitude,
		accuracy: position.coords.accuracy, altitude: position.coords.altitude, speed: position.coords.speed,
		captured_at: new Date(position.timestamp).toISOString() }
	const key = await fleetStorageIndex([trip, value.captured_at, value.latitude, value.longitude])
	await change("put", { key, ...(await sealFleetData(value, purpose)) })
	if (navigator.onLine) void flushFleetGps(new Set([trip]))
}

export async function flushFleetGps(activeTrips = null) {
	if (!navigator.onLine || !fleetVaultUnlocked()) return
	for (const record of await all()) {
		const value = await openFleetData(record, purpose)
		if (activeTrips && !activeTrips.has(value.trip)) {
			await change("delete", record.key)
			continue
		}
		try {
			await postTraccarData("ingest_position", value)
			await change("delete", record.key)
		} catch (error) {
			if ([403, 417].includes(error.status)) await change("delete", record.key)
			else break
		}
	}
}

export function syncFleetGps(trips) {
	const next = trips.find(trip => gpsActiveStatuses.has(trip.status))?.name || null
	if (next === currentTrip) return
	if (watchId !== null) navigator.geolocation.clearWatch(watchId)
	watchId = null
	currentTrip = next
	if (!next || !navigator.geolocation || !fleetVaultUnlocked()) return
	watchId = navigator.geolocation.watchPosition(position => void capture(position, next), () => {},
		{ enableHighAccuracy: true, maximumAge: 15000, timeout: 30000 })
}

export function stopFleetGps() {
	if (watchId !== null) navigator.geolocation.clearWatch(watchId)
	watchId = null
	currentTrip = null
}
