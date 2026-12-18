<script setup>
import { computed } from 'vue'

/**
 * Recibe un día de bienestar con el formato devuelto por resolve_wellness().
 * La carga de datos se hace desde el componente padre, usando el endpoint real.
 */
const props = defineProps({
  data: { type: Object, default: null },
  loading: { type: Boolean, default: false },
  error: { type: String, default: '' },
})

const wellness = computed(() => props.data ?? {})
const hasMeasurements = computed(() =>
  (finiteNumber(wellness.value.sleep?.total_minutes) ?? 0) > 0 ||
  finiteNumber(wellness.value.stress?.avg) !== null ||
  ['resting_hr', 'steps', 'atl', 'ctl', 'tsb', 'trimp', 'sport_load', 'recovery_factor', 'vo2max']
    .some((key) => metricValue(key) !== null),
)

const dateLabel = computed(() => {
  const date = wellness.value.date
  if (typeof date !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(date)) {
    return 'Fecha no disponible'
  }
  const [year, month, day] = date.split('-').map(Number)
  const dateValue = new Date(Date.UTC(year, month - 1, day))
  if (
    dateValue.getUTCFullYear() !== year ||
    dateValue.getUTCMonth() !== month - 1 ||
    dateValue.getUTCDate() !== day
  ) {
    return date
  }
  return new Intl.DateTimeFormat('es-ES', {
    weekday: 'long',
    day: 'numeric',
    month: 'long',
    year: 'numeric',
    timeZone: 'UTC',
  }).format(dateValue)
})

const sleep = computed(() => wellness.value.sleep ?? null)
const sleepTotal = computed(() => finiteNumber(sleep.value?.total_minutes))
const sleepWindow = computed(() => {
  const start = sleep.value?.start
  const end = sleep.value?.end
  if (!start || !end) return null

  const startDate = new Date(start)
  const endDate = new Date(end)
  if (!Number.isFinite(startDate.getTime()) || !Number.isFinite(endDate.getTime())) {
    return null
  }
  const timeFormatter = new Intl.DateTimeFormat('es-ES', {
    hour: '2-digit',
    minute: '2-digit',
    timeZone: 'Europe/Madrid',
  })
  return `${timeFormatter.format(startDate)}–${timeFormatter.format(endDate)}`
})

const sleepStages = computed(() => {
  const fields = [
    { key: 'deep_minutes', name: 'Profundo', color: '#4263a5' },
    { key: 'light_minutes', name: 'Ligero', color: '#7fa7ec' },
    { key: 'rem_minutes', name: 'REM', color: '#8a66c9' },
    { key: 'awake_minutes', name: 'Despierto', color: '#d88f59' },
  ]
  return fields
    .map((field) => ({ ...field, minutes: finiteNumber(sleep.value?.[field.key]) }))
    .filter((field) => field.minutes !== null && field.minutes >= 0)
})

const overview = computed(() => [
  {
    key: 'sleep',
    label: 'Sueño total',
    value: formatDuration(sleepTotal.value),
    subtitle: sleepWindow.value ?? 'Duración de la última noche',
    source: sourceName(sleep.value),
  },
  {
    key: 'resting_hr',
    label: 'Frecuencia cardiaca en reposo',
    value: formatNumber(metricValue('resting_hr'), 0),
    unit: 'ppm',
    source: sourceName(wellness.value.resting_hr),
  },
  {
    key: 'steps',
    label: 'Pasos',
    value: formatNumber(metricValue('steps'), 0),
    source: sourceName(wellness.value.steps),
  },
  {
    key: 'stress',
    label: 'Estrés medio',
    value: formatNumber(finiteNumber(wellness.value.stress?.avg), 1),
    subtitle: 'Valor medio registrado',
    source: sourceName(wellness.value.stress),
  },
])

