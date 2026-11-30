<script setup>
import { computed, onMounted, ref } from 'vue'

const account = ref(null)
const dashboard = ref(null)
const loading = ref(true)
const submitting = ref(false)
const error = ref('')
const email = ref('')
const password = ref('')
const selectedWeek = ref(null)

const sportNames = { running: 'Carrera', cycling: 'Ciclismo', strength: 'Fuerza' }
const sportSubtitles = { running: 'Distancia y tiempo', cycling: 'Distancia y tiempo', strength: 'Sesiones y tiempo' }
const sportOrder = ['running', 'cycling', 'strength']
const totalSessions = computed(() => sportOrder.reduce((sum, sport) => sum + (dashboard.value?.sports?.[sport]?.sessions || 0), 0))
const totalMinutes = computed(() => sportOrder.reduce((sum, sport) => sum + (dashboard.value?.sports?.[sport]?.duration_minutes || 0), 0))

function dateLabel(value, options = { day: 'numeric', month: 'long' }) {
  if (!value) return 'Sin fecha'
  const date = new Date(`${value.slice(0, 10)}T12:00:00Z`)
  return new Intl.DateTimeFormat('es-ES', { ...options, timeZone: 'UTC' }).format(date)
}

function dateTimeLabel(value) {
  if (!value) return 'Sin datos'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return 'Sin datos'
  return new Intl.DateTimeFormat('es-ES', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', timeZone: 'Europe/Madrid' }).format(date)
}

function addDays(isoDate, days) {
  const date = new Date(`${isoDate}T12:00:00Z`)
  date.setUTCDate(date.getUTCDate() + days)
  return date.toISOString().slice(0, 10)
}

async function loadDashboard(week = null) {
  loading.value = true
  error.value = ''
  try {
    const url = week ? `/api/web/dashboard?week=${encodeURIComponent(week)}` : '/api/web/dashboard'
    const response = await fetch(url, { credentials: 'same-origin' })
    if (!response.ok) throw new Error('No se pudo cargar el resumen. Inténtalo de nuevo.')
    dashboard.value = await response.json()
    selectedWeek.value = dashboard.value.week.start
  } catch (cause) {
    error.value = cause.message
  } finally {
    loading.value = false
  }
}

async function checkSession() {
  try {
    const response = await fetch('/api/web/me', { credentials: 'same-origin' })
    if (response.ok) {
      account.value = await response.json()
      await loadDashboard()
    }
  } catch {
    error.value = 'No se pudo conectar con el servidor.'
  } finally {
    loading.value = false
  }
}

async function login() {
  submitting.value = true
  error.value = ''
  try {
    const response = await fetch('/api/web/session', {
      method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email: email.value, password: password.value }),
    })
    if (!response.ok) throw new Error(response.status === 429 ? 'Espera un momento antes de intentarlo de nuevo.' : 'No se pudo iniciar sesión. Revisa tus datos.')
    account.value = await response.json()
    password.value = ''
    await loadDashboard()
  } catch (cause) {
    error.value = cause.message
  } finally {
    submitting.value = false
  }
}

async function logout() {
  if (!account.value) return
  const response = await fetch('/api/web/session', {
    method: 'DELETE', credentials: 'same-origin', headers: { 'X-CSRF-Token': account.value.csrf_token },
  })
  if (response.ok) {
    account.value = null
    dashboard.value = null
    selectedWeek.value = null
  } else {
    error.value = 'No se pudo cerrar la sesión.'
  }
}

onMounted(checkSession)
</script>

