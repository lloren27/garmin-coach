<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import AppIcon from './AppIcon.vue'
import WorkoutProfile from './WorkoutProfile.vue'
import StrengthSession from './StrengthSession.vue'

const props = defineProps({ account: { type: Object, default: () => ({}) } })
const emit = defineEmits(['unauthorized'])
const result = ref(null)
const loading = ref(true)
const error = ref('')
const actionError = ref('')
const notice = ref('')
const capability = ref(false)
const writeCapability = ref(false)
const componentCapability = ref(false)
const selectedComponents = ref({})
const newSports = ref({})
const beforeComponents = ref({})
const otherSports = ref({})
const substitutionAccepted = ref({})
const history = ref([])
const selectedPlan = ref('')
const activePlanId = ref('')
const suggestions = ref({})
const suggestionsOpen = ref({})
const busy = ref(false)
const resultChoices = ref({})
const strengthLog = ref({})
let controller

const planStates = {
  current: 'En curso',
  not_started: 'Aún no ha comenzado',
  finished: 'Finalizado',
}
const sessionStatuses = {
  planned: 'Pendiente',
  completed: 'Completada',
  partial: 'Parcial',
  completed_as_planned: 'Completada según lo previsto',
  partially_completed: 'Completada parcialmente',
  substituted: 'Sustituida por otro deporte',
  manually_completed: 'Completada manualmente',
  skipped: 'Omitida',
}

function dateLabel(value) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value || '')) return 'Sin fecha'
  return new Intl.DateTimeFormat('es-ES', {
    day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC',
  }).format(new Date(`${value}T12:00:00Z`))
}

function startedAtLabel(value) {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  return new Intl.DateTimeFormat('es-ES', {
    dateStyle: 'medium', timeStyle: 'short', timeZone: 'Europe/Madrid',
  }).format(date)
}

async function loadPlan() {
  controller?.abort()
  controller = new AbortController()
  const request = controller
  loading.value = true
  error.value = ''
  result.value = null
  capability.value = false
  writeCapability.value = false
  try {
    const response = await fetch('/api/web/training-plan', {
      credentials: 'same-origin', signal: request.signal,
    })
    if (request.signal.aborted) return
    if (response.status === 401) {
      emit('unauthorized')
      return
    }
    if (response.status === 403 || response.status === 404) throw new Error('No tienes permiso para consultar este plan o ya no está disponible.')
    if (!response.ok) throw new Error('No se pudo cargar el plan. Inténtalo de nuevo.')
    result.value = await response.json()
    capability.value = result.value?.capabilities?.activity_links === true
    writeCapability.value = capability.value && result.value?.capabilities?.activity_writes === true
    componentCapability.value = capability.value && result.value?.capabilities?.components === true
    activePlanId.value = result.value?.plan?.id || ''
    selectedPlan.value = activePlanId.value
    suggestions.value = {}
    suggestionsOpen.value = {}
    if (capability.value) await loadHistory(request.signal)
    loadStrengthLog()
  } catch (cause) {
    if (!request.signal.aborted) error.value = cause instanceof TypeError
      ? 'No se pudo conectar con el servidor. Comprueba tu conexión.'
      : cause.message || 'No se pudo conectar con el servidor.'
  } finally {
    if (!request.signal.aborted) loading.value = false
  }
}


function messageFor(status) {
  if (status === 403 || status === 404) return 'No tienes permiso para acceder a este recurso o ya no está disponible.'
  if (status === 422) return 'La operación no es válida para el estado actual de la sesión.'
  return 'No se pudo completar la operación. Inténtalo de nuevo.'
}

function displayError(cause) {
  return cause.status ? cause.message : 'No se pudo conectar con el servidor. Comprueba tu conexión.'
}

async function api(url, options = {}) {
  const response = await fetch(url, { credentials: 'same-origin', ...options })
  if (response.status === 401) {
    emit('unauthorized')
    throw Object.assign(new Error('Tu sesión ha caducado.'), { status: 401 })
  }
  if (!response.ok) {
    const details = response.status === 409 ? await response.json().catch(() => ({})) : {}
    throw Object.assign(new Error(messageFor(response.status)), { status: response.status, detail: details.detail })
  }
  return response.json()
}