const training = computed(() => [
  { key: 'atl', label: 'Carga aguda (ATL)', description: 'Carga a corto plazo' },
  { key: 'ctl', label: 'Carga crónica (CTL)', description: 'Carga a largo plazo' },
  { key: 'tsb', label: 'Balance de carga (TSB)', description: 'Puede ser negativo' },
  { key: 'trimp', label: 'TRIMP', description: 'Impulso de entrenamiento' },
  { key: 'sport_load', label: 'Carga deportiva', description: 'Métrica reportada por Zepp' },
  { key: 'recovery_factor', label: 'Factor de recuperación', description: 'Métrica reportada por Zepp' },
].map((item) => ({
  ...item,
  value: formatNumber(metricValue(item.key), 1, item.key === 'tsb'),
  source: sourceName(wellness.value[item.key]),
})))

const vo2max = computed(() => ({
  value: formatNumber(metricValue('vo2max'), 1),
  source: sourceName(wellness.value.vo2max),
}))

function finiteNumber(value) {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function metricValue(key) {
  const candidate = wellness.value[key]
  return finiteNumber(
    candidate && typeof candidate === 'object' ? candidate.value : candidate,
  )
}

function formatNumber(value, decimals = 1, signed = false) {
  if (value === null) return '—'
  const number = new Intl.NumberFormat('es-ES', {
    maximumFractionDigits: decimals,
  }).format(value)
  return signed && value > 0 ? `+${number}` : number
}

function formatDuration(minutes) {
  if (minutes === null || minutes < 0) return '—'
  const rounded = Math.round(minutes)
  const hours = Math.floor(rounded / 60)
  const remaining = rounded % 60
  return hours > 0 ? `${hours} h ${remaining} min` : `${remaining} min`
}

function sourceName(metric) {
  if (!metric || typeof metric !== 'object') return ''
  if (metric.source === 'zepp') return 'Zepp'
  if (metric.source === 'garmin') return 'Garmin'
  return ''
}
</script>

<template>
  <section class="wellness-dashboard" aria-label="Bienestar diario">
    <header class="dashboard-header">
      <div>
        <p class="eyebrow">Salud y recuperación</p>
        <h2>Bienestar diario</h2>
        <p class="dashboard-date">{{ dateLabel }}</p>
      </div>
      <p class="source-note">Origen indicado en cada métrica</p>
    </header>

    <p v-if="loading" class="status-message" role="status">Cargando bienestar…</p>
    <p v-else-if="error" class="status-message status-error" role="alert">{{ error }}</p>
    <p v-else-if="!hasMeasurements" class="status-message">
      No hay métricas disponibles para esta fecha.
    </p>

    <template v-else>
      <h3 class="section-title">Resumen</h3>
      <div class="summary-grid">
        <article v-for="item in overview" :key="item.key" class="wellness-card">
          <div class="card-header">
            <h4>{{ item.label }}</h4>
            <span v-if="item.source" class="source-pill">{{ item.source }}</span>
          </div>
          <p class="card-value">{{ item.value }} <small v-if="item.unit">{{ item.unit }}</small></p>
          <p v-if="item.subtitle" class="card-description">{{ item.subtitle }}</p>
        </article>
      </div>

      <section v-if="sleepStages.length && sleepTotal > 0" class="detail-section">
        <h3 class="section-title">Fases del sueño</h3>
        <div class="stage-grid">
          <div v-for="stage in sleepStages" :key="stage.key" class="stage-row">
            <div class="stage-label">
              <span>{{ stage.name }}</span>
              <strong>{{ formatDuration(stage.minutes) }}</strong>
            </div>
            <progress
              :value="Math.min(stage.minutes, sleepTotal)"
              :max="sleepTotal"
              :aria-label="`Sueño ${stage.name.toLowerCase()}`"
              :style="{ '--progress-color': stage.color }"
            >
              {{ Math.round((stage.minutes / sleepTotal) * 100) }}%
            </progress>
          </div>
        </div>
      </section>

      <section class="detail-section">
        <h3 class="section-title">Carga y recuperación</h3>
        <div class="metric-grid">
          <article v-for="item in training" :key="item.key" class="wellness-card compact-card">
            <div class="card-header">
              <h4>{{ item.label }}</h4>
              <span v-if="item.source" class="source-pill">{{ item.source }}</span>
            </div>
            <p class="card-value">{{ item.value }}</p>
            <p class="card-description">{{ item.description }}</p>
          </article>
        </div>
      </section>

      <section class="detail-section">
        <h3 class="section-title">Capacidad aeróbica</h3>
        <div class="metric-grid">
          <article class="wellness-card compact-card">
            <div class="card-header">
              <h4>VO₂ máx.</h4>
              <span v-if="vo2max.source" class="source-pill">{{ vo2max.source }}</span>
            </div>
            <p class="card-value">{{ vo2max.value }} <small v-if="vo2max.value !== '—'">ml/kg/min</small></p>
            <p class="card-description">Fuente priorizada: Garmin</p>
          </article>
        </div>
      </section>
      <p class="footer-note">
        «—» significa que no hay un valor válido disponible. Las cifras de carga y
        recuperación se muestran tal como las entrega el backend, sin aplicar umbrales.
      </p>
    </template>
  </section>
</template>

<style scoped>
.wellness-dashboard {
  --wd-text: #ebf3f4;
  --wd-muted: #9fb3bb;
  --wd-card: #192d37;
  --wd-border: #35515b;
  color: var(--wd-text);
  background: #14242d;
  border: 1px solid #30414b;
  margin-top: 40px;
  padding: clamp(16px, 3vw, 28px);
  border-radius: 18px;
  font-family: inherit;
}
.dashboard-header, .card-header, .stage-label {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
}
.dashboard-header { align-items: center; flex-wrap: wrap; margin-bottom: 24px; }
.dashboard-header h2 { font-size: clamp(1.45rem, 3vw, 2rem); margin: 3px 0 6px; }
.eyebrow { color: var(--accent); text-transform: uppercase; letter-spacing: .11em; font-weight: 700; font-size: .73rem; margin: 0; }
.dashboard-date, .source-note, .card-description, .footer-note { color: var(--wd-muted); }
.dashboard-date { margin: 0; text-transform: capitalize; }
.source-note { font-size: .8rem; }
.section-title { margin: 24px 0 12px; font-size: 1.05rem; }
.summary-grid, .metric-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 210px), 1fr));
  gap: 14px;
}
.wellness-card {
  border: 1px solid var(--wd-border);
  background: var(--wd-card);
  border-radius: 15px;
  padding: 17px;
  min-width: 0;
}
.card-header h4 { font-size: .88rem; line-height: 1.35; font-weight: 600; margin: 0; }
.source-pill { flex-shrink: 0; background: #233942; color: #d3e9e7; padding: 4px 8px; border-radius: 999px; font-size: .71rem; }
.card-value { margin: 18px 0 9px; font-size: clamp(1.35rem, 2.8vw, 1.85rem); font-weight: 750; line-height: 1.2; overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
.card-value small { font-size: .77rem; font-weight: 500; color: var(--wd-muted); }
.card-description { margin: 0; font-size: .8rem; line-height: 1.4; }
.detail-section { margin-top: 20px; }
.stage-grid { border: 1px solid var(--wd-border); background: var(--wd-card); border-radius: 15px; padding: 18px; display: grid; gap: 17px; }
.stage-row { display: grid; gap: 7px; }
.stage-label { font-size: .84rem; }
.stage-label strong { font-variant-numeric: tabular-nums; }
.stage-row progress { display: block; width: 100%; height: 10px; appearance: none; border: 0; border-radius: 20px; overflow: hidden; background: #0d1b23; }
.stage-row progress::-webkit-progress-bar { background: #0d1b23; border-radius: 20px; }
.stage-row progress::-webkit-progress-value { background: var(--progress-color); border-radius: 20px; }
.stage-row progress::-moz-progress-bar { background: var(--progress-color); border-radius: 20px; }
.compact-card .card-value { margin-top: 15px; }
.status-message { background: var(--wd-card); padding: 24px; border-radius: 14px; border: 1px solid var(--wd-border); }
.status-error { color: #ffc3ae; }
.footer-note { font-size: .76rem; margin: 24px 0 0; line-height: 1.6; }
@media (max-width: 480px) {
  .wellness-dashboard { padding: 14px; }
  .summary-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
  .summary-grid .wellness-card { padding: 12px; }
  .summary-grid .card-header { flex-direction: column; }
  .summary-grid .card-value { font-size: 1.25rem; }
  .metric-grid { grid-template-columns: 1fr; }
}
</style>
