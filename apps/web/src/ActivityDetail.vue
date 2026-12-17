<script setup>
import { ref, watch } from 'vue'
import AppIcon from './AppIcon.vue'

const props = defineProps({ activityId: { type: String, required: true } })
const emit = defineEmits(['navigate', 'unauthorized'])
const activity = ref(null)
const loading = ref(false)
const error = ref('')
const notFound = ref(false)
const retryCount = ref(0)
const sportNames = { running: 'Carrera', cycling: 'Ciclismo', strength: 'Fuerza', swimming: 'Natación', other: 'Otro' }
let requestId = 0

function dateLabel(value) {
  if (!value) return 'Sin dato'
  const date = new Date(`${value.slice(0, 10)}T12:00:00Z`)
  return new Intl.DateTimeFormat('es-ES', { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' }).format(date)
}

function timeLabel(value) {
  if (!value) return 'Sin dato'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return 'Sin dato'
  return new Intl.DateTimeFormat('es-ES', { hour: '2-digit', minute: '2-digit', timeZone: 'Europe/Madrid' }).format(date)
}

function exactDuration(value) {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return 'Sin dato'
  const seconds = Math.floor(value)
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  const remaining = seconds % 60
  if (hours) return `${hours} h ${minutes} min`
  if (minutes) return `${minutes} min ${remaining} s`
  return `${remaining} s`
}

function metric(value, suffix = '') {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? `${value}${suffix}` : 'Sin dato'
}

watch(() => [props.activityId, retryCount.value], async ([activityId], _previous, onCleanup) => {
  const id = ++requestId
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  activity.value = null
  error.value = ''
  notFound.value = false
  loading.value = true
  try {
    const response = await fetch(`/api/web/activities/${encodeURIComponent(activityId)}`, { credentials: 'same-origin', signal: controller.signal })
    if (id !== requestId) return
    if (response.status === 401) {
      emit('unauthorized')
      return
    }
    if (response.status === 404) {
      notFound.value = true
      return
    }
    if (!response.ok) throw new Error('No se pudo cargar la actividad. Inténtalo de nuevo.')
    const result = await response.json()
    if (id === requestId) activity.value = result
  } catch (cause) {
    if (id === requestId && !controller.signal.aborted) error.value = cause.message || 'No se pudo conectar con el servidor.'
  } finally {
    if (id === requestId) loading.value = false
  }
}, { immediate: true })
</script>

<template>
  <section class="detail-view" aria-labelledby="detail-title">
    <div class="page-heading">
      <div>
        <div class="eyebrow">REGISTRO DE ACTIVIDAD</div>
        <h1 id="detail-title" tabindex="-1">Detalle</h1>
      </div>
      <button class="secondary-button" type="button" @click="$emit('navigate', 'back')">Volver</button>
    </div>

    <p v-if="loading" class="loading-panel" role="status" aria-live="polite">Cargando actividad…</p>
    <div v-else-if="error" class="history-state" role="alert">
      <p>{{ error }}</p>
      <button class="secondary-button" type="button" @click="retryCount += 1">Reintentar</button>
    </div>
    <div v-else-if="notFound" class="history-state" role="status">
      <p>No se encontró esta actividad.</p>
      <button class="secondary-button" type="button" @click="$emit('navigate', 'back')">Volver</button>
    </div>
    <article v-else-if="activity" class="detail-card">
      <p v-if="activity.has_conflict" role="status" class="conflict-warning">Hay una coincidencia pendiente; esta actividad se conserva y puede contribuir a totales duplicados.</p>
      <div class="detail-heading">
        <span class="activity-sport" :class="activity.sport"><AppIcon :name="activity.sport || 'other'" :size="14" />{{ sportNames[activity.sport] || 'Otro' }}</span>
        <h2>{{ dateLabel(activity.date) }}</h2>
        <p>Hora local: {{ timeLabel(activity.started_at) }}</p>
      </div>
      <dl class="detail-metrics">
        <div><dt>Duración</dt><dd>{{ metric(activity.duration_minutes, ' min') }}</dd></div>
        <div v-if="activity.sport !== 'strength'"><dt>Distancia</dt><dd>{{ metric(activity.distance_km, ' km') }}</dd></div>
        <div><dt>Duración exacta</dt><dd>{{ exactDuration(activity.duration_s) }}</dd></div>
        <div><dt>Frecuencia cardíaca media</dt><dd>{{ metric(activity.avg_hr, ' ppm') }}</dd></div>
        <div><dt>Frecuencia cardíaca máxima</dt><dd>{{ metric(activity.max_hr, ' ppm') }}</dd></div>
      </dl>
      <div class="detail-sources">
        <h3>Proveedores</h3>
        <ul v-if="activity.sources?.length"><li v-for="source in activity.sources" :key="source">{{ source }}</li></ul>
        <p v-else>Sin dato</p>
      </div>
    </article>
  </section>
</template>