async function loadStrengthLog() {
  // Stage 7: which strength sessions of the plan are already logged (only when the plan has any).
  if (!(result.value?.plan?.sessions || []).some((session) => session.strength)) return
  try {
    const data = await api('/api/web/strength/sessions')
    const map = {}
    for (const item of data.sessions || []) if (item.plan_session_id) map[item.plan_session_id] = item
    strengthLog.value = map
  } catch {
    strengthLog.value = {}
  }
}

async function strengthLogged(session, logged) {
  strengthLog.value = { ...strengthLog.value, [session.id]: logged }
  notice.value = 'Sesión de fuerza registrada.'
  if (writeCapability.value && session.status === 'planned') await mutate(session, 'PATCH', '/result', { status: 'manually_completed' })
}

async function loadHistory(signal) {
  const data = await api('/api/web/training-plan/history', { signal })
  history.value = Array.isArray(data.plans) ? data.plans : []
}

async function refreshSelected() {
  if (!selectedPlan.value) return
  const data = await api(`/api/web/training-plan/${encodeURIComponent(selectedPlan.value)}`)
  result.value = data
  capability.value = data?.capabilities?.activity_links === true
  writeCapability.value = capability.value && data?.capabilities?.activity_writes === true
  componentCapability.value = capability.value && data?.capabilities?.components === true
  suggestions.value = {}
  suggestionsOpen.value = {}
}

async function selectPlan() {
  if (busy.value) return
  const previous = result.value?.plan?.id || ''
  busy.value = true
  actionError.value = ''
  notice.value = ''
  try { await refreshSelected() } catch (cause) {
    selectedPlan.value = previous
    actionError.value = displayError(cause)
  }
  finally { busy.value = false }
}

function sessionUrl(session) {
  return `/api/web/training-plan/${encodeURIComponent(selectedPlan.value)}/sessions/${encodeURIComponent(session.id)}`
}

const intensityLabels = { recovery: 'recuperación', easy: 'suave', low: 'baja', moderate: 'moderada', steady: 'sostenida', tempo: 'tempo', threshold: 'umbral', hard: 'alta', high: 'alta', very_hard: 'muy alta', max: 'máxima' }
const sportIcons = { running: 'running', cycling: 'cycling', swimming: 'swimming', strength: 'strength', recovery: 'recovery', none: 'rest' }

function sportIcon(sport) { return sportIcons[sport] || 'other' }
function intensityLabel(value) { return intensityLabels[String(value).toLowerCase()] || value }
function statusTone(status) {
  if (['completed', 'completed_as_planned', 'manually_completed'].includes(status)) return 'done'
  if (['partial', 'partially_completed', 'substituted'].includes(status)) return 'partial'
  if (status === 'skipped') return 'skipped'
  return 'pending'
}

const sportLabels = { running: 'Carrera', cycling: 'Ciclismo', swimming: 'Natación', strength: 'Fuerza', other: 'Otro', recovery: 'Recuperación', none: 'Descanso' }

function componentLabel(component) {
  return `${component.position + 1}. ${sportLabels[component.sport] || component.sport}`
}

function orderedComponents(session) {
  return [...(session.components || [])].sort((a, b) => a.position - b.position)
}

function sessionTitle(session) {
  const components = orderedComponents(session)
  if (componentCapability.value && components.length > 1) {
    return components.map(component => sportLabels[component.sport] || component.sport).join(' + ')
  }
  return session.title || session.session_type
}

function activitiesFor(session, component) {
  return (session.activities || []).filter(activity => activity.component_id === component.id)
}

function ungroupedActivities(session) {
  if (!componentCapability.value || !session.components?.length) return session.activities || []
  const ids = new Set(session.components.map(component => component.id))
  return (session.activities || []).filter(activity => !ids.has(activity.component_id))
}

function selectedComponent(session) {
  return session.components?.find(item => item.id === selectedComponents.value[session.id]) || session.components?.[0]
}

function componentCoverage(session) {
  const required = (session.components || []).filter(item => !['recovery', 'none'].includes(item.sport))
  return required.length > 0 && required.every(item => (session.activities || []).some(activity => activity.component_id === item.id))
}