<template>
  <div class="app-shell">
    <header class="site-header">
      <div class="brand"><span class="brand-mark" aria-hidden="true"><i></i><i></i><i></i></span><span>GARMIN <strong>COACH</strong></span></div>
      <div class="header-right" v-if="account"><span class="private-label">Área privada</span><button class="text-button" @click="logout">Cerrar sesión</button></div>
      <span v-else class="private-label">Tu espacio de entrenamiento</span>
    </header>

    <main v-if="!account" class="login-layout">
      <section class="login-intro">
        <div class="eyebrow">ENTRENA CON PERSPECTIVA</div>
        <h1>Cada sesión<br><em>cuenta.</em></h1>
        <p>Un lugar para entender tu semana de carrera, ciclismo y fuerza. Tus datos y tu coach, cuando los necesites.</p>
        <div class="sport-track" aria-hidden="true"><span>CARRERA</span><span>CICLISMO</span><span>FUERZA</span></div>
      </section>
      <section class="login-panel">
        <div class="login-card">
          <div class="card-kicker">ACCESO PRIVADO</div>
          <h2>Bienvenido de nuevo</h2>
          <p>Entra para ver cómo va tu semana.</p>
          <form @submit.prevent="login">
            <label for="email">Correo electrónico</label>
            <input id="email" v-model="email" type="email" autocomplete="username" required placeholder="tu@email.com">
            <label for="password">Contraseña</label>
            <input id="password" v-model="password" type="password" autocomplete="current-password" required placeholder="Tu contraseña">
            <p v-if="error" role="alert" class="form-error">{{ error }}</p>
            <button class="primary-button" type="submit" :disabled="submitting">{{ submitting ? 'Entrando…' : 'Acceder' }}</button>
          </form>
          <div class="login-foot">Solo tú puedes ver tus entrenamientos.</div>
        </div>
      </section>
    </main>

    <main v-else class="dashboard-layout">
      <div class="dashboard-top">
        <div><div class="eyebrow">TU ENTRENAMIENTO EN CONTEXTO</div><h1>Resumen semanal<span class="accent-dot">.</span></h1><p class="intro-copy">Correr, pedalear y ganar fuerza. Todo en una misma vista, cada deporte en su propia escala.</p></div>
        <div class="week-control" v-if="dashboard">
          <button aria-label="Semana anterior" @click="loadDashboard(addDays(selectedWeek, -7))">‹</button>
          <span>{{ dateLabel(dashboard.week.start) }} — {{ dateLabel(dashboard.week.end, { day: 'numeric', month: 'long', year: 'numeric' }) }}</span>
          <button aria-label="Semana siguiente" :disabled="dashboard.week.in_progress" @click="loadDashboard(addDays(selectedWeek, 7))">›</button>
        </div>
      </div>
      <p v-if="error" role="alert" class="page-error">{{ error }}</p>
      <div v-if="loading" class="loading-panel">Cargando tu semana…</div>
      <template v-else-if="dashboard">
        <div class="status-strip">
          <span class="week-badge">{{ dashboard.week.in_progress ? 'Semana en curso' : 'Semana completa' }}</span>
          <span v-if="dashboard.week.today_incomplete">El día de hoy aún puede cambiar</span>
          <span class="sync-status" :class="dashboard.data_status">{{ dashboard.data_status === 'fresh' ? 'Datos recientes' : dashboard.data_status === 'stale' ? 'Datos pendientes de actualizar' : 'Aún no hay datos' }} · {{ dateTimeLabel(dashboard.last_sync_at) }}</span>
        </div>
        <section class="overview" aria-label="Resumen de la semana">
          <div class="overview-heading"><div><span class="section-kicker">LA SEMANA EN NÚMEROS</span><h2>Tu esfuerzo, de un vistazo</h2></div><span class="overview-meta">{{ totalSessions }} sesiones · {{ Math.round(totalMinutes / 60 * 10) / 10 }} h</span></div>
          <div class="sport-grid">
            <article v-for="sport in sportOrder" :key="sport" class="sport-card" :class="sport">
              <div class="sport-card-top"><span class="sport-symbol">{{ sport === 'running' ? '↗' : sport === 'cycling' ? '◉' : '✳' }}</span><span class="sport-index">{{ sportNames[sport] }}</span></div>
              <div class="sport-card-main"><span class="sport-number">{{ dashboard.sports[sport].sessions }}</span><span class="sport-unit">{{ dashboard.sports[sport].sessions === 1 ? 'sesión' : 'sesiones' }}</span></div>
              <p>{{ sportSubtitles[sport] }}</p>
              <div class="sport-card-footer"><strong>{{ dashboard.sports[sport].duration_minutes }} min</strong><strong v-if="sport !== 'strength'">{{ dashboard.sports[sport].distance_km }} km</strong></div>
            </article>
          </div>
        </section>
        <div class="lower-grid">
          <section class="activity-panel"><div class="panel-heading"><div><span class="section-kicker">REGISTRO DE ACTIVIDAD</span><h2>Sesiones de la semana</h2></div><span class="count-pill">{{ dashboard.activities.length }}</span></div>
            <p v-if="!dashboard.activities.length" class="empty-state">No hay sesiones registradas en esta semana.</p>
            <ul v-else class="activity-list"><li v-for="activity in dashboard.activities" :key="activity.id" class="activity-row"><span class="activity-sport" :class="activity.sport">{{ sportNames[activity.sport] }}</span><span class="activity-date">{{ dateLabel(activity.date, { weekday: 'short', day: 'numeric', month: 'short' }) }}</span><span class="activity-metrics">{{ activity.duration_minutes }} min<span v-if="activity.distance_km !== null"> · {{ activity.distance_km }} km</span></span></li></ul>
          </section>
          <section class="source-panel"><div class="panel-heading"><div><span class="section-kicker">ORIGEN DE LOS DATOS</span><h2>Estado de las fuentes</h2></div></div>
            <div v-for="kind in ['activity', 'wellness']" :key="kind" class="source-group"><h3>{{ kind === 'activity' ? 'Actividades' : 'Bienestar' }}</h3><p v-if="!Object.keys(dashboard.providers[kind]).length" class="source-empty">Sin información del proveedor</p><div v-for="(provider, name) in dashboard.providers[kind]" :key="name" class="source-row"><span class="source-name">{{ name }}</span><span class="source-detail">{{ provider.status }}<small>Último dato: {{ dateTimeLabel(provider.last_success_at) }}</small></span></div></div>
          </section>
        </div>
      </template>
    </main>
  </div>
</template>
