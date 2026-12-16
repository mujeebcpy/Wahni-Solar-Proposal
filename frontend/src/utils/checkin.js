// Check-in logs (newest first) grouped by calendar day, keeping the order.
export function groupLogsByDay(logs) {
	const groups = []
	for (const log of logs || []) {
		const date = String(log.time).slice(0, 10)
		const last = groups[groups.length - 1]
		if (last?.date === date) last.logs.push(log)
		else groups.push({ date, logs: [log] })
	}
	return groups
}