function hasSubstitution(session) {
  return (session.activities || []).some(activity => activity.substitution_confirmed)
}

function suggestionUrl(session) {
  const query = new URLSearchParams()
  if (componentCapability.value && selectedComponent(session)) query.set('component_id', selectedComponent(session).id)
  if (otherSports.value[session.id]) query.set('include_other_sports', 'true')
  const suffix = query.toString()
  return `${sessionUrl(session)}/activity-suggestions${suffix ? `?${suffix}` : ''}`
}

function linkActivity(session, activity) {
  const fields = { activity_id: activity.id }
  if (componentCapability.value && session.components?.length > 1) fields.component_id = selectedComponent(session)?.id
  if (otherSports.value[session.id]) fields.confirm_substitution = true
  mutate(session, 'POST', '/activities', fields)
}

function addComponent(session) {
  const fields = { sport: newSports.value[session.id] || 'cycling' }
  if (beforeComponents.value[session.id]) fields.before_component_id = beforeComponents.value[session.id]
  mutate(session, 'POST', '/components', fields)
}

async function searchComponent(session, component) {
  if (selectedComponents.value[session.id] !== component.id) {
    selectedComponents.value[session.id] = component.id
    suggestionsOpen.value[session.id] = false
    otherSports.value[session.id] = false
  }
  await showSuggestions(session)
}

async function showSuggestions(session) {
  if (busy.value) return
  if (suggestionsOpen.value[session.id]) {
    suggestionsOpen.value = { ...suggestionsOpen.value, [session.id]: false }
    return
  }
  busy.value = true
  actionError.value = ''
  try {
    const data = await api(suggestionUrl(session))
    suggestions.value = { ...suggestions.value, [session.id]: data.activities || [] }
    substitutionAccepted.value = {}
    suggestionsOpen.value = { ...suggestionsOpen.value, [session.id]: true }
  } catch (cause) { actionError.value = displayError(cause) }
  finally { busy.value = false }
}

async function mutate(session, method, suffix, values = {}) {
  if (busy.value || !writeCapability.value) return
  busy.value = true
  actionError.value = ''
  notice.value = ''
  let saved = false
  try {
    await api(`${sessionUrl(session)}${suffix}`, {
      method,
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': props.account.csrf_token || '' },
      body: JSON.stringify({ expected_revision: result.value.plan.revision, ...values }),
    })
    saved = true
    await refreshSelected()
    notice.value = 'Cambios guardados.'
  } catch (cause) {
    if (saved) {
      actionError.value = 'El cambio se guardó, pero no se pudo actualizar el plan. Recarga antes de continuar.'
      result.value = null
    } else if (cause.status === 409 && cause.detail === 'Multiple components require Stage 2b') {
      actionError.value = 'Esta sesión tiene varios tramos. Activa Stage 2b para modificarla.'
    } else if (cause.status === 409) {
      try {
        await refreshSelected()
        actionError.value = 'El plan ha cambiado. Se han cargado los datos actuales; revisa y vuelve a intentarlo.'
      } catch (refreshError) {
        actionError.value = `El plan ha cambiado. No se pudo actualizar: ${refreshError.message}`
        result.value = null
      }
    } else actionError.value = displayError(cause)
  } finally { busy.value = false }
}

function resultOptions(session) {
  const linked = (session.activities || []).length > 0
  const complete = componentCapability.value && session.components?.length ? componentCoverage(session) : linked
  const substituted = componentCapability.value && hasSubstitution(session)
  if (session.status === 'planned') return [
    ...(complete && !substituted ? [{ value: 'completed_as_planned', label: 'Completada según lo previsto' }] : []),
    ...(complete && substituted ? [{ value: 'substituted', label: 'Sustituida por otro deporte' }] : []),
    { value: 'partially_completed', label: 'Completada parcialmente' },
    ...(!linked ? [{ value: 'manually_completed', label: 'Completada manualmente' }, { value: 'skipped', label: 'No realizada' }] : []),
  ]
  if (session.status === 'completed_as_planned') return [{ value: 'partially_completed', label: 'Completada parcialmente' }]
  if (session.status === 'partially_completed') return linked
    ? (complete ? [{ value: substituted ? 'substituted' : 'completed_as_planned', label: substituted ? 'Sustituida por otro deporte' : 'Completada según lo previsto' }] : [])
    : [{ value: 'manually_completed', label: 'Completada manualmente' }, { value: 'skipped', label: 'No realizada' }]
  return []
}

