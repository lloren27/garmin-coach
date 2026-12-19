<script setup>
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'

const props = defineProps({ account: { type: Object, default: () => ({}) } })
const emit = defineEmits(['unauthorized'])

const SPORTS = {
  running: 'Carrera', trail: 'Trail', cycling: 'Ciclismo', gravel: 'Gravel', mtb: 'BTT',
  triathlon: 'Triatlón', duathlon: 'Duatlón', swimming: 'Natación', hyrox: 'Hyrox', other: 'Otro',
}
const COUNTRIES = {
  ES: 'España', PT: 'Portugal', FR: 'Francia', AD: 'Andorra', IT: 'Italia', DE: 'Alemania',
  GB: 'Reino Unido', BE: 'Bélgica', NL: 'Países Bajos', CH: 'Suiza', AT: 'Austria', US: 'Estados Unidos', '': 'Otro',
}
const EXPORT_LABELS = {
  none: '', pending: 'Pendiente de añadir a intervals.icu', exported: 'En tu calendario de intervals.icu',
  failed: 'No se pudo añadir a intervals.icu',
}

const goals = ref([])
const loading = ref(true)
const error = ref('')
const notice = ref('')
const busy = ref(false)
const search = reactive({ q: '', sport: '', from: '' })
const results = ref(null)
const upcoming = ref([])
const choosing = ref(null)
const goalForm = reactive({ priority: 'A', course_name: '', target_kind: 'finish', target_value: '' })
const creating = ref(false)
const duplicates = ref([])
const eventForm = reactive({
  name: '', sport: 'running', start_date: '', city: '', country: 'ES', website: '',
  course_name: '', distance_km: '', elevation_m: '', visibility: 'public',
})
const confirmExport = ref(null)
const WEEKDAYS = ['Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb', 'Dom']
const planForm = reactive({
  days: [1, 2, 3, 5, 6], weekly_hours: '', long_day: 6, strength_sessions: 1, secondary_sessions: 3,
  fatigue_reported: false, intensity_mode: '', ftp: '',
  threshold_pace: '', max_run_days: '', max_long_min: '', calibration: '', calibration_test: '',
})
const planPreview = ref(null)
const planSaved = ref('')
const confirmPlan = ref(false)
const adding = ref(false)
// Once a proposal is shown, changing "Ajustes del plan" recomputes it (nothing is saved).
let refreshTimer = null
watch(planForm, () => {
  if (!planPreview.value) return
  clearTimeout(refreshTimer)
  refreshTimer = setTimeout(() => { if (planForm.days.length >= 2) previewPlan() }, 600)
}, { deep: true })
function weekLabel(week, index) {
  return index === 0 ? `Esta semana (${dateLabel(week.week_start)})` : dateLabel(week.week_start)
}
const secondaryLabel = computed(() => {
  const main = goals.value.find((g) => g.priority === 'A') || goals.value[0]
  const sports = main?.event?.sports || []
  return sports.some((sport) => ['running', 'trail'].includes(sport)) ? 'Sesiones de bici' : 'Sesiones de carrera a pie'
})
const isRunPlan = computed(() => secondaryLabel.value === 'Sesiones de bici')
const intensityOptions = computed(() => (isRunPlan.value ? RUN_INTENSITY_MODES : INTENSITY_MODES))
const hasActivePlan = ref(false)
async function loadActivePlan() {
  try {
    const body = await api('/api/web/training-plan')
    const end = body?.plan?.end_date
    hasActivePlan.value = Boolean(end && end >= new Date().toISOString().slice(0, 10))
  } catch {
    hasActivePlan.value = false
  }
  if (hasActivePlan.value) await loadCalibration()
}
// Calibration test (Stage 5): once its run is synced, the result is shown and applied to the
// profile only after the athlete confirms.
const calibration = ref(null)
const confirmCalibration = ref(false)
async function loadCalibration() {
  try {
    calibration.value = await api('/api/web/goals/calibration')
  } catch {
    calibration.value = null
  }
}
async function applyCalibration() {
  const result = calibration.value?.result || {}
  const update = {}
  if (result.threshold_pace) update.running_threshold_pace = result.threshold_pace
  if (result.lactate_hr) update.lactate_hr = result.lactate_hr
  if (!Object.keys(update).length) return
  busy.value = true
  error.value = ''
  try {
    await api('/api/web/profile', { method: 'PATCH', body: JSON.stringify(update) })
    confirmCalibration.value = false
    calibration.value = { ...calibration.value, applied: true }
    notice.value = 'Perfil actualizado con tus zonas nuevas. Pulsa «Crear mi plan» para recalcular el plan con ellas.'
  } catch (cause) {
    if (cause.status !== 401) error.value = cause.message
  } finally {
    busy.value = false
  }
}
const CALIBRATION_TESTS = { '30min': '30 min a tope', '5k': '5 km a tope', talk: '30 min de conversación' }
const CALIBRATION_REASONS = {
  missing: 'No tengo datos de tus zonas de carrera.',
  stale: 'Tus zonas tienen más de 6 meses.',
  discrepancy: 'Tu perfil y tus relojes no coinciden.',
  estimate: 'Tus zonas son una estimación a partir de tus entrenos.',
  requested: 'Has pedido calibrar tus zonas.',
}
function chooseCalibration(mode) {
  planForm.calibration = mode
}
const READINESS = { normal: 'Normal', controlled: 'Controlada', recovery: 'Descarga' }
const INTENSITY_MODES = { power: 'Potencia', hr: 'Pulso', rpe: 'Sensaciones' }
const RUN_INTENSITY_MODES = { pace: 'Ritmo', hr: 'Pulso', rpe: 'Sensaciones' }
const PACE_SOURCES = {
  request: 'indicado por ti', profile: 'perfil', garmin_lactate: 'umbral de lactato de Garmin',
  garmin_prediction: 'predicción de Garmin', race_result: 'tu última carrera', fastest_run: 'estimado de tus entrenos',
}
const RUN_CATEGORIES = { '5k': '5K', '10k': '10K', half: 'Media maratón', marathon: 'Maratón', trail: 'Trail' }
const FTP_SOURCES = { request: 'indicado por ti', profile: 'perfil', best_20min: 'mejor 20 min × 0,95', intervals_eftp: 'eFTP de intervals.icu' }
function hoursLabel(minutes) {
  if (!minutes) return ''
  const h = Math.floor(minutes / 60)
  const m = Math.round(minutes % 60)
  return m ? `${h} h ${String(m).padStart(2, '0')}` : `${h} h`
}
const cyclingSummary = computed(() => {
  const info = planPreview.value?.goal_plan?.cycling
  if (!info) return ''
  const parts = [`Intensidad por ${INTENSITY_MODES[info.intensity_mode].toLowerCase()}`]
  if (info.ftp) parts.push(`FTP de trabajo ${info.ftp} W (${FTP_SOURCES[info.ftp_source] || info.ftp_source})`)
  const course = info.course || {}
  if (course.distance_km) {
    const elevation = course.elevation_m != null ? `, ${String(Math.round(course.elevation_m)).replace(/\B(?=(\d{3})+(?!\d))/g, '.')} m` : ''
    parts.push(`recorrido ${course.distance_km} km${elevation}`)
  }
  if (course.race_minutes) parts.push(`carrera ≈ ${hoursLabel(course.race_minutes)}`)
  return parts.join(' · ')
})
const runningSummary = computed(() => {
  const info = planPreview.value?.goal_plan?.running
  if (!info || !info.course) return ''
  const parts = [`${RUN_CATEGORIES[info.course.category] || 'Carrera'}`, `intensidad por ${RUN_INTENSITY_MODES[info.intensity_mode].toLowerCase()}`]
  if (info.threshold_pace) parts.push(`ritmo umbral ${info.threshold_pace}/km (${PACE_SOURCES[info.threshold_source] || info.threshold_source})`)
  if (info.pace_zones?.easy) parts.push(`suave ${info.pace_zones.easy}/km`)
  if (info.race_time) parts.push(`carrera ≈ ${info.race_time}${info.race_pace && info.course.category !== 'trail' ? ` a ${info.race_pace}/km` : ''}`)
  return parts.join(' · ')
})
const calibrationOffer = computed(() => planPreview.value?.goal_plan?.running?.calibration || null)

