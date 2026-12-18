// Status of «Coach» in the nav while the athlete is in another section:
// 'pending' (spinner) while a question is being answered, 'unread' (green dot) when
// an answer arrived and has not been seen yet, null otherwise.
// Polls only while a question is pending, outside the chat page, with the tab visible.
import { computed, onBeforeUnmount, ref, watch } from 'vue'

const SEEN_KEY = 'trainer-coach-seen-at'
// The API publishes 'queued' and 'processing'; raw DB names kept for safety.
const PENDING = new Set(['queued', 'processing', 'pending', 'running'])
export const CHAT_NOTIFY_INTERVAL_MS = 15000

function seenAt() {
  try {
    return window.localStorage.getItem(SEEN_KEY) || ''
  } catch {
    return ''
  }
}

function toTime(value) {
  if (!value) return NaN
  // Backend timestamps may use a space instead of 'T' and lack a zone (UTC).
  let text = String(value).trim().replace(' ', 'T')
  if (!/[zZ]|[+-]\d\d:?\d\d$/.test(text)) text += 'Z'
  return Date.parse(text)
}

function markSeen() {
  try {
    window.localStorage.setItem(SEEN_KEY, new Date().toISOString())
  } catch {
    // Private mode: the dot simply resets on reload.
  }
}

export function useChatNotifier(account, routeName) {
  const unread = ref(false)
  const pending = ref(false)
  const state = computed(() => (pending.value ? 'pending' : unread.value ? 'unread' : null))
  let timer = null
  let stopped = false

  function clear() {
    if (timer !== null) window.clearTimeout(timer)
    timer = null
  }

  async function check() {
    clear()
    if (stopped || !account.value || routeName() === 'chat' || document.hidden) return
    let jobs = []
    try {
      const response = await fetch('/api/web/chat/jobs', { credentials: 'same-origin' })
      if (!response.ok) throw new Error(String(response.status))
      const body = await response.json()
      jobs = Array.isArray(body?.jobs) ? body.jobs : []
    } catch {
      // Network hiccup: keep trying while we believe a question is still pending.
      if (!stopped && pending.value) timer = window.setTimeout(check, CHAT_NOTIFY_INTERVAL_MS)
      return
    }
    if (stopped || routeName() === 'chat') return
    const seen = toTime(seenAt())
    if (jobs.some((job) => job.status === 'completed' && toTime(job.updated_at) > seen)) {
      unread.value = true
    }
    pending.value = jobs.some((job) => PENDING.has(job.status))
    if (pending.value) timer = window.setTimeout(check, CHAT_NOTIFY_INTERVAL_MS)
  }

  function onVisibility() {
    if (!document.hidden) check()
  }

  watch([account, routeName], ([session, name], previous) => {
    if (!session) {
      clear()
      unread.value = false
      pending.value = false
      return
    }
    if (name === 'chat') {
      clear()
      unread.value = false
      pending.value = false
      markSeen()
      return
    }
    // Leaving the chat: everything there has been seen.
    if (!seenAt() || (previous && previous[1] === 'chat')) markSeen()
    check()
  }, { immediate: true })

  document.addEventListener('visibilitychange', onVisibility)
  onBeforeUnmount(() => {
    stopped = true
    clear()
    document.removeEventListener('visibilitychange', onVisibility)
  })

  return { unread, pending, state }
}
