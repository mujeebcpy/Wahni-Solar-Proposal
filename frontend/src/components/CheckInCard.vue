<template>
	<section v-if="status?.enabled || error" :aria-label="__('Attendance')" class="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
		<p v-if="error" class="rounded bg-red-50 p-3 text-sm text-red-800" role="alert">
			{{ error }} <button type="button" class="ml-2 underline" @click="load">{{ __("Retry") }}</button>
		</p>
		<template v-else>
			<p class="text-sm text-gray-600">
				<template v-if="status.last">{{ __("Last {0} at {1}", [__(lastLabel), formatLogTime(status.last.time)]) }}</template>
				<template v-else>{{ __("No check-in recorded yet.") }}</template>
			</p>
			<Button variant="solid" class="mt-3 w-full min-h-[52px] text-base" @click="openSheet">
				<template #prefix>
					<FeatherIcon :name="isIn ? 'log-in' : 'log-out'" class="h-5 w-5" aria-hidden="true" />
				</template>
				{{ actionLabel }}
			</Button>
			<ul v-if="status.today.length" class="mt-3 divide-y divide-gray-100 text-sm" :aria-label="__('Today')">
				<li v-for="log in status.today" :key="log.name" class="flex items-center justify-between py-2">
					<span>{{ log.log_type === "IN" ? __("Check In") : __("Check Out") }}</span>
					<span class="text-gray-600">{{ formatTime(log.time) }}</span>
				</li>
			</ul>
		</template>
	</section>

	<BottomSheet v-model="sheetOpen" :title="actionLabel">
		<div class="space-y-3 py-2 text-center">
			<p class="text-2xl font-semibold tabular-nums">{{ clock.format("hh:mm:ss a") }}</p>
			<p class="text-sm text-gray-600">{{ clock.format("ddd, D MMM YYYY") }}</p>
			<div v-if="status?.location_required" class="rounded bg-gray-50 p-3 text-sm" role="status">
				<p v-if="locating">{{ __("Getting your location…") }}</p>
				<template v-else-if="location">
					<p>{{ location.lat.toFixed(6) }}, {{ location.lng.toFixed(6) }}</p>
					<a :href="mapsUrl(location)" target="_blank" rel="noopener" class="underline">{{ __("Open map") }}</a>
				</template>
				<template v-else-if="locationError">
					<p class="text-red-700">{{ locationError }}</p>
					<button type="button" class="mt-1 min-h-touch underline" @click="locate">{{ __("Try again") }}</button>
				</template>
			</div>
			<p v-if="submitError" class="rounded bg-red-50 p-3 text-sm text-red-800" role="alert">{{ submitError }}</p>
		</div>
		<template #footer>
			<Button variant="solid" class="w-full min-h-[52px] text-base" :loading="saving" :disabled="!canConfirm" @click="submit">
				{{ __("Confirm {0}", [actionLabel]) }}
			</Button>
		</template>
	</BottomSheet>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from "vue"
import dayjs from "dayjs"
import { Button, FeatherIcon } from "frappe-ui"
import BottomSheet from "@/components/BottomSheet.vue"
import { apiGet, apiPost } from "@/utils/api"
import { mapsUrl, readLocation } from "@/utils/geo"
import { newToken } from "@/utils/format"
import { __ } from "@/plugins/translation"

const API = "wahni_solar.field_portal.checkins"

const status = ref(null)
const error = ref("")
const sheetOpen = ref(false)
const saving = ref(false)
const submitError = ref("")
const locating = ref(false)
const location = ref(null)
const locationError = ref("")
const clock = ref(dayjs())
let clientToken = null
let timer = null

const isIn = computed(() => status.value?.next_log_type !== "OUT")
const actionLabel = computed(() => (isIn.value ? __("Check In") : __("Check Out")))
const lastLabel = computed(() => (status.value?.last?.log_type === "IN" ? "check-in" : "check-out"))
const canConfirm = computed(() => !locating.value && (!status.value?.location_required || !!location.value))

function formatTime(value) {
	return dayjs(value).format("hh:mm a")
}

function formatLogTime(value) {
	const time = dayjs(value)
	return time.isSame(dayjs(), "day") ? time.format("hh:mm a") : time.format("D MMM, hh:mm a")
}

async function load() {
	error.value = ""
	try {
		status.value = await apiGet(`${API}.get_checkin_status`)
	} catch (e) {
		error.value = e.message
	}
}

async function locate() {
	locating.value = true
	locationError.value = ""
	location.value = null
	try {
		location.value = await readLocation(__)
	} catch (e) {
		locationError.value = e.message
	} finally {
		locating.value = false
	}
}

function openSheet() {
	// One token per attempt: a retry after a lost response returns the same log.
	clientToken = newToken()
	submitError.value = ""
	clock.value = dayjs()
	sheetOpen.value = true
	if (status.value?.location_required) locate()
}

async function submit() {
	saving.value = true
	submitError.value = ""
	try {
		status.value = await apiPost(`${API}.mark_checkin`, {
			log_type: status.value.next_log_type,
			latitude: location.value?.lat ?? null,
			longitude: location.value?.lng ?? null,
			client_token: clientToken,
		})
		sheetOpen.value = false
	} catch (e) {
		submitError.value = e.message
	} finally {
		saving.value = false
	}
}

onMounted(() => {
	load()
	timer = setInterval(() => {
		if (sheetOpen.value) clock.value = dayjs()
	}, 1000)
})
onBeforeUnmount(() => clearInterval(timer))
</script>
