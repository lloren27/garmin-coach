// Shows a dot on «Coach» when an answer arrives while the athlete is in another section.
// Polls only while a question is pending, outside the chat page, with the tab visible.
import { onBeforeUnmount, ref, watch } from 'vue'

const SEEN_KEY = 'trainer-coach-seen-at'
const PENDING = new Set(['pending', 'running'])
export const CHAT_NOTIFY_INTERVAL_MS = 15000

function seenAt() {
  try {
    return window.localStorage.getItem(SEEN_KEY) || ''
  } catch {
    return ''
  }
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
      if (!response.ok) return
      const body = await response.json()
      jobs = Array.isArray(body?.jobs) ? body.jobs : []
    } catch {
      return
    }
    if (stopped || routeName() === 'chat') return
    const seen = seenAt()
    if (jobs.some((job) => job.status === 'completed' && seen && String(job.updated_at || '') > seen)) {
      unread.value = true
    }
    if (jobs.some((job) => PENDING.has(job.status))) {
      timer = window.setTimeout(check, CHAT_NOTIFY_INTERVAL_MS)
    }
  }

  function onVisibility() {
    if (!document.hidden) check()
  }

  watch([account, routeName], ([session, name], previous) => {
    if (!session) {
      clear()
      unread.value = false
      return
    }
    if (name === 'chat') {
      clear()
      unread.value = false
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

  return { unread }
}
