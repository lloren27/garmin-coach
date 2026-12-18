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
const intensityNames = { easy: 'Suave', moderate: 'Moderada', hard: 'Dura', very_hard: 'Muy dura' }
const EXTRA_METRICS = [
  { key: 'pace', label: 'Ritmo medio', suffix: ' /km' },
  { key: 'avg_speed_kmh', label: 'Velocidad media', suffix: ' km/h' },
  { key: 'avg_power_w', label: 'Potencia media', suffix: ' W' },
  { key: 'normalized_power_w', label: 'Potencia normalizada', suffix: ' W' },
  { key: 'max_power_w', label: 'Potencia máxima', suffix: ' W' },
  { key: 'intensity_factor', label: 'Factor de intensidad (IF)', suffix: '' },
  { key: 'training_load', label: 'Carga de entrenamiento', suffix: '' },
  { key: 'tss', label: 'TSS', suffix: '', hint: 'Carga de la sesión en escala TSS: una hora a tu umbral son 100. Viene de intervals.icu o se calcula con tu potencia y FTP, o con tu pulso y umbral.' },
  { key: 'variability_index', label: 'Índice de variabilidad (VI)', suffix: '', hint: 'Potencia normalizada entre potencia media. Cerca de 1,00 es un esfuerzo uniforme; por encima de 1,15, muy variable.' },
  { key: 'aerobic_te', label: 'Efecto aeróbico', suffix: ' / 5' },
  { key: 'anaerobic_te', label: 'Efecto anaeróbico', suffix: ' / 5' },
  { key: 'elevation_gain_m', label: 'Desnivel positivo', suffix: ' m' },
  { key: 'decoupling_pct', label: 'Desacople cardíaco', suffix: ' %', hint: 'Cuánto se desvía el pulso respecto al ritmo o la potencia. Menos de un 5 % indica buena base aeróbica.' },
  { key: 'efficiency_factor', label: 'Factor de eficiencia', suffix: '' },
  { key: 'calories', label: 'Calorías', suffix: ' kcal' },
]
let requestId = 0

function extraMetrics(activity) {
  const metrics = activity?.metrics || {}
  return EXTRA_METRICS.filter((item) => metrics[item.key] != null && metrics[item.key] !== '')
    .map((item) => ({ ...item, value: `${metrics[item.key]}${item.suffix}` }))
}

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
        <p>Hora local: {{ timeLabel(activity.started_at) }}<span v-if="activity.metrics?.indoor"> · En interior</span></p>
        <p v-if="activity.name" class="detail-name">{{ activity.name }}</p>
        <p v-if="activity.intensity" class="detail-intensity"><span class="intensity-chip" :class="activity.intensity.level">{{ intensityNames[activity.intensity.level] }}</span>
          <span>{{ activity.intensity.basis === 'intensity_factor' ? `según la potencia (IF ${activity.intensity.value})` : `según el Training Effect (${activity.intensity.value})` }}</span></p>
      </div>
      <dl class="detail-metrics">
        <div><dt>Duración</dt><dd>{{ metric(activity.duration_minutes, ' min') }}</dd></div>
        <div v-if="activity.sport !== 'strength'"><dt>Distancia</dt><dd>{{ metric(activity.distance_km, ' km') }}</dd></div>
        <div><dt>Duración exacta</dt><dd>{{ exactDuration(activity.duration_s) }}</dd></div>
        <div><dt>Frecuencia cardíaca media</dt><dd>{{ metric(activity.avg_hr, ' ppm') }}</dd></div>
        <div><dt>Frecuencia cardíaca máxima</dt><dd>{{ metric(activity.max_hr, ' ppm') }}</dd></div>
        <div v-for="item in extraMetrics(activity)" :key="item.key"><dt>{{ item.label }}</dt><dd>{{ item.value }}</dd>
          <small v-if="item.hint" class="detail-hint">{{ item.hint }}</small></div>
      </dl>
      <div class="detail-sources">
        <h3>Proveedores</h3>
        <ul v-if="activity.sources?.length"><li v-for="source in activity.sources" :key="source">{{ source }}</li></ul>
        <p v-else>Sin dato</p>
      </div>
    </article>
  </section>
</template>
