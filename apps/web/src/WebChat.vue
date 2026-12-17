<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

const props = defineProps({ account: { type: Object, required: true } })
const emit = defineEmits(['unauthorized'])

const jobs = ref([])
const draft = ref('')
const loading = ref(true)
const submitting = ref(false)
const error = ref('')
const since = ref(null)
const now = ref(Date.now())
const factualViews = ref({})
let timer = null
let ticker = null
let inFlight = false
let mounted = false
let failures = 0
let quietPolls = 0

const POLL_DELAY_MS = 1000
const MAX_RETRY_DELAY_MS = 30000
const FACTUAL_AFTER_MS = 150000
// While a question is pending, poll at most this far apart so the answer shows up promptly.
const PENDING_MAX_DELAY_MS = 3000
const PENDING_STATUSES = ['queued', 'processing']

const hasPendingJobs = computed(() => jobs.value.some(isPending))

function isPending(job) {
  return PENDING_STATUSES.includes(job.status)
}

function elapsedLabel(job) {
  const seconds = Math.max(0, Math.floor((now.value - Date.parse(job.created_at)) / 1000))
  if (seconds < 60) return `${seconds} s`
  return `${Math.floor(seconds / 60)} min ${String(seconds % 60).padStart(2, '0')} s`
}

function pendingLabel(job) {
  return job.status === 'queued' ? 'En cola, el coach empezará enseguida' : 'El coach está pensando'
}

function syncTicker() {
  if (mounted && hasPendingJobs.value && !document.hidden) {
    if (ticker === null) ticker = window.setInterval(() => { now.value = Date.now() }, 1000)
  } else if (ticker !== null) {
    window.clearInterval(ticker)
    ticker = null
  }
}

function statusLabel(status) {
  return ({
    queued: 'En cola',
    processing: 'Procesando',
    completed: 'Completada',
    failed: 'No se pudo completar',
    expired: 'Caducada',
  })[status] || 'Estado desconocido'
}

function upsertJobs(incoming) {
  const byId = new Map(jobs.value.map((job) => [job.id, job]))
  for (const job of incoming) byId.set(job.id, { ...byId.get(job.id), ...job })
  // Newest question first.
  jobs.value = [...byId.values()].sort((left, right) => right.created_at.localeCompare(left.created_at))
  syncTicker()
}

function clearTimer() {
  if (timer !== null) window.clearTimeout(timer)
  timer = null
}

function schedulePoll(delay) {
  clearTimer()
  if (!mounted || document.hidden) return
  timer = window.setTimeout(poll, delay)
}

function pollingUrl() {
  return since.value
    ? `/api/web/chat/jobs?since=${encodeURIComponent(since.value)}`
    : '/api/web/chat/jobs'
}

async function poll() {
  if (!mounted || inFlight || document.hidden) return
  clearTimer()
  inFlight = true
  try {
    const response = await fetch(pollingUrl(), { credentials: 'same-origin' })
    if (response.status === 401) {
      emit('unauthorized')
      return
    }
    if (!response.ok) throw new Error('No se pudo actualizar el chat.')
    const result = await response.json()
    if (!mounted) return
    upsertJobs(Array.isArray(result.jobs) ? result.jobs : [])
    if (result.since) since.value = result.since
    now.value = Date.now()
    failures = 0
    quietPolls = result.jobs?.length ? 0 : quietPolls + 1
    error.value = ''
  } catch {
    if (mounted) {
      error.value = 'No se pudo actualizar el chat. Se reintentará automáticamente.'
      failures += 1
    }
  } finally {
    inFlight = false
    if (mounted) {
      loading.value = false
      const delay = failures
        ? POLL_DELAY_MS * (2 ** (failures - 1))
        : POLL_DELAY_MS * (2 ** quietPolls)
      const maxDelay = hasPendingJobs.value && !failures ? PENDING_MAX_DELAY_MS : MAX_RETRY_DELAY_MS
      schedulePoll(Math.min(delay, maxDelay))
    }
  }
}

function onVisibilityChange() {
  syncTicker()
  if (document.hidden) clearTimer()
  else if (!inFlight) poll()
}