const environmentLabels = { outdoor: 'Exterior', indoor: 'Rodillo' }
const formatLabels = { zwo: 'ZWO · Zwift, MyWhoosh', fit: 'FIT · Garmin', mrc: 'MRC · otras apps de rodillo' }

function hours(minutesValue) {
  if (minutesValue == null) return '—'
  const m = Math.round(minutesValue)
  return m >= 60 ? `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, '0')}` : `${m} min`
}

function workoutUrl(session, format) {
  return `${sessionUrl(session)}/workout.${format}?environment=${encodeURIComponent(session.workout.environment)}`
}

async function chooseEnvironment(session, environment) {
  if (busy.value || !session.workout || session.workout.environment === environment) return
  busy.value = true
  actionError.value = ''
  notice.value = ''
  try {
    await api(`${sessionUrl(session)}/environment`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': props.account.csrf_token || '' },
      body: JSON.stringify({ expected_revision: result.value.plan.revision, environment }),
    })
    await refreshSelected()
    notice.value = environment === 'indoor' ? 'Sesión cambiada a rodillo. La carga prevista es la misma.' : 'Sesión cambiada a exterior.'
  } catch (cause) {
    if (cause.status === 409) {
      try { await refreshSelected() } catch { /* keep the message below */ }
      actionError.value = 'El plan ha cambiado. Se han cargado los datos actuales; revisa y vuelve a intentarlo.'
    } else actionError.value = displayError(cause)
  } finally { busy.value = false }
}

onMounted(loadPlan)
onBeforeUnmount(() => controller?.abort())
</script>

