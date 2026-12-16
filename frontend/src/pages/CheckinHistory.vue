<template>
	<div>
		<p v-if="error" class="mb-3 rounded bg-red-50 p-3 text-sm text-red-800" role="alert">
			{{ error }}
			<button type="button" class="ml-2 underline" @click="load(true)">{{ __("Retry") }}</button>
		</p>

		<section v-for="group in groups" :key="group.date" class="mb-4" :aria-label="group.label">
			<h2 class="mb-2 text-sm font-medium text-gray-600">{{ group.label }}</h2>
			<ul class="divide-y divide-gray-100 rounded-lg border border-gray-200 bg-white">
				<li v-for="log in group.logs" :key="log.name" class="flex min-h-[64px] items-center gap-3 px-4 py-3">
					<FeatherIcon name="clock" class="h-5 w-5 shrink-0 text-gray-500" aria-hidden="true" />
					<span class="min-w-0">
						<span class="block text-base">{{ __("Log Type: {0}", [log.log_type]) }}</span>
						<span class="block text-sm text-gray-600">{{ formatTime(log.time) }}</span>
					</span>
				</li>
			</ul>
		</section>

		<p v-if="loading" class="py-6 text-center text-sm text-gray-600" role="status">{{ __("Loading…") }}</p>
		<EmptyState v-else-if="!logs.length && !error" icon="clock" :title="__('No check-ins yet')" :message="__('Your check-ins and check-outs appear here.')" />
		<Button v-if="hasMore && !loading" class="mt-2 w-full min-h-touch" @click="load(false)">{{ __("Load more") }}</Button>
	</div>
</template>

<script setup>
import { computed, onMounted, ref } from "vue"
import dayjs from "dayjs"
import { Button, FeatherIcon } from "frappe-ui"
import EmptyState from "@/components/EmptyState.vue"
import { __ } from "@/plugins/translation"
import { apiGet } from "@/utils/api"
import { groupLogsByDay } from "@/utils/checkin"

const PAGE = 20
const logs = ref([])
const loading = ref(false)
const error = ref("")
const hasMore = ref(false)

const groups = computed(() =>
	groupLogsByDay(logs.value).map((group) => ({ ...group, label: dayLabel(group.date) }))
)

function dayLabel(date) {
	const day = dayjs(date)
	if (day.isSame(dayjs(), "day")) return __("Today")
	if (day.isSame(dayjs().subtract(1, "day"), "day")) return __("Yesterday")
	return day.format("ddd, D MMM YYYY")
}

function formatTime(value) {
	return dayjs(value).format("hh:mm a")
}

async function load(reset) {
	loading.value = true
	error.value = ""
	try {
		const rows = await apiGet("wahni_solar.field_portal.checkins.list_checkins", {
			start: reset ? 0 : logs.value.length, page_length: PAGE,
		})
		logs.value = reset ? rows : [...logs.value, ...rows]
		hasMore.value = rows.length === PAGE
	} catch (e) {
		error.value = e.message
	} finally {
		loading.value = false
	}
}

onMounted(() => load(true))
</script>