function newIdempotencyKey() {
  return globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}`
}

async function submitQuestion() {
  const text = draft.value.trim()
  if (!text || submitting.value) return
  submitting.value = true
  error.value = ''
  try {
    const response = await fetch('/api/web/chat/jobs', {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRF-Token': props.account.csrf_token,
        'Idempotency-Key': newIdempotencyKey(),
      },
      body: JSON.stringify({ text }),
    })
    if (response.status === 401) {
      emit('unauthorized')
      return
    }
    if (!response.ok) {
      throw new Error(response.status === 429
        ? 'La cola del coach está ocupada. Inténtalo más tarde.'
        : 'No se pudo enviar la consulta.')
    }
    const job = await response.json()
    upsertJobs([job])
    draft.value = ''
    now.value = Date.now()
    failures = 0
    quietPolls = 0
    schedulePoll(POLL_DELAY_MS)
  } catch (cause) {
    error.value = cause.message || 'No se pudo enviar la consulta.'
  } finally {
    submitting.value = false
  }
}

function canShowFactual(job) {
  return ['queued', 'processing'].includes(job.status)
    && Date.parse(job.created_at) + FACTUAL_AFTER_MS <= now.value
}

async function loadFactual(job) {
  const view = factualViews.value[job.id] || { loading: false, value: null, error: '' }
  factualViews.value = { ...factualViews.value, [job.id]: { ...view, loading: true, error: '' } }
  try {
    const response = await fetch(`/api/web/chat/jobs/${encodeURIComponent(job.id)}/factual`, {
      credentials: 'same-origin',
    })
    if (response.status === 401) {
      emit('unauthorized')
      return
    }
    if (!response.ok) throw new Error(response.status === 425
      ? 'La lectura factual todavía no está disponible.'
      : 'No se pudo cargar la lectura factual.')
    const value = await response.json()
    factualViews.value = { ...factualViews.value, [job.id]: { loading: false, value, error: '' } }
  } catch (cause) {
    factualViews.value = {
      ...factualViews.value,
      [job.id]: { loading: false, value: null, error: cause.message },
    }
  } finally {
    const current = factualViews.value[job.id]
    if (current?.loading) factualViews.value = {
      ...factualViews.value,
      [job.id]: { ...current, loading: false },
    }
  }
}

onMounted(() => {
  mounted = true
  document.addEventListener('visibilitychange', onVisibilityChange)
  poll()
})

onBeforeUnmount(() => {
  mounted = false
  clearTimer()
  syncTicker()
  document.removeEventListener('visibilitychange', onVisibilityChange)
})
</script>

<template>
  <section class="web-chat" aria-labelledby="chat-title">
    <div class="page-heading">
      <div>
        <div class="eyebrow">TU COACH, EN TEXTO</div>
        <h1 id="chat-title" tabindex="-1">Pregunta al coach</h1>
        <p class="intro-copy">Las respuestas pueden tardar mientras el coach procesa tu consulta.</p>
      </div>
    </div>

    <form class="chat-composer" @submit.prevent="submitQuestion">
      <label for="chat-question">Tu consulta</label>
      <textarea id="chat-question" v-model="draft" maxlength="4000" rows="4" required
        placeholder="Pregúntame por tus entrenamientos…"></textarea>
      <div class="chat-composer-footer">
        <span>{{ draft.length }}/4000</span>
        <button class="primary-button" type="submit" :disabled="submitting || !draft.trim()">
          {{ submitting ? 'Enviando…' : 'Enviar consulta' }}
        </button>
      </div>
    </form>

    <p v-if="error" class="page-error" role="alert">{{ error }}</p>
    <p v-if="loading && !jobs.length" class="loading-panel" role="status">Cargando tus consultas…</p>
    <p v-else-if="!jobs.length" class="chat-empty">Tus consultas y respuestas aparecerán aquí.</p>

    <ol v-else class="chat-list" aria-label="Consultas al coach">
      <li v-for="job in jobs" :key="job.id" class="chat-item">
        <div class="chat-question">
          <div class="chat-message-label">Tú <time :datetime="job.created_at">{{ new Date(job.created_at).toLocaleString('es-ES') }}</time></div>
          <p>{{ job.text }}</p>
        </div>
        <div v-if="isPending(job)" class="chat-pending" role="status" aria-live="polite">
          <span class="chat-pending-dots" aria-hidden="true"><span></span><span></span><span></span></span>
          <span>{{ pendingLabel(job) }}… <span class="chat-pending-elapsed">{{ elapsedLabel(job) }}</span></span>
          <span class="chat-pending-hint">Suele tardar entre 30 y 70 segundos.</span>
        </div>
        <div v-else class="chat-job-status" role="status">{{ statusLabel(job.status) }}</div>
        <div v-if="job.answer" class="chat-answer">
          <div class="chat-message-label">Coach</div>
          <p>{{ job.answer }}</p>
        </div>
        <p v-if="job.error" class="chat-job-error">{{ job.error }}</p>
        <div v-if="canShowFactual(job)" class="factual-control">
          <button class="secondary-button" type="button" :disabled="factualViews[job.id]?.loading"
            @click="loadFactual(job)">
            {{ factualViews[job.id]?.loading ? 'Cargando datos…' : 'Ver datos actuales' }}
          </button>
          <p v-if="factualViews[job.id]?.error" role="alert">{{ factualViews[job.id].error }}</p>
          <section v-if="factualViews[job.id]?.value" class="factual-view" aria-label="Lectura factual">
            <h2>{{ factualViews[job.id].value.label }}</h2>
            <pre>{{ factualViews[job.id].value.content }}</pre>
          </section>
        </div>
      </li>
    </ol>
  </section>
</template>