<template>
  <section class="training-plan-view" :aria-busy="busy || loading">
    <div class="page-heading">
      <div>
        <div class="eyebrow">TU PRÓXIMO PASO</div>
        <h1 tabindex="-1">Plan de entrenamiento</h1>
        <p class="intro-copy">Consulta tu plan y las sesiones previstas.</p>
      </div>
    </div>

    <div v-if="!loading && capability" class="training-plan-controls">
      <label for="training-plan-select">Consultar plan</label>
      <select id="training-plan-select" v-model="selectedPlan" :disabled="busy" @change="selectPlan">
        <option v-if="!activePlanId" value="" disabled>Selecciona un plan</option>
        <option v-for="item in history" :key="item.id" :value="item.id">
          {{ item.objective || 'Plan de entrenamiento' }} · {{ dateLabel(item.start_date) }} — {{ dateLabel(item.end_date) }}{{ item.id === activePlanId ? ' · Actual' : '' }}
        </option>
      </select>
    </div>
    <p v-if="actionError" class="training-plan-message" role="alert">{{ actionError }}</p>
    <button v-if="actionError && !result && selectedPlan" type="button" class="secondary-button" :disabled="busy" @click="selectPlan">Recargar plan</button>
    <p v-if="notice" class="training-plan-message" role="status">{{ notice }}</p>
    <div v-if="loading" class="loading-panel" role="status">Cargando tu plan…</div>
    <div v-else-if="error" class="history-state">
      <p role="alert">{{ error }}</p>
      <button class="secondary-button" type="button" @click="loadPlan">Reintentar</button>
    </div>
    <div v-else-if="!result?.plan" class="training-plan-empty">
      <p v-if="actionError && selectedPlan">Los datos del plan no están disponibles en este momento.</p>
      <p v-else>No hay un plan de entrenamiento activo disponible.</p>
    </div>
    <template v-else>
      <span class="training-plan-status">{{ planStates[result.state] || 'Plan de entrenamiento' }}</span>
      <p v-if="result.state === 'finished'" class="training-plan-finished-note">
        Este plan ya terminó. Puedes consultar sus sesiones.
      </p>
      <section class="training-plan-overview">
        <span class="section-kicker">OBJETIVO</span>
        <h2>{{ result.plan.objective || 'Plan de entrenamiento' }}</h2>
        <p class="training-plan-objective">{{ dateLabel(result.plan.start_date) }} — {{ dateLabel(result.plan.end_date) }}</p>
      </section>
      <section v-if="result.plan.phases?.length" class="training-plan-phases">
        <h2>Fases del plan</h2>
        <ol class="training-phase-list">
          <li v-for="(phase, index) in result.plan.phases" :key="`${phase.name}-${phase.start_date}`">
            <span class="training-phase-number">{{ index + 1 }}</span>
            <div>
              <h3>{{ phase.name }}</h3>
              <p>{{ dateLabel(phase.start_date) }} — {{ dateLabel(phase.end_date) }}</p>
            </div>
          </li>
        </ol>
      </section>
      <section class="training-plan-sessions">
        <h2>Sesiones planificadas</h2>
        <p v-if="!result.plan.sessions?.length" class="training-plan-empty">Este plan no tiene sesiones.</p>
        <ol v-else class="training-session-list">
          <li v-for="session in result.plan.sessions" :key="session.id" class="training-session-card">
            <div class="training-session-heading">
              <span class="training-session-date"><AppIcon name="calendar" :size="15" />{{ dateLabel(session.date) }}</span>
              <span class="training-session-status" :data-tone="statusTone(session.status)">{{ sessionStatuses[session.status] || session.status }}</span>
            </div>
            <h3 class="training-session-title">{{ sessionTitle(session) }}</h3>
            <p v-if="componentCapability && session.components?.length > 1 && session.title" class="training-original-title">Título original: {{ session.title }}</p>
            <p v-if="session.description && !session.strength" class="training-session-description">{{ session.description }}</p>
            <StrengthSession v-if="session.strength" :session="session" :account="account" :logged="strengthLog[session.id] || null"
              :can-log="selectedPlan === activePlanId && ['planned', 'manually_completed', 'partially_completed'].includes(session.status)"
              @logged="strengthLogged(session, $event)" @unauthorized="emit('unauthorized')" />
            <div class="training-session-targets">
              <span v-if="session.duration_min != null || session.duration_max != null"><AppIcon name="clock" :size="15" />Previsto: {{ session.duration_min != null ? session.duration_min : '—' }}<template v-if="session.duration_max != null && session.duration_max !== session.duration_min">–{{ session.duration_max }}</template> min</span>
              <span v-if="session.distance_km != null"><AppIcon name="route" :size="15" />Previsto: {{ session.distance_km }} km</span>
              <span v-if="session.intensity"><AppIcon name="gauge" :size="15" />Intensidad prevista: {{ intensityLabel(session.intensity) }}</span>
              <span v-if="session.target_pace"><AppIcon name="running" :size="15" />Ritmo previsto: {{ session.target_pace }}</span>
              <span v-if="session.target_power_w != null"><AppIcon name="bolt" :size="15" />Potencia prevista: {{ session.target_power_w }} W</span>
            </div>
            <div v-if="session.workout" class="training-workout">
              <WorkoutProfile :profile="session.workout.profile" :total-s="session.workout.total_s" :ftp="session.workout.ftp" :ftp-source="session.workout.ftp_source || ''" />
              <div class="training-environment" role="group" :aria-label="`Dónde harás ${session.title || 'la sesión'}`">
                <button v-for="env in ['outdoor', 'indoor']" :key="env" type="button" class="environment-option"
                  :aria-pressed="session.workout.environment === env" :disabled="busy || !capability || session.status !== 'planned'"
                  @click="chooseEnvironment(session, env)">
                  <AppIcon :name="env === 'indoor' ? 'trainer' : 'route'" :size="15" />
                  {{ environmentLabels[env] }} · {{ hours(session.workout.variants[env].duration_min) }}
                </button>
              </div>
              <p v-if="session.workout.intervals" class="training-workout-sync" :data-state="session.workout.intervals">
                <AppIcon :name="session.workout.intervals === 'sent' ? 'check' : 'clock'" :size="14" />
                {{ session.workout.intervals === 'sent' ? 'Enviado a intervals.icu' : 'Se actualizará en intervals.icu en la próxima sincronización' }}
              </p>
              <p class="training-workout-load">
                <template v-if="session.workout.variants.outdoor.estimated_load != null">Misma carga en las dos opciones: {{ session.workout.variants.outdoor.estimated_load }} TSS. </template>Cualquiera de las dos cuenta para el plan.
              </p>
              <p v-if="session.workout.environment === 'indoor'" class="training-workout-note">{{ session.workout.variants.indoor.note }}</p>
              <p v-if="session.workout.environment === 'indoor' && session.workout.variants.indoor.warning" class="training-workout-warning" role="note">{{ session.workout.variants.indoor.warning }}</p>
              <details v-if="capability" class="training-workout-export">
                <summary><AppIcon name="download" :size="16" />Descargar fichero ({{ environmentLabels[session.workout.environment].toLowerCase() }})</summary>
                <ul>
                  <li v-for="format in session.workout.formats" :key="format">
                    <a :href="workoutUrl(session, format)" download class="secondary-button">{{ formatLabels[format] || format.toUpperCase() }}</a>
                  </li>
                </ul>
                <p class="training-workout-help">No hace falta descargarlo para intervals.icu: tu sincronización envía sola las sesiones de los próximos 14 días a tu calendario, y de ahí pasan a Garmin Connect y Zwift si los tienes conectados en intervals.icu. Si cambias entre rodillo y exterior, se actualiza en la siguiente sincronización. El fichero sirve para otras apps: en Zwift copia el .zwo en Documentos/Zwift/Workouts, en MyWhoosh súbelo a su biblioteca de entrenos y en Garmin puedes copiar el .fit en la carpeta NewFiles del dispositivo. Los objetivos van en % de tu FTP.</p>
              </details>
            </div>
            <div v-if="componentCapability && session.components?.length" class="training-components">
              <h4>Deportes previstos y realizados</h4>
              <ol class="training-component-list">
                <li v-for="component in orderedComponents(session)" :key="component.id" class="training-component">
                  <div class="training-component-heading">
                    <span class="training-sport-badge" :data-sport="component.sport"><AppIcon :name="sportIcon(component.sport)" :size="22" /></span>
                    <div class="training-component-title">
                      <span class="training-component-kicker">Tramo {{ component.position + 1 }} · Previsto</span>
                      <strong>{{ sportLabels[component.sport] || component.sport }}</strong>
                    </div>
                    <span v-if="!activitiesFor(session, component).length" class="training-component-empty">Sin actividad vinculada</span>
                    <span v-else class="training-component-done"><AppIcon name="check" :size="14" />Vinculada</span>
                    <button v-if="session.status === 'planned' && !['recovery', 'none'].includes(component.sport)" type="button" class="secondary-button icon-button" :disabled="busy" :aria-expanded="!!suggestionsOpen[session.id] && selectedComponent(session)?.id === component.id" @click="searchComponent(session, component)"><AppIcon name="search" :size="16" />{{ suggestionsOpen[session.id] && selectedComponent(session)?.id === component.id ? 'Ocultar sugerencias' : 'Buscar actividad' }}</button>
                  </div>
                  <ul v-if="activitiesFor(session, component).length" class="training-activity-list">
                    <li v-for="activity in activitiesFor(session, component)" :key="activity.id">
                      <div class="training-activity-details">
                        <span class="training-activity-title"><AppIcon :name="sportIcon(activity.sport)" :size="16" />Realizado: {{ sportLabels[activity.sport] || activity.sport || 'Actividad' }} · <template v-if="startedAtLabel(activity.started_at)">{{ startedAtLabel(activity.started_at) }}</template><template v-else>{{ dateLabel(activity.date) }}</template></span>
                        <strong v-if="activity.substitution_confirmed" class="training-substitution">Sustitución confirmada · {{ sportLabels[component.sport] || component.sport }} → {{ sportLabels[activity.sport] || activity.sport }}</strong>
                        <span class="training-activity-metrics"><span v-if="activity.duration_minutes != null">{{ activity.duration_minutes }} min</span><span v-if="activity.distance_km != null">{{ activity.distance_km }} km</span><span v-if="activity.has_conflict" class="training-activity-conflict">Conflicto detectado</span></span>
                      </div>
                    </li>
                  </ul>
                  <button v-if="writeCapability && session.status === 'planned' && !session.activities?.length && session.components.length > 1" type="button" class="secondary-button" :disabled="busy" @click="mutate(session, 'DELETE', `/components/${encodeURIComponent(component.id)}`)">Quitar tramo</button>
                </li>
              </ol>
              <details v-if="writeCapability && session.status === 'planned' && !session.activities?.length && !['recovery', 'none'].includes(session.components[0].sport)" class="training-add-component">
                <summary><AppIcon name="plus" :size="16" />Añadir nuevo tramo de deporte</summary>
              <div class="training-component-controls">
                <label :for="`sport-${session.id}`">Deporte del nuevo tramo</label>
                <select :id="`sport-${session.id}`" :value="newSports[session.id] || 'cycling'" @change="newSports[session.id] = $event.target.value"><option value="cycling">Ciclismo</option><option value="running">Carrera</option><option value="swimming">Natación</option><option value="strength">Fuerza</option><option value="other">Otro</option></select>
                <label :for="`before-${session.id}`">Insertar antes de</label>
                <select :id="`before-${session.id}`" v-model="beforeComponents[session.id]"><option :value="undefined">Al final</option><option v-for="component in orderedComponents(session)" :key="component.id" :value="component.id">{{ componentLabel(component) }}</option></select>
                <button type="button" class="secondary-button icon-button" :disabled="busy" @click="addComponent(session)"><AppIcon name="plus" :size="16" />Añadir tramo</button>
              </div>
              </details>
            </div>
            <div v-if="capability" class="training-session-evidence">
              <p v-if="session.status === 'planned' && session.activities?.length" class="training-plan-pending">Actividad vinculada · resultado pendiente de confirmar</p>
              <h4 v-if="!componentCapability || !session.components?.length">Actividades vinculadas</h4>
              <p v-if="!writeCapability">Los vínculos y resultados están en modo de solo lectura.</p>
              <p v-if="!session.activities?.length && (!componentCapability || !session.components?.length)">No hay actividades vinculadas.</p>
              <div v-if="ungroupedActivities(session).length">
                <h4 v-if="componentCapability && session.components?.length">Actividades sin tramo identificado</h4>
                <ul class="training-activity-list">
                  <li v-for="activity in ungroupedActivities(session)" :key="activity.id"><div class="training-activity-details">
                    <span>Realizado: {{ sportLabels[activity.sport] || activity.sport || 'Actividad' }} · {{ dateLabel(activity.date) }}<template v-if="startedAtLabel(activity.started_at)"> · {{ startedAtLabel(activity.started_at) }}</template></span>
                    <strong v-if="activity.substitution_confirmed" class="training-substitution">Sustitución confirmada</strong>
                    <span class="training-activity-metrics"><span v-if="activity.duration_minutes != null">{{ activity.duration_minutes }} min</span><span v-if="activity.distance_km != null">{{ activity.distance_km }} km</span><span v-if="activity.has_conflict" class="training-activity-conflict">Conflicto detectado</span></span>
                  </div></li>
                </ul>
              </div>
              <button v-if="session.status === 'planned' && (!componentCapability || !session.components?.length)" type="button" class="secondary-button" :disabled="busy" :aria-expanded="!!suggestionsOpen[session.id]" @click="showSuggestions(session)">
                {{ suggestionsOpen[session.id] ? 'Ocultar sugerencias' : 'Buscar actividades' }}
              </button>
              <div v-if="session.status === 'planned' && suggestionsOpen[session.id]" class="training-suggestions">
                <h4>Actividades sugeridas<template v-if="componentCapability && selectedComponent(session)"> · {{ sportLabels[selectedComponent(session).sport] || selectedComponent(session).sport }}</template></h4>
                <label v-if="componentCapability && selectedComponent(session)" class="check-label"><input v-model="otherSports[session.id]" type="checkbox" @change="suggestionsOpen[session.id] = false; showSuggestions(session)" /> Buscar actividades de otros deportes</label>
                <p v-if="!suggestions[session.id]?.length">No hay actividades disponibles en las fechas cercanas.</p>
                <ul v-else class="training-activity-list">
                  <li v-for="activity in suggestions[session.id]" :key="activity.id">
                    <div class="training-activity-details">
                      <span>{{ sportLabels[activity.sport] || activity.sport || 'Actividad' }} · {{ dateLabel(activity.date) }}<span v-if="startedAtLabel(activity.started_at)"> · {{ startedAtLabel(activity.started_at) }}</span></span>
                      <span class="training-activity-metrics">
                        <span v-if="activity.duration_minutes != null">{{ activity.duration_minutes }} min</span>
                        <span v-if="activity.distance_km != null">{{ activity.distance_km }} km</span>
                        <span v-if="activity.has_conflict" class="training-activity-conflict">Conflicto detectado</span>
                      </span>
                    </div>
                    <label v-if="otherSports[session.id]" class="check-label"><input v-model="substitutionAccepted[activity.id]" type="checkbox" /> Confirmo sustituir el deporte previsto</label>
                    <button v-if="writeCapability" type="button" class="secondary-button icon-button" :disabled="busy || (otherSports[session.id] && !substitutionAccepted[activity.id])" :aria-label="`Vincular actividad de ${dateLabel(activity.date)}`" @click="linkActivity(session, activity)"><AppIcon name="link" :size="16" />Vincular</button>
                  </li>
                </ul>
              </div>
              <div v-if="writeCapability && session.status === 'planned' && session.activities?.length && resultOptions(session).length" class="training-result-controls">
                <label :for="`result-${session.id}`">Confirmar resultado</label>
                <select :id="`result-${session.id}`" v-model="resultChoices[session.id]" :disabled="busy"><option :value="undefined">Selecciona un resultado</option><option v-for="option in resultOptions(session)" :key="option.value" :value="option.value">{{ option.label }}</option></select>
                <button type="button" class="secondary-button" :disabled="busy || !resultChoices[session.id]" @click="mutate(session, 'PATCH', '/result', { status: resultChoices[session.id] }); resultChoices[session.id] = undefined">Guardar resultado</button>
              </div>
              <details v-if="writeCapability && (session.status !== 'planned' || session.activities?.length)" class="training-edit">
                <summary><AppIcon name="chevron" :size="16" class="summary-chevron" />Editar resultado y vínculos</summary>
                <p v-if="session.status !== 'planned' && session.activities?.length">Para desvincular una actividad, reabre primero la sesión.</p>
                <div v-if="session.status !== 'planned' && resultOptions(session).length" class="training-result-controls">
                  <label :for="`result-${session.id}`">Corregir resultado</label>
                  <select :id="`result-${session.id}`" v-model="resultChoices[session.id]" :disabled="busy"><option :value="undefined">Selecciona un resultado</option><option v-for="option in resultOptions(session)" :key="option.value" :value="option.value">{{ option.label }}</option></select>
                  <button type="button" class="secondary-button" :disabled="busy || !resultChoices[session.id]" @click="mutate(session, 'PATCH', '/result', { status: resultChoices[session.id] }); resultChoices[session.id] = undefined">Guardar resultado</button>
                </div>
                <button v-if="['completed_as_planned', 'partially_completed', 'manually_completed', 'skipped', 'substituted'].includes(session.status)" type="button" class="secondary-button" :disabled="busy" @click="mutate(session, 'PATCH', '/result', { status: 'planned' })">Reabrir sesión</button>
                <ul v-if="session.status === 'planned' && session.activities?.length" class="training-edit-links"><li v-for="activity in session.activities" :key="activity.id"><span>{{ sportLabels[activity.sport] || activity.sport || 'Actividad' }} · {{ dateLabel(activity.date) }}<template v-if="activity.duration_minutes != null"> · {{ activity.duration_minutes }} min</template></span><button type="button" class="secondary-button" :disabled="busy" :aria-label="`Desvincular actividad de ${dateLabel(activity.date)}`" @click="mutate(session, 'DELETE', `/activities/${encodeURIComponent(activity.id)}`)">Desvincular</button></li></ul>
              </details>
            </div>
          </li>
        </ol>
      </section>
    </template>
  </section>
</template>