function planRequest() {
  const availability = {
    days: [...planForm.days].sort(), long_day: planForm.days.includes(planForm.long_day) ? planForm.long_day : Math.max(...planForm.days),
    strength_sessions: Number(planForm.strength_sessions),
    secondary_sessions: Number(planForm.secondary_sessions),
  }
  if (planForm.weekly_hours) availability.weekly_hours = Number(planForm.weekly_hours)
  const request = { availability, fatigue_reported: planForm.fatigue_reported }
  if (planForm.intensity_mode && planForm.intensity_mode in intensityOptions.value) request.intensity_mode = planForm.intensity_mode
  if (planForm.ftp && !isRunPlan.value) request.ftp = Number(planForm.ftp)
  if (planForm.threshold_pace) request.threshold_pace = planForm.threshold_pace.trim()
  const limits = {}
  if (planForm.max_run_days) limits.max_run_days = Number(planForm.max_run_days)
  if (planForm.max_long_min) limits.max_long_min = Number(planForm.max_long_min)
  if (Object.keys(limits).length && isRunPlan.value) request.run_limits = limits
  if (planForm.calibration) request.calibration = planForm.calibration
  if (planForm.calibration_test) request.calibration_test = planForm.calibration_test
  return request
}

async function previewPlan() {
  busy.value = true
  error.value = ''
  planSaved.value = ''
  confirmPlan.value = false
  try {
    planPreview.value = (await api('/api/web/goals/plan/preview', { method: 'POST', body: JSON.stringify(planRequest()) })).plan
  } catch (cause) {
    if (cause.status !== 401) error.value = cause.message
  } finally {
    busy.value = false
  }
}

async function savePlan() {
  busy.value = true
  error.value = ''
  try {
    await api('/api/web/goals/plan', { method: 'POST', body: JSON.stringify({ ...planRequest(), confirm: true }) })
    planSaved.value = 'Plan guardado como tu plan activo. El anterior queda en el historial.'
    confirmPlan.value = false
    hasActivePlan.value = true
  } catch (cause) {
    if (cause.status !== 401) error.value = cause.message
  } finally {
    busy.value = false
  }
}

const ADJUST_REASONS = {
  fatigue: 'Estoy cansado', poor_sleep: 'He dormido mal', missed_session: 'He perdido una sesión',
  availability: 'Cambian mis días disponibles', pain: 'Tengo dolor al correr',
}
const adjustReason = ref('fatigue')
const adjustment = ref(null)
const confirmAdjust = ref(false)

async function proposeAdjustment(confirm = false) {
  busy.value = true
  error.value = ''
  try {
    const body = await api('/api/web/goals/plan/adjust', {
      method: 'POST', body: JSON.stringify({ ...planRequest(), reason: adjustReason.value, ...(confirm ? { confirm: true } : {}) }),
    })
    adjustment.value = body.proposal
    confirmAdjust.value = false
    if (body.saved) {
      adjustment.value = null
      notice.value = 'Ajuste aplicado: tu plan activo se ha actualizado. El anterior queda en el historial.'
    }
  } catch (cause) {
    if (cause.status !== 401) error.value = cause.message
  } finally {
    busy.value = false
  }
}

function weekdayLabel(value) {
  return WEEKDAYS[(new Date(`${value}T12:00:00Z`).getUTCDay() + 6) % 7]
}

async function api(url, options = {}) {
  const init = { credentials: 'same-origin', ...options }
  if (options.body) {
    init.headers = { 'Content-Type': 'application/json', 'X-CSRF-Token': props.account.csrf_token || '' }
  }
  const response = await fetch(url, init)
  if (response.status === 401) {
    emit('unauthorized')
    throw Object.assign(new Error('Sesión caducada'), { status: 401 })
  }
  const body = await response.json().catch(() => ({}))
  if (!response.ok) {
    const detail = typeof body.detail === 'string' ? body.detail : ''
    throw Object.assign(new Error(friendlyError(detail)), { status: response.status, detail })
  }
  return body
}

