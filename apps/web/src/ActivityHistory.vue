<script setup>
import { ref, watch } from 'vue'
import AppIcon from './AppIcon.vue'

const props = defineProps({
  month: { type: String, required: true },
  sport: { type: String, default: 'all' },
  offset: { type: Number, default: 0 },
})

const emit = defineEmits(['navigate', 'unauthorized'])
const page = ref(null)
const loading = ref(false)
const error = ref('')
const retryCount = ref(0)
const limit = 50
const sportOptions = [
  { value: 'all', label: 'Todos los deportes' },
  { value: 'running', label: 'Carrera' },
  { value: 'cycling', label: 'Ciclismo' },
  { value: 'strength', label: 'Fuerza' },
  { value: 'swimming', label: 'Natación' },
  { value: 'other', label: 'Otros' },
]
const sportNames = Object.fromEntries(sportOptions.map(({ value, label }) => [value, label]))
let requestId = 0

function dateLabel(value) {
  if (!value) return 'Sin fecha'
  const date = new Date(`${value.slice(0, 10)}T12:00:00Z`)
  return new Intl.DateTimeFormat('es-ES', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' }).format(date)
}

function rangeEndLabel(value) {
  if (!value) return 'Sin fecha'
  const date = new Date(`${value.slice(0, 10)}T12:00:00Z`)
  date.setUTCDate(date.getUTCDate() - 1)
  return dateLabel(date.toISOString().slice(0, 10))
}

function dateTimeLabel(value) {
  if (!value) return 'Sin dato'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return 'Sin dato'
  return new Intl.DateTimeFormat('es-ES', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', timeZone: 'Europe/Madrid' }).format(date)
}

function activityHref(id) {
  const params = new URLSearchParams({ from: 'history', month: props.month, sport: props.sport, offset: String(props.offset) })
  return `/activities/${encodeURIComponent(id)}?${params}`
}

function loadActivities() {
  retryCount.value += 1
}

watch(() => [props.month, props.sport, props.offset, retryCount.value], async ([month, sport, offset], _previous, onCleanup) => {
  const id = ++requestId
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  page.value = null
  error.value = ''
  loading.value = true
  try {
    const params = new URLSearchParams({ month, limit: String(limit), offset: String(offset) })
    if (sport !== 'all') params.set('sport', sport)
    const response = await fetch(`/api/web/activities?${params}`, { credentials: 'same-origin', signal: controller.signal })
    if (id !== requestId) return
    if (response.status === 401) {
      emit('unauthorized')
      return
    }
    if (!response.ok) throw new Error('No se pudo cargar el histórico. Inténtalo de nuevo.')
    const result = await response.json()
    if (id === requestId) page.value = result
  } catch (cause) {
    if (id === requestId && !controller.signal.aborted) error.value = cause.message || 'No se pudo conectar con el servidor.'
  } finally {
    if (id === requestId) loading.value = false
  }
}, { immediate: true })
</script>

<template>
  <section class="history-view" aria-labelledby="history-title">
    <div class="page-heading">
      <div>
        <div class="eyebrow">TU ENTRENAMIENTO, MES A MES</div>
        <h1 id="history-title" tabindex="-1">Histórico</h1>
        <p class="intro-copy">Consulta las actividades guardadas y sus totales por deporte.</p>
      </div>
      <button class="secondary-button" type="button" @click="$emit('navigate', '/')">Volver al resumen</button>
    </div>

    <div class="history-controls">
      <label for="history-month">Mes</label>
      <input id="history-month" type="month" :value="month" @change="$emit('navigate', `/history/${$event.target.value}`, { sport, offset: 0 })">
      <label for="history-sport">Deporte</label>
      <select id="history-sport" :value="sport" @change="$emit('navigate', `/history/${month}`, { sport: $event.target.value, offset: 0 })">
        <option v-for="option in sportOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
      </select>
    </div>

    <p v-if="page?.totals_provisional" role="status" class="conflict-warning">Hay actividades con coincidencias pendientes; los totales pueden incluir duplicados.</p>
    <div v-if="page" class="history-summary" aria-label="Resumen del mes">
      <div><span class="section-kicker">PERIODO</span><strong>{{ dateLabel(page.range.start) }} — {{ rangeEndLabel(page.range.end_exclusive) }}</strong></div>
      <div><span class="section-kicker">ACTIVIDADES</span><strong>{{ page.total }}</strong></div>
      <div v-for="kind in ['running', 'cycling', 'strength', 'swimming', 'other']" :key="kind" class="history-sport-total">
        <span>{{ sportNames[kind] }}</span>
        <strong>{{ page.sports?.[kind]?.sessions || 0 }} {{ page.sports?.[kind]?.sessions === 1 ? 'sesión' : 'sesiones' }}<span v-if="page.sports?.[kind]?.duration_minutes"> · {{ page.sports[kind].duration_minutes }} min</span><span v-if="kind !== 'strength' && page.sports?.[kind]?.sessions"> · {{ page.sports[kind].distance_km }} km</span></strong>
      </div>
    </div>

    <p v-if="loading" class="loading-panel" role="status" aria-live="polite">Cargando el histórico…</p>
    <div v-else-if="error" class="history-state" role="alert">
      <p>{{ error }}</p>
      <button class="secondary-button" type="button" @click="loadActivities">Reintentar</button>
    </div>
    <section v-else-if="page" class="activity-panel history-list-panel" aria-label="Actividades del mes">
      <div class="panel-heading"><div><span class="section-kicker">SESIONES GUARDADAS</span><h2>{{ page.total }} actividades</h2></div><span class="count-pill">{{ page.total ? `${page.offset + 1}–${Math.min(page.offset + page.items.length, page.total)} / ${page.total}` : '0 actividades' }}</span></div>
      <p v-if="!page.items.length" class="empty-state">No hay actividades para este mes y filtro.</p>
      <ul v-else class="activity-list">
        <li v-for="activity in page.items" :key="activity.id" class="history-row">
          <a class="activity-row history-activity-row" :href="activityHref(activity.id)" @click.prevent="$emit('navigate', activityHref(activity.id))">
            <span class="activity-sport" :class="activity.sport"><AppIcon :name="activity.sport || 'other'" :size="14" />{{ sportNames[activity.sport] || 'Otro' }}</span>
            <span class="activity-date">{{ dateLabel(activity.date) }}</span>
            <span class="activity-time">{{ dateTimeLabel(activity.started_at) }}</span>
            <span class="activity-metrics">{{ activity.duration_minutes == null ? 'Sin dato' : `${activity.duration_minutes} min` }}<span v-if="activity.sport !== 'strength' && activity.distance_km != null"> · {{ activity.distance_km }} km</span></span>
            <span v-if="activity.has_conflict" class="conflict-tag">Coincidencia pendiente</span>
            <span class="row-arrow" aria-hidden="true">›</span>
          </a>
        </li>
      </ul>
      <nav class="pagination" aria-label="Páginas del histórico">
        <button class="secondary-button" type="button" :disabled="page.offset === 0" @click="$emit('navigate', `/history/${month}`, { sport, offset: Math.max(0, offset - limit) })">Anterior</button>
        <span>Página {{ Math.floor(page.offset / page.limit) + 1 }}</span>
        <button class="secondary-button" type="button" :disabled="!page.has_more" @click="$emit('navigate', `/history/${month}`, { sport, offset: offset + limit })">Siguiente</button>
      </nav>
    </section>
  </section>
</template>
