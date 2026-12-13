<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'

defineProps({ account: { type: Object, default: () => ({}) } })
const emit = defineEmits(['unauthorized'])
const result = ref(null)
const loading = ref(true)
const error = ref('')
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
  skipped: 'Omitida',
}

function dateLabel(value) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value || '')) return 'Sin fecha'
  return new Intl.DateTimeFormat('es-ES', {
    day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC',
  }).format(new Date(`${value}T12:00:00Z`))
}

async function loadPlan() {
  controller?.abort()
  controller = new AbortController()
  const request = controller
  loading.value = true
  error.value = ''
  result.value = null
  try {
    const response = await fetch('/api/web/training-plan', {
      credentials: 'same-origin', signal: request.signal,
    })
    if (request.signal.aborted) return
    if (response.status === 401) {
      emit('unauthorized')
      return
    }
    if (!response.ok) throw new Error('No se pudo cargar el plan. Inténtalo de nuevo.')
    result.value = await response.json()
  } catch (cause) {
    if (!request.signal.aborted) error.value = cause.message || 'No se pudo conectar con el servidor.'
  } finally {
    if (!request.signal.aborted) loading.value = false
  }
}

onMounted(loadPlan)
onBeforeUnmount(() => controller?.abort())
</script>

<template>
  <section class="training-plan-view">
    <div class="page-heading">
      <div>
        <div class="eyebrow">TU PRÓXIMO PASO</div>
        <h1 tabindex="-1">Plan de entrenamiento</h1>
        <p class="intro-copy">Consulta tu plan y las sesiones previstas.</p>
      </div>
    </div>

    <div v-if="loading" class="loading-panel" role="status">Cargando tu plan…</div>
    <div v-else-if="error" class="history-state">
      <p role="alert">{{ error }}</p>
      <button class="secondary-button" type="button" @click="loadPlan">Reintentar</button>
    </div>
    <div v-else-if="!result?.plan" class="training-plan-empty">
      <p>No hay un plan de entrenamiento activo disponible.</p>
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
              <span class="training-session-date">{{ dateLabel(session.date) }}</span>
              <span class="training-session-status">{{ sessionStatuses[session.status] || session.status }}</span>
            </div>
            <h3>{{ session.title || session.session_type }}</h3>
            <p v-if="session.description" class="training-session-description">{{ session.description }}</p>
            <div class="training-session-targets">
              <span v-if="session.duration_min != null">{{ session.duration_min }} min</span>
              <span v-if="session.distance_km != null">{{ session.distance_km }} km</span>
              <span v-if="session.target_pace">{{ session.target_pace }}</span>
            </div>
          </li>
        </ol>
      </section>
    </template>
  </section>
</template>