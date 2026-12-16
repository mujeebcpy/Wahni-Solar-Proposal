// Frappe Geolocation fields store a GeoJSON FeatureCollection string.
export function toGeoJSON(lat, lng) {
	return JSON.stringify({
		type: "FeatureCollection",
		features: [{ type: "Feature", properties: {}, geometry: { type: "Point", coordinates: [Number(lng), Number(lat)] } }],
	})
}

export function fromGeoJSON(value) {
	if (!value) return null
	try {
		const data = typeof value === "string" ? JSON.parse(value) : value
		const point = data.features?.find((f) => f.geometry?.type === "Point")
		if (!point) return null
		const [lng, lat] = point.geometry.coordinates
		if (!Number.isFinite(lat) || !Number.isFinite(lng)) return null
		return { lat, lng }
	} catch {
		return null
	}
}

export function validCoordinates(lat, lng) {
	const la = Number(lat)
	const ln = Number(lng)
	return lat !== "" && lng !== "" && Number.isFinite(la) && Number.isFinite(ln) && Math.abs(la) <= 90 && Math.abs(ln) <= 180
}

export function mapsUrl({ lat, lng, address } = {}) {
	if (Number.isFinite(lat) && Number.isFinite(lng)) return `https://www.google.com/maps/search/?api=1&query=${lat},${lng}`
	if (address) return `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(address)}`
	return null
}

export function safeHttpUrl(value) {
	try {
		const url = new URL(String(value))
		return ["http:", "https:"].includes(url.protocol) ? url.href : null
	} catch {
		return null
	}
}

// Browsers expose geolocation, service workers and app install only on secure
// origins (https, or http://localhost). On http://<LAN-IP> the location request
// is refused as PERMISSION_DENIED without ever showing a prompt.
export function isSecureOrigin(win = typeof window === "undefined" ? undefined : window) {
	return !!win?.isSecureContext
}

// "granted" | "prompt" | "denied" | null (Permissions API unavailable, e.g. older Safari).
export async function locationPermissionState(nav = typeof navigator === "undefined" ? undefined : navigator) {
	try {
		const status = await nav?.permissions?.query({ name: "geolocation" })
		return status?.state ?? null
	} catch {
		return null
	}
}

// One-off position read with user-facing errors; rejects with { message }.
// Location is read only when the user asks; never tracked continuously.
export async function readLocation(__, { nav = typeof navigator === "undefined" ? undefined : navigator, win } = {}) {
	const fail = (message) => Promise.reject({ message })
	if (!isSecureOrigin(win)) {
		return fail(__("Location needs a secure (https://) connection. Open Wahni Field over https, or enter the coordinates manually."))
	}
	if (!nav?.geolocation) return fail(__("Location is not available on this device. Enter it manually."))
	// A previously blocked site never shows the prompt again: tell the user how to unblock it.
	if ((await locationPermissionState(nav)) === "denied") {
		return fail(__("Location is blocked for this site. Allow it in the browser's site settings (lock icon next to the address), then try again."))
	}
	return new Promise((resolve, reject) =>
		nav.geolocation.getCurrentPosition(
			({ coords }) => resolve({ lat: coords.latitude, lng: coords.longitude, accuracy: coords.accuracy }),
			(error) =>
				reject({
					message:
						error.code === 1
							? __("Location permission was denied. Allow location for this site (and turn on device location), or enter the coordinates manually.")
							: error.code === 3
								? __("Getting your location took too long. Move to open sky and try again, or enter it manually.")
								: __("Could not get your location. Check that device location is on, then try again or enter it manually."),
				}),
			{ enableHighAccuracy: true, timeout: 20000, maximumAge: 0 }
		)
	)
}

// Google Maps embed (no API key), as used by the HRMS check-in sheet.
export function mapsEmbedUrl({ lat, lng }) {
	return `https://maps.google.com/maps?q=${Number(lat)},${Number(lng)}&hl=en&z=15&output=embed`
}