function friendlyError(detail) {
  const known = {
    'this event is already an active goal': 'Ese evento ya es uno de tus objetivos.',
    'name is too short': 'El nombre es demasiado corto.',
    'start_date is required': 'Indica la fecha del evento.',
    'start_date must be within the last year or the next three': 'La fecha debe estar entre el año pasado y los próximos tres.',
    'website must start with http:// or https://': 'La web debe empezar por http:// o https://.',
    'time target must be H:MM or H:MM:SS': 'Escribe el tiempo como H:MM o H:MM:SS.',
    'country must be an ISO code like ES': 'Elige el país de la lista.',
    'sports must list 1 to 6 sports': 'Elige un deporte.',
    'unknown sport': 'Elige un deporte de la lista.',
    'start_date must be YYYY-MM-DD': 'La fecha no es válida.',
    'name is required': 'Escribe el nombre del evento.',
    'course name is required': 'Pon nombre al recorrido o deja vacíos distancia y desnivel.',
    'distance_km out of range': 'La distancia no es válida.',
    'elevation_m out of range': 'El desnivel no es válido.',
    'target.value is required': 'Escribe el valor de la meta.',
    'target.value must be a whole number': 'La meta debe ser un número entero.',
    'course_name is not one of the event\'s courses': 'Ese recorrido no es de este evento.',
  }
  return known[detail] || (detail ? `No se pudo guardar: ${detail}` : 'No se pudo completar la acción.')
}

function dateLabel(value) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value || '')) return 'Sin fecha'
  return new Intl.DateTimeFormat('es-ES', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' })
    .format(new Date(`${value}T12:00:00Z`))
}

function weeksUntil(value) {
  const days = Math.round((new Date(`${value}T12:00:00Z`) - Date.now()) / 86400000)
  if (days < 0) return 'ya pasó'
  if (days < 7) return `en ${days} día${days === 1 ? '' : 's'}`
  const weeks = Math.floor(days / 7)
  return `en ${weeks} semana${weeks === 1 ? '' : 's'}`
}

function sportsLabel(sports) {
  return (sports || []).map((sport) => SPORTS[sport] || sport).join(' · ')
}

function placeLabel(event) {
  return [event.city, event.region, event.country].filter(Boolean).join(', ')
}

function targetLabel(target) {
  if (!target || target.kind === 'finish') return 'Terminar'
  if (target.kind === 'time') return `Tiempo ${target.value}`
  if (target.kind === 'position') return `Puesto ${target.value}`
  if (target.kind === 'power') return `${target.value} W`
  return target.value
}

async function loadGoals() {
  loading.value = true
  error.value = ''
  try {
    goals.value = (await api('/api/web/goals')).goals
  } catch (cause) {
    if (cause.status !== 401) error.value = 'No se pudieron cargar tus objetivos.'
  } finally {
    loading.value = false
  }
}

async function loadUpcoming() {
  try {
    upcoming.value = (await api('/api/web/events')).events
  } catch (cause) {
    upcoming.value = []
  }
}

function openCreate() {
  creating.value = true
  duplicates.value = []
  eventForm.name = search.q.trim()
  if (search.sport) eventForm.sport = search.sport
  Object.assign(goalForm, { priority: 'A', course_name: '', target_kind: 'finish', target_value: '' })
}

async function runSearch() {
  busy.value = true
  notice.value = ''
  error.value = ''
  choosing.value = null
  const params = new URLSearchParams()
  if (search.q.trim()) params.set('q', search.q.trim())
  if (search.sport) params.set('sport', search.sport)
  if (search.from) params.set('from', search.from)
  try {
    results.value = (await api(`/api/web/events?${params}`)).events
    if (!results.value.length) openCreate()
  } catch (cause) {
    if (cause.status !== 401) error.value = cause.message
  } finally {
    busy.value = false
  }
}

function startGoal(event) {
  choosing.value = event
  Object.assign(goalForm, { priority: 'A', course_name: event.courses?.[0]?.name || '', target_kind: 'finish', target_value: '' })
}

async function saveGoal() {
  busy.value = true
  error.value = ''
  const target = goalForm.target_kind === 'finish'
    ? { kind: 'finish' }
    : { kind: goalForm.target_kind, value: goalForm.target_value.trim() }
  try {
    const goal = await api('/api/web/goals', {
      method: 'POST',
      body: JSON.stringify({
        event_id: choosing.value.id, priority: goalForm.priority,
        course_name: goalForm.course_name || null, target,
      }),
    })
    choosing.value = null
    results.value = null
    creating.value = false
    adding.value = false
    duplicates.value = []
    await Promise.all([loadGoals(), loadUpcoming()])
    notice.value = `«${goal.event.name}» añadido a tus objetivos.`
    confirmExport.value = goal.id
  } catch (cause) {
    if (cause.status !== 401) error.value = cause.message
  } finally {
    busy.value = false
  }
}

function eventPayload() {
  const courseName = eventForm.course_name.trim() || (eventForm.distance_km || eventForm.elevation_m ? 'Recorrido' : '')
  const course = courseName
    ? [{
        name: courseName,
        ...(eventForm.distance_km ? { distance_km: Number(eventForm.distance_km) } : {}),
        ...(eventForm.elevation_m ? { elevation_m: Number(eventForm.elevation_m) } : {}),
      }]
    : []
  return {
    name: eventForm.name.trim(), sports: [eventForm.sport], start_date: eventForm.start_date,
    city: eventForm.city.trim() || null, country: eventForm.country.trim() || null,
    website: eventForm.website.trim() || null, courses: course, visibility: eventForm.visibility,
  }
}

async function createEvent(force = false) {
  busy.value = true
  error.value = ''
  let event = null
  try {
    const body = await api(`/api/web/events${force ? '?force=true' : ''}`, {
      method: 'POST', body: JSON.stringify(eventPayload()),
    })
    if (body.created) event = body.event
    else duplicates.value = body.duplicates
  } catch (cause) {
    if (cause.status !== 401) error.value = cause.message
  } finally {
    busy.value = false
  }
  if (!event) return
  // Creating an event from here always means "this is my goal": save both in one step.
  choosing.value = event
  goalForm.course_name = event.courses?.[0]?.name || ''
  await saveGoal()
}

const editing = ref(null)
const editForm = reactive({
  priority: 'A', course_name: '', target_kind: 'finish', target_value: '',
  name: '', start_date: '', city: '', country: '', website: '', courses: [],
})

function startEventEdit(event, resume = false) {
  choosing.value = null
  startEdit({ id: null, priority: 'A', course_name: '', target: { kind: 'finish' }, event, resume })
}
function startEdit(goal) {
  editing.value = goal
  nextTick(() => document.querySelector('.goal-edit')?.scrollIntoView?.({ behavior: 'smooth', block: 'start' }))
  const target = goal.target || { kind: 'finish' }
  Object.assign(editForm, {
    priority: goal.priority, course_name: goal.course_name || '', target_kind: target.kind,
    target_value: target.value != null ? String(target.value) : '',
    name: goal.event.name, start_date: goal.event.start_date, city: goal.event.city || '',
    country: goal.event.country || '', website: goal.event.website || '',
    courses: (goal.event.courses || []).map((c) => ({
      name: c.name, distance_km: c.distance_km ?? '', elevation_m: c.elevation_m ?? '',
    })),
  })
  if (!editForm.courses.length) editForm.courses.push({ name: '', distance_km: '', elevation_m: '' })
}

async function saveEdit() {
  const goal = editing.value
  let updatedEvent = null
  busy.value = true
  error.value = ''
  try {
    if (goal.event.mine) {
      const courses = editForm.courses
        .filter((c) => c.name.trim() || c.distance_km || c.elevation_m)
        .map((c) => ({
          name: c.name.trim() || 'Recorrido',
          ...(c.distance_km !== '' ? { distance_km: Number(c.distance_km) } : {}),
          ...(c.elevation_m !== '' ? { elevation_m: Number(c.elevation_m) } : {}),
        }))
      updatedEvent = await api(`/api/web/events/${goal.event.id}`, {
        method: 'PATCH',
        body: JSON.stringify({
          name: editForm.name.trim(), start_date: editForm.start_date, city: editForm.city.trim() || null,
          country: editForm.country || null, website: editForm.website.trim() || null, courses,
        }),
      })
      if (!editForm.course_name && courses.length) editForm.course_name = courses[0].name
      if (editForm.course_name && !courses.some((c) => c.name === editForm.course_name)) {
        editForm.course_name = courses[0]?.name || ''
      }
    }
    if (goal.id) {
      const target = editForm.target_kind === 'finish'
        ? { kind: 'finish' } : { kind: editForm.target_kind, value: editForm.target_value.trim() }
      await api(`/api/web/goals/${goal.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ priority: editForm.priority, course_name: editForm.course_name || null, target }),
      })
    }
    editing.value = null
    if (results.value) results.value = null
    await Promise.all([loadGoals(), loadUpcoming()])
    notice.value = goal.id ? 'Objetivo actualizado.' : 'Evento actualizado.'
    if (goal.resume && updatedEvent?.id) startGoal({ ...goal.event, ...updatedEvent, mine: true })
  } catch (cause) {
    if (cause.status !== 401) error.value = cause.message
  } finally {
    busy.value = false
  }
}

async function updateGoal(goal, changes, message) {
  busy.value = true
  error.value = ''
  try {
    await api(`/api/web/goals/${goal.id}`, { method: 'PATCH', body: JSON.stringify(changes) })
    await loadGoals()
    notice.value = message
  } catch (cause) {
    if (cause.status !== 401) error.value = cause.message
  } finally {
    busy.value = false
    confirmExport.value = null
  }
}

onMounted(() => Promise.all([loadGoals(), loadUpcoming(), loadActivePlan()]))
</script>

<template>
  <section class="goals-view" :aria-busy="busy || loading">
    <div class="page-heading">
      <div>
        <div class="eyebrow">HACIA DÓNDE VAS</div>
        <h1 tabindex="-1">Objetivos</h1>
        <p class="intro-copy">Busca tus carreras y eventos, o créalos si no aparecen. El coach planifica a partir de ellos.</p>
      </div>
    </div>

    <p v-if="error" class="training-plan-message" role="alert">{{ error }}</p>
    <p v-if="notice" class="training-plan-message" role="status">{{ notice }}</p>

    <div v-if="loading" class="loading-panel" role="status">Cargando tus objetivos…</div>
    <ul v-else-if="goals.length" class="goal-list">
      <li v-for="goal in goals" :key="goal.id" class="goal-card">
        <div class="goal-main">
          <span class="goal-priority" :data-priority="goal.priority">{{ goal.priority }}</span>
          <div>
            <strong>{{ goal.event.name }}</strong>
            <div class="goal-meta">
              {{ dateLabel(goal.event.start_date) }} · {{ weeksUntil(goal.event.start_date) }}
              · {{ sportsLabel(goal.event.sports) }}<span v-if="goal.course_name"> · {{ goal.course_name }}<template
                v-for="course in (goal.event.courses || []).filter((c) => c.name === goal.course_name && c.distance_km)"
                :key="course.name"> ({{ course.distance_km }} km)</template></span>
              · {{ targetLabel(goal.target) }}
            </div>
            <div v-if="EXPORT_LABELS[goal.intervals_export]" class="goal-meta">{{ EXPORT_LABELS[goal.intervals_export] }}</div>
          </div>
        </div>
        <div class="goal-actions">
          <template v-if="confirmExport === goal.id">
            <span>¿Añadir a tu calendario de intervals.icu como RACE_{{ goal.priority }}?</span>
            <button class="secondary-button" type="button" :disabled="busy"
              @click="updateGoal(goal, { export_to_intervals: true }, 'Se añadirá a intervals.icu en la próxima sincronización.')">Sí, añadir</button>
            <button class="text-button" type="button" @click="confirmExport = null">No</button>
          </template>
          <template v-else>
            <button v-if="goal.intervals_export === 'none' || goal.intervals_export === 'failed'" class="text-button"
              type="button" @click="confirmExport = goal.id">Añadir a intervals.icu</button>
            <button class="text-button" type="button" @click="startEdit(goal)">Editar</button>
            <button class="text-button" type="button" :disabled="busy"
              @click="updateGoal(goal, { status: 'done' }, 'Objetivo marcado como hecho.')">Hecho</button>
            <button class="text-button" type="button" :disabled="busy"
              @click="updateGoal(goal, { status: 'cancelled' }, 'Objetivo quitado.')">Quitar</button>
          </template>
        </div>
      </li>
    </ul>
    <p v-else class="training-plan-empty">Aún no tienes objetivos. Busca tu próxima carrera.</p>

    <form v-if="editing" class="goal-form goal-edit" @submit.prevent="saveEdit">
      <h2>Editar: {{ editing.event.name }}</h2>
      <template v-if="editing.id">
      <label for="edit-priority">Prioridad</label>
      <select id="edit-priority" v-model="editForm.priority">
        <option value="A">A · Carrera principal</option>
        <option value="B">B · Importante</option>
        <option value="C">C · Preparación</option>
      </select>
      <label for="edit-target">Meta</label>
      <select id="edit-target" v-model="editForm.target_kind">
        <option value="finish">Terminar</option>
        <option value="time">Tiempo</option>
        <option value="position">Puesto</option>
        <option value="power">Potencia media (W)</option>
        <option value="other">Otra</option>
      </select>
      <input v-if="editForm.target_kind !== 'finish'" v-model="editForm.target_value" aria-label="Valor de la meta editada"
        :placeholder="editForm.target_kind === 'time' ? 'H:MM' : ''" required />
      </template>
      <template v-if="editing.event.mine">
        <label for="edit-name">Nombre del evento</label>
        <input id="edit-name" v-model="editForm.name" required minlength="3" maxlength="200" />
        <label for="edit-date">Fecha</label>
        <input id="edit-date" v-model="editForm.start_date" type="date" required />
        <label for="edit-city">Ciudad</label>
        <input id="edit-city" v-model="editForm.city" maxlength="100" />
        <label for="edit-country">País</label>
        <select id="edit-country" v-model="editForm.country">
          <option v-for="(label, code) in COUNTRIES" :key="code" :value="code">{{ label }}</option>
        </select>
        <label for="edit-web">Web</label>
        <input id="edit-web" v-model="editForm.website" type="url" maxlength="500" placeholder="https://" />
        <template v-for="(course, index) in editForm.courses" :key="index">
          <label :for="`edit-course-${index}`">Recorrido</label>
          <div class="goal-course-row">
            <input :id="`edit-course-${index}`" v-model="course.name" maxlength="80" placeholder="Nombre" />
            <input v-model="course.distance_km" type="number" min="0.1" max="1000" step="0.1" aria-label="Distancia (km)" placeholder="km" />
            <input v-model="course.elevation_m" type="number" min="0" step="1" aria-label="Desnivel (m)" placeholder="m+" />
            <label v-if="editing.id" class="goal-check"><input v-model="editForm.course_name" type="radio" :value="course.name" /> El mío</label>
          </div>
        </template>
        <button class="text-button" type="button" @click="editForm.courses.push({ name: '', distance_km: '', elevation_m: '' })">
          Añadir recorrido</button>
      </template>
      <p v-else class="goal-meta">Este evento lo creó otra persona o viene de intervals.icu: puedes cambiar tu prioridad, recorrido y meta, pero no los datos del evento.</p>
      <template v-if="!editing.event.mine && editing.event.courses?.length">
        <label for="edit-course">Recorrido</label>
        <select id="edit-course" v-model="editForm.course_name">
          <option v-for="course in editing.event.courses" :key="course.name" :value="course.name">
            {{ course.name }}<template v-if="course.distance_km"> · {{ course.distance_km }} km</template></option>
        </select>
      </template>
      <button class="primary-button" type="submit" :disabled="busy">Guardar cambios</button>
      <button class="text-button" type="button" @click="editing = null">Cancelar</button>
    </form>

    <section v-if="goals.length" class="goal-form goal-plan" aria-label="Plan hacia tus objetivos">
      <h2>Tu plan hacia estos objetivos</h2>
      <p class="goal-meta">Crea las próximas semanas hasta tus carreras con tus días disponibles. Primero verás la propuesta; no se guarda hasta que la confirmes.</p>
      <button class="primary-button" type="button" :disabled="busy || planForm.days.length < 2" @click="previewPlan">Crear mi plan</button>
      <details class="goal-settings">
      <summary>Ajustes del plan</summary>
      <div class="goal-settings-grid">
      <span>Días disponibles</span>
      <div class="goal-days">
        <label v-for="(label, index) in WEEKDAYS" :key="label" class="goal-check">
          <input v-model="planForm.days" type="checkbox" :value="index" /> {{ label }}</label>
      </div>
      <label for="plan-long">Día largo</label>
      <select id="plan-long" v-model.number="planForm.long_day">
        <option v-for="index in planForm.days" :key="index" :value="index">{{ WEEKDAYS[index] }}</option>
      </select>
      <label for="plan-hours">Horas por semana</label>
      <input id="plan-hours" v-model="planForm.weekly_hours" type="number" min="2" max="30" step="0.5" placeholder="Automático" />
      <label for="plan-strength">Sesiones de fuerza</label>
      <select id="plan-strength" v-model.number="planForm.strength_sessions">
        <option v-for="n in [0, 1, 2, 3]" :key="n" :value="n">{{ n }}</option>
      </select>
      <label for="plan-secondary">{{ secondaryLabel }}</label>
      <select id="plan-secondary" v-model.number="planForm.secondary_sessions">
        <option v-for="n in [0, 1, 2, 3, 4]" :key="n" :value="n">{{ n }}</option>
      </select>
      <label for="plan-intensity">{{ isRunPlan ? 'Intensidad (carrera)' : 'Intensidad (bici)' }}</label>
      <select id="plan-intensity" v-model="planForm.intensity_mode">
        <option value="">Automático</option>
        <option v-for="(label, key) in intensityOptions" :key="key" :value="key">{{ label }}</option>
      </select>
      <template v-if="!isRunPlan">
        <label for="plan-ftp">FTP para el plan</label>
        <input id="plan-ftp" v-model="planForm.ftp" type="number" min="50" max="600" step="1" placeholder="Automático" />
      </template>
      <template v-if="isRunPlan || Number(planForm.secondary_sessions) > 0">
        <label for="plan-pace">Ritmo umbral (min/km)</label>
        <input id="plan-pace" v-model="planForm.threshold_pace" type="text" inputmode="numeric" placeholder="Automático, p. ej. 4:50" />
      </template>
      <template v-if="isRunPlan">
        <label for="plan-run-days">Días de carrera como máximo</label>
        <select id="plan-run-days" v-model="planForm.max_run_days">
          <option value="">Sin límite</option>
          <option v-for="n in [1, 2, 3, 4, 5, 6, 7]" :key="n" :value="n">{{ n }}</option>
        </select>
        <label for="plan-long-max">Fondo máximo (min)</label>
        <input id="plan-long-max" v-model="planForm.max_long_min" type="number" min="30" max="240" step="5" placeholder="Automático" />
        <label class="goal-check"><input id="plan-calibrate" :checked="planForm.calibration !== ''" type="checkbox"
          @change="planForm.calibration = $event.target.checked ? 'provisional' : ''" /> Quiero calibrar mis zonas</label>
      </template>
      <label class="goal-check"><input v-model="planForm.fatigue_reported" type="checkbox" /> Hoy estoy cansado</label>
      </div>
      </details>

      <div v-if="planPreview" class="goal-plan-preview">
        <p>
          Forma actual: CTL {{ planPreview.goal_plan.ctl ?? '—' }} · TSB {{ planPreview.goal_plan.tsb?.toFixed?.(0) ?? '—' }}
          · Semana {{ READINESS[planPreview.goal_plan.readiness] }}<span v-if="planPreview.goal_plan.reasons.length">
          ({{ planPreview.goal_plan.reasons.join(', ') }})</span>
        </p>
        <p v-if="cyclingSummary" class="goal-meta">{{ cyclingSummary }}</p>
        <p v-if="runningSummary" class="goal-meta">{{ runningSummary }}</p>
        <div v-if="calibrationOffer" class="goal-calibration" aria-label="Calibrar tus zonas">
          <h3>Calibra tus zonas</h3>
          <p>{{ CALIBRATION_REASONS[calibrationOffer.reason] || '' }} Te propongo una prueba para medirlas: {{ CALIBRATION_TESTS[calibrationOffer.test] }}.</p>
          <label for="plan-calibration-test">Prueba</label>
          <select id="plan-calibration-test" v-model="planForm.calibration_test">
            <option value="">La recomendada</option>
            <option v-for="(label, key) in CALIBRATION_TESTS" :key="key" :value="key">{{ label }}</option>
          </select>
          <div class="goal-calibration-actions">
            <button class="secondary-button" type="button" :aria-pressed="planForm.calibration === 'first'"
              @click="chooseCalibration('first')">Hacer primero la prueba</button>
            <button class="secondary-button" type="button" :aria-pressed="planForm.calibration !== 'first'"
              @click="chooseCalibration('provisional')">Empezar ya con zonas provisionales</button>
          </div>
          <p class="goal-meta">{{ calibrationOffer.mode === 'first'
            ? 'Esta semana solo está la prueba como sesión de calidad; el resto, suave.'
            : 'El plan empieza ya y la prueba ocupa la primera sesión de calidad.' }}
            Cuando se sincronice, te enseño el resultado y decides si actualizar tu perfil.</p>
        </div>
        <p v-for="warning in planPreview.goal_plan.warnings || []" :key="warning" class="training-plan-message" role="alert">{{ warning }}</p>
        <p class="goal-meta">Si cambias los «Ajustes del plan», la propuesta se recalcula sola. Para guardarla, pulsa «Usar este plan» al final.</p>
        <ol class="goal-macro">
          <li v-for="(week, index) in planPreview.goal_plan.macro" :key="week.week_start" :data-phase="week.phase">
            <strong>{{ weekLabel(week, index) }}</strong> · {{ week.label }} · {{ week.target_load }} TSS
            <span v-for="event in week.events" :key="event.date"> · 🏁 {{ event.name }}</span>
          </li>
        </ol>
        <p v-if="planPreview.goal_plan.load_done_this_week">Ya llevas {{ planPreview.goal_plan.load_done_this_week }} TSS esta semana<span
          v-if="planPreview.goal_plan.trained_today">; hoy ya has entrenado</span>, y se descuenta.</p>
        <h3>Próximos 7 días ({{ planPreview.goal_plan.week_load_planned }} de {{ planPreview.goal_plan.week_load_target }} TSS)</h3>
        <ul class="goal-week">
          <li v-for="session in planPreview.sessions" :key="session.sequence">
            <strong>{{ weekdayLabel(session.date) }} {{ dateLabel(session.date) }}</strong> · {{ session.title }}
            · {{ session.duration_min }} min<span v-if="session.optional"> (opcional)</span>
            <div class="goal-meta">{{ session.description }}</div>
          </li>
        </ul>
        <template v-if="confirmPlan">
          <p>Se guardará como tu plan activo y el actual pasará al historial. ¿Continuar?</p>
          <button class="primary-button" type="button" :disabled="busy" @click="savePlan">Sí, guardar plan</button>
          <button class="text-button" type="button" @click="confirmPlan = false">No</button>
        </template>
        <button v-else class="primary-button" type="button" :disabled="busy" @click="confirmPlan = true">Usar este plan</button>
      </div>
      <p v-if="planSaved" role="status">{{ planSaved }} <a href="/plan">Ver en Plan de entrenamiento</a></p>
    </section>

    <section v-if="calibration && ['ready', 'invalid', 'waiting'].includes(calibration.status)" class="goal-form goal-plan"
      aria-label="Resultado de la prueba de calibración">
      <h2>Prueba de calibración</h2>
      <p v-if="calibration.status === 'waiting'" class="goal-meta">Tenías «{{ calibration.title }}» el {{ dateLabel(calibration.date) }}. Cuando se sincronice la actividad, verás aquí tus zonas.</p>
      <template v-else-if="calibration.status === 'invalid'">
        <p v-for="warning in calibration.result?.warnings || []" :key="warning" class="training-plan-message" role="alert">{{ warning }}</p>
      </template>
      <template v-else>
        <p v-if="calibration.result.threshold_pace">Ritmo umbral <strong>{{ calibration.result.threshold_pace }}/km</strong><span
          v-if="calibration.result.previous_threshold_pace"> (antes {{ calibration.result.previous_threshold_pace }}/km)</span><span
          v-if="calibration.result.lactate_hr"> · pulso de umbral <strong>{{ calibration.result.lactate_hr }} lpm</strong><span
          v-if="calibration.result.previous_lactate_hr"> (antes {{ calibration.result.previous_lactate_hr }})</span></span>.</p>
        <p v-if="calibration.result.easy_pace">Tu zona suave: {{ calibration.result.easy_pace }}/km<span v-if="calibration.result.easy_hr">, {{ calibration.result.easy_hr }} lpm</span>. {{ calibration.result.next }}</p>
        <p v-for="warning in calibration.result.warnings || []" :key="warning" class="goal-meta">{{ warning }}</p>
        <template v-if="calibration.result.threshold_pace && !calibration.applied">
          <template v-if="confirmCalibration">
            <p>¿Guardar estos valores en tu perfil? Después podrás recalcular el plan con ellos.</p>
            <button class="primary-button" type="button" :disabled="busy" @click="applyCalibration">Sí, actualizar perfil</button>
            <button class="text-button" type="button" @click="confirmCalibration = false">No</button>
          </template>
          <button v-else class="primary-button" type="button" @click="confirmCalibration = true">Actualizar mi perfil</button>
        </template>
      </template>
    </section>

    <section v-if="goals.length && hasActivePlan" class="goal-form goal-plan" aria-label="Ajustar la semana">
      <h2>¿Cambia algo esta semana?</h2>
      <p class="goal-meta">Si estás cansado, has dormido mal, tienes dolor o pierdes una sesión, te propongo cómo cambiar los próximos días de tu plan. No se aplica hasta que lo confirmes.</p>
      <label for="adjust-reason">Motivo</label>
      <select id="adjust-reason" v-model="adjustReason">
        <option v-for="(label, key) in ADJUST_REASONS" :key="key" :value="key">{{ label }}</option>
      </select>
      <button class="secondary-button" type="button" :disabled="busy" @click="proposeAdjustment(false)">Proponer ajuste</button>
      <div v-if="adjustment" class="goal-plan-preview">
        <p>{{ adjustment.summary }} Las fases hasta tus objetivos no cambian. Carga de los próximos días: {{ adjustment.load_before }} → {{ adjustment.load_after }} TSS.</p>
        <p v-if="!adjustment.removed.length && !adjustment.added.length">No hace falta cambiar nada.</p>
        <ul v-else class="goal-week">
          <li v-for="item in adjustment.removed" :key="'r' + item.date + item.title">
            <s>{{ weekdayLabel(item.date) }} · {{ item.title }} · {{ item.duration_min }} min</s></li>
          <li v-for="item in adjustment.added" :key="'a' + item.date + item.title">
            <strong>{{ weekdayLabel(item.date) }} · {{ item.title }} · {{ item.duration_min }} min</strong></li>
        </ul>
        <template v-if="adjustment.removed.length || adjustment.added.length">
          <template v-if="confirmAdjust">
            <p>¿Aplicar este ajuste a tu plan activo?</p>
            <button class="primary-button" type="button" :disabled="busy" @click="proposeAdjustment(true)">Sí, aplicar</button>
            <button class="text-button" type="button" @click="confirmAdjust = false">No</button>
          </template>
          <button v-else class="primary-button" type="button" @click="confirmAdjust = true">Aplicar ajuste</button>
        </template>
      </div>
    </section>

    <button v-if="goals.length && !adding" class="secondary-button goal-add" type="button" @click="adding = true">Añadir objetivo</button>
    <template v-if="adding || !goals.length">
    <h2 v-if="goals.length">Añadir objetivo</h2>
    <form class="goal-search" role="search" @submit.prevent="runSearch">
      <label for="goal-q">Buscar carrera o evento</label>
      <input id="goal-q" v-model="search.q" type="search" maxlength="120" placeholder="Ej.: Castellón gravel" />
      <label for="goal-sport">Deporte</label>
      <select id="goal-sport" v-model="search.sport">
        <option value="">Todos</option>
        <option v-for="(label, key) in SPORTS" :key="key" :value="key">{{ label }}</option>
      </select>
      <label for="goal-from">Desde</label>
      <input id="goal-from" v-model="search.from" type="date" />
      <button class="secondary-button" type="submit" :disabled="busy">Buscar</button>
    </form>

    <p class="goal-meta">El buscador busca en el catálogo de trAIner (eventos creados por los usuarios y las carreras que tengas en intervals.icu). Si tu carrera no está, créala: quedará guardada para ti y para otros.</p>

    <div v-if="!results && upcoming.length" class="goal-results">
      <h2>Próximos eventos del catálogo</h2>
      <ul class="goal-list">
        <li v-for="event in upcoming" :key="event.id" class="goal-card">
          <div>
            <strong>{{ event.name }}</strong>
            <div class="goal-meta">{{ dateLabel(event.start_date) }} · {{ sportsLabel(event.sports) }}
              <span v-if="placeLabel(event)"> · {{ placeLabel(event) }}</span><span v-if="event.mine"> · creado por ti</span></div>
          </div>
          <span class="goal-actions">
            <button v-if="event.mine" class="text-button" type="button" @click="startEventEdit(event)">Editar evento</button>
            <button class="secondary-button" type="button" @click="startGoal(event)">Elegir como objetivo</button></span>
        </li>
      </ul>
    </div>

    <div v-if="results" class="goal-results">
      <p v-if="!results.length">No hemos encontrado ningún evento. Puedes crearlo.</p>
      <ul v-else class="goal-list">
        <li v-for="event in results" :key="event.id" class="goal-card">
          <div>
            <strong>{{ event.name }}</strong>
            <div class="goal-meta">{{ dateLabel(event.start_date) }} · {{ sportsLabel(event.sports) }}
              <span v-if="placeLabel(event)"> · {{ placeLabel(event) }}</span></div>
            <a v-if="event.website" :href="event.website" target="_blank" rel="noopener noreferrer">Web del evento</a>
          </div>
          <span class="goal-actions">
            <button v-if="event.mine" class="text-button" type="button" @click="startEventEdit(event)">Editar evento</button>
            <button class="secondary-button" type="button" @click="startGoal(event)">Elegir como objetivo</button></span>
        </li>
      </ul>
      <button v-if="!creating" class="text-button" type="button" @click="openCreate">
        ¿No aparece? Crear evento</button>
    </div>
    <button v-if="goals.length" class="text-button" type="button" @click="adding = false; results = null">Cerrar</button>
    </template>

    <form v-if="choosing" class="goal-form" @submit.prevent="saveGoal">
      <h2>Objetivo: {{ choosing.name }}</h2>
      <label for="goal-priority">Prioridad</label>
      <select id="goal-priority" v-model="goalForm.priority">
        <option value="A">A · Carrera principal</option>
        <option value="B">B · Importante</option>
        <option value="C">C · Preparación</option>
      </select>
      <template v-if="choosing.courses?.length">
        <label for="goal-course">Recorrido</label>
        <select id="goal-course" v-model="goalForm.course_name">
          <option v-for="course in choosing.courses" :key="course.name" :value="course.name">
            {{ course.name }}<template v-if="course.distance_km"> · {{ course.distance_km }} km</template>
          </option>
        </select>
      </template>
      <label for="goal-target">Meta</label>
      <select id="goal-target" v-model="goalForm.target_kind">
        <option value="finish">Terminar</option>
        <option value="time">Tiempo</option>
        <option value="position">Puesto</option>
        <option value="power">Potencia media (W)</option>
        <option value="other">Otra</option>
      </select>
      <input v-if="goalForm.target_kind !== 'finish'" v-model="goalForm.target_value" aria-label="Valor de la meta"
        :placeholder="goalForm.target_kind === 'time' ? 'H:MM' : ''" required />
      <button class="primary-button" type="submit" :disabled="busy">Guardar objetivo</button>
      <button v-if="choosing.mine" class="text-button" type="button" @click="startEventEdit(choosing, true)">
        ¿Distancia o datos mal? Editar el evento</button>
      <button class="text-button" type="button" @click="choosing = null">Cancelar</button>
    </form>

    <form v-if="creating && !choosing" class="goal-form" @submit.prevent="createEvent(false)">
      <h2>Crear evento</h2>
      <label for="event-name">Nombre</label>
      <input id="event-name" v-model="eventForm.name" required minlength="3" maxlength="200" />
      <label for="event-sport">Deporte</label>
      <select id="event-sport" v-model="eventForm.sport">
        <option v-for="(label, key) in SPORTS" :key="key" :value="key">{{ label }}</option>
      </select>
      <label for="event-date">Fecha</label>
      <input id="event-date" v-model="eventForm.start_date" type="date" required />
      <label for="event-city">Ciudad</label>
      <input id="event-city" v-model="eventForm.city" maxlength="100" />
      <label for="event-country">País</label>
      <select id="event-country" v-model="eventForm.country">
        <option v-for="(label, code) in COUNTRIES" :key="code" :value="code">{{ label }}</option>
      </select>
      <label for="event-course">Recorrido (opcional)</label>
      <input id="event-course" v-model="eventForm.course_name" maxlength="80" placeholder="Ej.: Largo" />
      <label for="event-distance">Distancia (km)</label>
      <input id="event-distance" v-model="eventForm.distance_km" type="number" min="0.1" step="0.1" />
      <label for="event-elevation">Desnivel (m)</label>
      <input id="event-elevation" v-model="eventForm.elevation_m" type="number" min="0" step="1" />
      <label for="event-web">Web</label>
      <input id="event-web" v-model="eventForm.website" type="url" maxlength="500" placeholder="https://" />
      <label for="event-priority">Prioridad del objetivo</label>
      <select id="event-priority" v-model="goalForm.priority">
        <option value="A">A · Carrera principal</option>
        <option value="B">B · Importante</option>
        <option value="C">C · Preparación</option>
      </select>
      <label for="event-target">Meta</label>
      <select id="event-target" v-model="goalForm.target_kind">
        <option value="finish">Terminar</option>
        <option value="time">Tiempo</option>
        <option value="position">Puesto</option>
        <option value="power">Potencia media (W)</option>
        <option value="other">Otra</option>
      </select>
      <input v-if="goalForm.target_kind !== 'finish'" v-model="goalForm.target_value" aria-label="Valor de la meta del evento"
        :placeholder="goalForm.target_kind === 'time' ? 'H:MM' : ''" required />
      <label class="goal-check"><input v-model="eventForm.visibility" type="checkbox" true-value="private" false-value="public" />
        Solo para mí (no lo verán otros usuarios)</label>

      <div v-if="duplicates.length" class="goal-duplicates" role="alert">
        <p>¿Es alguno de estos? Así evitamos duplicados.</p>
        <ul>
          <li v-for="event in duplicates" :key="event.id">
            {{ event.name }} · {{ dateLabel(event.start_date) }}
            <button class="text-button" type="button" @click="startGoal(event)">Usar este</button>
          </li>
        </ul>
        <button class="text-button" type="button" :disabled="busy" @click="createEvent(true)">No, es otro: crearlo y añadirlo</button>
      </div>
      <button v-else class="primary-button" type="submit" :disabled="busy">Crear evento y añadirlo a mis objetivos</button>
      <button class="text-button" type="button" @click="creating = false; duplicates = []">Cancelar</button>
    </form>
  </section>
</template>
