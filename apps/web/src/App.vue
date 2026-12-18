<script setup>
import { computed, nextTick, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import ActivityDetail from './ActivityDetail.vue'
import AppIcon from './AppIcon.vue'
import ActivityHistory from './ActivityHistory.vue'
import TrainingPlan from './TrainingPlan.vue'
import GoalsPanel from './GoalsPanel.vue'
import ProfilePanel from './ProfilePanel.vue'
import WebChat from './WebChat.vue'
import WellnessDashboard from './WellnessDashboard.vue'
import { useChatNotifier } from './chatNotifier.js'

const account = ref(null)
const dashboard = ref(null)
const loading = ref(true)
const submitting = ref(false)
const error = ref('')
const email = ref('')
const password = ref('')
const selectedWeek = ref(null)
const route = ref(readRoute())
const { state: chatState } = useChatNotifier(account, () => route.value.name)
let sessionVersion = 0

const wellness = ref(null)
const loadingWellness = ref(false)
const errorWellness = ref('')
const selectedWellnessDate = ref(currentMadridDate())
const wellnessRefresh = ref(0)

const WELLNESS_ENDPOINT = '/api/web/wellness'

function currentMadridDate() {
  const parts = new Intl.DateTimeFormat('en', {
    timeZone: 'Europe/Madrid', year: 'numeric', month: '2-digit', day: '2-digit',
  }).formatToParts(new Date())
  return ['year', 'month', 'day'].map(type => parts.find(part => part.type === type).value).join('-')
}

watch([account, () => route.value.name, selectedWellnessDate, wellnessRefresh], async ([session, name, date], _, onCleanup) => {
  wellness.value = null
  errorWellness.value = ''
  loadingWellness.value = false
  if (!session?.wellness_enabled || name !== 'wellness' || !date) return

  const controller = new AbortController()
  const version = sessionVersion
  onCleanup(() => controller.abort())
  const isCurrent = () => !controller.signal.aborted && version === sessionVersion
  loadingWellness.value = true
  try {
    const response = await fetch(`${WELLNESS_ENDPOINT}?date=${encodeURIComponent(date)}`, {
      credentials: 'same-origin', signal: controller.signal,
    })
    if (!isCurrent()) return
    if (response.status === 401) {
      clearSession()
      return
    }
    if (!response.ok) throw new Error(response.status === 404
      ? 'No se encontró el endpoint de bienestar o los datos solicitados (404).'
      : 'No se pudo cargar el bienestar. Inténtalo de nuevo.')
    const result = await response.json()
    if (!isCurrent()) return
    if (!result || typeof result !== 'object' || result.date !== date) {
      throw new Error('El servidor no devolvió el formato diario de bienestar esperado.')
    }
    wellness.value = result
  } catch (cause) {
    if (isCurrent()) errorWellness.value = cause.message
  } finally {
    if (isCurrent()) loadingWellness.value = false
  }
})

const sportNames = { running: 'Carrera', cycling: 'Ciclismo', strength: 'Fuerza' }
const sportSubtitles = { running: 'Distancia y tiempo', cycling: 'Distancia y tiempo', strength: 'Sesiones y tiempo' }
const sportOrder = ['running', 'cycling', 'strength']
const intensityNames = { easy: 'Suave', moderate: 'Moderada', hard: 'Dura', very_hard: 'Muy dura' }
const formStates = {
  overreaching: { title: 'Fatiga muy alta', text: 'Acumulas bastante más carga de la que asimilas. Prioriza descanso y sueño unos días.' },
  productive: { title: 'Cargando', text: 'Fatiga normal de un bloque de entrenamiento. Vigila el sueño y el pulso en reposo.' },
  balanced: { title: 'En equilibrio', text: 'Carga y recuperación están compensadas.' },
  fresh: { title: 'Fresco', text: 'Buen momento para una sesión exigente o para competir.' },
  detraining: { title: 'Muy descansado', text: 'Si esto se alarga, empezarás a perder forma.' },
}
const sourceNames = { intervals: 'intervals.icu', trainer: 'cálculo propio de trAIner', zepp: 'Zepp', garmin: 'Garmin' }
function signed(value, suffix = '') {
  if (typeof value !== 'number' || !Number.isFinite(value)) return ''
  const rounded = Math.round(value * 10) / 10
  return `${rounded > 0 ? '+' : rounded < 0 ? '−' : '±'}${Math.abs(rounded)}${suffix}`
}
const loadSports = computed(() => sportOrder.filter((sport) => dashboard.value?.load?.by_sport?.[sport]))
const totalSessions = computed(() => sportOrder.reduce((sum, sport) => sum + (dashboard.value?.sports?.[sport]?.sessions || 0), 0))
const totalMinutes = computed(() => sportOrder.reduce((sum, sport) => sum + (dashboard.value?.sports?.[sport]?.duration_minutes || 0), 0))
const routeKey = computed(() => `${route.value.name}:${window.location.pathname}${window.location.search}`)

watch(route, async () => {
  await nextTick()
  document.querySelector('main h1')?.focus()
}, { flush: 'post' })

function currentMadridMonth() {
  const parts = new Intl.DateTimeFormat('en', { timeZone: 'Europe/Madrid', year: 'numeric', month: '2-digit' }).formatToParts(new Date())
  return `${parts.find((part) => part.type === 'year').value}-${parts.find((part) => part.type === 'month').value}`
}

function validMonth(value) {
  return /^\d{4}-(0[1-9]|1[0-2])$/.test(value || '')
}

function readRoute() {
  const pathname = window.location.pathname
  if (pathname === '/' || pathname === '/index.html') return { name: 'dashboard' }
  if (pathname === '/chat') return { name: 'chat' }
  if (pathname === '/plan') return { name: 'plan' }
  if (pathname === '/objetivos') return { name: 'goals' }
  if (pathname === '/wellness') return { name: 'wellness' }
  if (pathname === '/perfil') return { name: 'profile' }
  const historyMatch = pathname.match(/^\/history\/(\d{4}-\d{2})$/)
  if (historyMatch && validMonth(historyMatch[1])) {
    const params = new URLSearchParams(window.location.search)
    const allowedSports = ['all', 'running', 'cycling', 'strength', 'swimming', 'other']
    const sport = allowedSports.includes(params.get('sport')) ? params.get('sport') : 'all'
    const parsedOffset = Number(params.get('offset') || 0)
    const offset = Number.isSafeInteger(parsedOffset) && parsedOffset >= 0 ? Math.floor(parsedOffset / 50) * 50 : 0
    return { name: 'history', month: historyMatch[1], sport, offset }
  }
  const detailMatch = pathname.match(/^\/activities\/([0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})$/i)
  if (detailMatch) {
    const params = new URLSearchParams(window.location.search)
    const month = validMonth(params.get('month')) ? params.get('month') : currentMadridMonth()
    const allowedSports = ['all', 'running', 'cycling', 'strength', 'swimming', 'other']
    const sport = allowedSports.includes(params.get('sport')) ? params.get('sport') : 'all'
    const parsedOffset = Number(params.get('offset') || 0)
    const offset = Number.isSafeInteger(parsedOffset) && parsedOffset >= 0 ? Math.floor(parsedOffset / 50) * 50 : 0
    return { name: 'detail', activityId: detailMatch[1], fromHistory: params.get('from') === 'history', month, sport, offset }
  }
  return { name: 'invalid' }
}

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

function historyPath(month, sport = 'all', offset = 0) {
  const params = new URLSearchParams({ sport, offset: String(offset) })
  return `/history/${month}?${params}`
}

function navigateTo(path) {
  window.history.pushState({}, '', path)
  route.value = readRoute()
  if (route.value.name === 'invalid') {
    window.history.replaceState({}, '', '/')
    route.value = readRoute()
  }
  error.value = ''
  if (route.value.name === 'dashboard' && account.value && !dashboard.value) loadDashboard()
}

function handleNavigate(path, options = {}) {
  if (path === 'back') {
    if (route.value.fromHistory) navigateTo(historyPath(route.value.month, route.value.sport, route.value.offset))
    else navigateTo('/')
    return
  }
  if (path.startsWith('/history/') && options) {
    const month = path.match(/^\/history\/(\d{4}-\d{2})$/)?.[1]
    if (month) {
      navigateTo(historyPath(month, options.sport || 'all', options.offset || 0))
      return
    }
  }
  navigateTo(path)
}

function historyNavigation() {
  if (route.value.name === 'history') return historyPath(route.value.month, route.value.sport, route.value.offset)
  if (route.value.name === 'detail' && route.value.fromHistory) {
    return historyPath(route.value.month, route.value.sport, route.value.offset)
  }
  return historyPath(currentMadridMonth())
}

function activityHref(activityId) {
  return `/activities/${encodeURIComponent(activityId)}?from=dashboard`
}

function clearSession() {
  sessionVersion += 1
  account.value = null
  dashboard.value = null
  selectedWeek.value = null
  wellness.value = null
  errorWellness.value = ''
  selectedWellnessDate.value = currentMadridDate()
  loading.value = false
}

async function loadDashboard(week = null) {
  const version = sessionVersion
  loading.value = true
  error.value = ''
  try {
    const url = week ? `/api/web/dashboard?week=${encodeURIComponent(week)}` : '/api/web/dashboard'
    const response = await fetch(url, { credentials: 'same-origin' })
    if (response.status === 401) {
      if (version === sessionVersion) clearSession()
      return
    }
    if (!response.ok) throw new Error('No se pudo cargar el resumen. Inténtalo de nuevo.')
    const result = await response.json()
    if (version !== sessionVersion) return
    dashboard.value = result
    selectedWeek.value = result.week.start
  } catch (cause) {
    if (version === sessionVersion) error.value = cause.message
  } finally {
    if (version === sessionVersion) loading.value = false
  }
}

async function checkSession() {
  const version = sessionVersion
  try {
    const response = await fetch('/api/web/me', { credentials: 'same-origin' })
    if (response.ok) {
      const session = await response.json()
      if (version !== sessionVersion) return
      account.value = session
      if (route.value.name === 'dashboard') await loadDashboard()
    } else if (response.status !== 401) {
      error.value = 'No se pudo comprobar la sesión.'
    }
  } catch {
    if (version === sessionVersion) error.value = 'No se pudo conectar con el servidor.'
  } finally {
    if (version === sessionVersion) loading.value = false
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
    sessionVersion += 1
    account.value = await response.json()
    password.value = ''
    if (route.value.name === 'dashboard') await loadDashboard()
  } catch (cause) {
    error.value = cause.message
  } finally {
    submitting.value = false
  }
}

async function logout() {
  if (!account.value) return
  try {
    const response = await fetch('/api/web/session', {
      method: 'DELETE', credentials: 'same-origin', headers: { 'X-CSRF-Token': account.value.csrf_token },
    })
    if (response.ok || response.status === 401) clearSession()
    else error.value = 'No se pudo cerrar la sesión.'
  } catch {
    error.value = 'No se pudo cerrar la sesión.'
  }
}

function onPopState() {
  route.value = readRoute()
  if (route.value.name === 'invalid') {
    window.history.replaceState({}, '', '/')
    route.value = readRoute()
  }
  error.value = ''
  if (route.value.name === 'dashboard' && account.value && !dashboard.value) loadDashboard()
}

onMounted(() => {
  if (route.value.name === 'invalid') {
    window.history.replaceState({}, '', '/')
    route.value = readRoute()
  }
  const navigation = performance.getEntriesByType?.('navigation')?.[0]
  if (route.value.name === 'history' && route.value.offset > 0 && navigation?.type === 'reload') {
    window.history.replaceState({}, '', historyPath(route.value.month, route.value.sport, 0))
    route.value = readRoute()
  }
  window.addEventListener('popstate', onPopState)
  checkSession()
})
onBeforeUnmount(() => window.removeEventListener('popstate', onPopState))
</script>

<template>
  <div class="app-shell" :class="{ 'has-tabbar': account }">
    <header class="site-header">
      <div class="brand"><span class="brand-mark" aria-hidden="true"><i></i><i></i><i></i></span><span>trAIner</span>
      </div>
      <div class="header-right" v-if="account">
        <nav class="app-nav" aria-label="Navegación principal">
          <a href="/" :aria-current="route.name === 'dashboard' ? 'page' : null"
            @click.prevent="navigateTo('/')"><AppIcon name="gauge" :size="20" /><span class="nav-label">Resumen</span></a>
          <a :href="historyNavigation()"
            :aria-current="route.name === 'history' || (route.name === 'detail' && route.fromHistory) ? 'page' : null"
            @click.prevent="navigateTo(historyNavigation())"><AppIcon name="clock" :size="20" /><span class="nav-label">Histórico</span></a>
          <a v-if="account.wellness_enabled" href="/wellness" :aria-current="route.name === 'wellness' ? 'page' : null"
            @click.prevent="navigateTo('/wellness')"><AppIcon name="heart" :size="20" /><span class="nav-label">Bienestar</span></a>
          <a href="/chat" :aria-current="route.name === 'chat' ? 'page' : null"
            @click.prevent="navigateTo('/chat')"><AppIcon name="chat" :size="20" /><span class="nav-label">Coach</span><span v-if="chatState === 'pending'" class="nav-spinner" role="status"
              aria-label="El coach está pensando tu consulta"></span><span v-else-if="chatState === 'unread'"
              class="nav-dot" role="status" aria-label="Nueva respuesta del coach"></span></a>
          <a href="/plan" :aria-current="route.name === 'plan' ? 'page' : null"
            @click.prevent="navigateTo('/plan')"><AppIcon name="calendar" :size="20" /><span class="nav-label">Plan</span></a>
          <a v-if="account.goals_enabled" href="/objetivos" :aria-current="route.name === 'goals' ? 'page' : null"
            @click.prevent="navigateTo('/objetivos')"><AppIcon name="flag" :size="20" /><span class="nav-label">Objetivos</span></a>
          <a href="/perfil" class="nav-profile" :aria-current="route.name === 'profile' ? 'page' : null"
            @click.prevent="navigateTo('/perfil')"><AppIcon name="user" :size="20" /><span class="nav-label">Perfil</span></a>
        </nav>
        <button class="text-button" @click="logout">Cerrar sesión</button>
      </div>
      <span v-else class="private-label">Tu espacio de entrenamiento</span>
    </header>

    <main v-if="!account" class="login-layout">
      <section class="login-intro">
        <div class="eyebrow">ENTRENA CON PERSPECTIVA</div>
        <h1>Cada sesión<br><em>cuenta.</em></h1>
        <p>Un lugar para entender tu semana de carrera, ciclismo y fuerza. Tus datos y tu coach, cuando los necesites.
        </p>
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
            <input id="password" v-model="password" type="password" autocomplete="current-password" required
              placeholder="Tu contraseña">
            <p v-if="error" role="alert" class="form-error">{{ error }}</p>
            <button class="primary-button" type="submit" :disabled="submitting">{{ submitting ? 'Entrando…' : 'Acceder'
            }}</button>
          </form>
          <div class="login-foot">Solo tú puedes ver tus entrenamientos.</div>
        </div>
      </section>
    </main>

    <main v-else-if="route.name === 'history'" :key="routeKey" class="dashboard-layout">
      <ActivityHistory :month="route.month" :sport="route.sport" :offset="route.offset" @navigate="handleNavigate"
        @unauthorized="clearSession" />
    </main>

    <main v-else-if="route.name === 'detail'" :key="routeKey" class="dashboard-layout">
      <ActivityDetail :activity-id="route.activityId" @navigate="handleNavigate" @unauthorized="clearSession" />
    </main>

    <main v-else-if="route.name === 'chat'" :key="routeKey" class="dashboard-layout">
      <WebChat :account="account" @unauthorized="clearSession" />
    </main>

    <main v-else-if="route.name === 'plan'" :key="routeKey" class="dashboard-layout">
      <TrainingPlan :account="account" @unauthorized="clearSession" />
    </main>

    <main v-else-if="route.name === 'goals'" :key="routeKey" class="dashboard-layout">
      <GoalsPanel :account="account" @unauthorized="clearSession" />
    </main>

    <main v-else-if="route.name === 'profile'" :key="routeKey" class="dashboard-layout">
      <ProfilePanel :account="account" @unauthorized="clearSession" />
    </main>

    <main v-else-if="route.name === 'wellness'" :key="routeKey" class="dashboard-layout">
      <div v-if="account.wellness_enabled" class="dashboard-top">
        <div>
          <div class="eyebrow">RECUPERACIÓN Y SALUD DIARIA</div>
          <h1 tabindex="-1">Bienestar</h1>
          <p class="intro-copy">Sueño, estrés, frecuencia cardiaca y carga de entrenamiento.</p>
        </div>
        <div class="week-control wellness-date-control">
          <label for="wellness-date">Fecha</label>
          <button type="button" aria-label="Día anterior" :disabled="!selectedWellnessDate"
            @click="selectedWellnessDate = addDays(selectedWellnessDate, -1)">‹</button>
          <input id="wellness-date" type="date" v-model="selectedWellnessDate" :max="currentMadridDate()" required>
          <button type="button" aria-label="Día siguiente" :disabled="!selectedWellnessDate || selectedWellnessDate >= currentMadridDate()"
            @click="selectedWellnessDate = addDays(selectedWellnessDate, 1)">›</button>
          <button type="button" class="wellness-refresh" @click="wellnessRefresh++"
            :disabled="loadingWellness || !selectedWellnessDate">Actualizar</button>
        </div>
      </div>
      <WellnessDashboard v-if="account.wellness_enabled" :data="wellness" :loading="loadingWellness" :error="errorWellness" />
      <p v-else>Bienestar no está disponible.</p>
    </main>

    <main v-else class="dashboard-layout">
      <div class="dashboard-top">
        <div>
          <div class="eyebrow">TU ENTRENAMIENTO EN CONTEXTO</div>
          <h1 tabindex="-1">Resumen semanal</h1>
          <p class="intro-copy">Correr, pedalear y ganar fuerza. Todo en una misma vista, cada deporte en su propia
            escala.</p>
        </div>
        <div class="week-control" v-if="dashboard">
          <button aria-label="Semana anterior" @click="loadDashboard(addDays(selectedWeek, -7))">‹</button>
          <span>{{ dateLabel(dashboard.week.start) }} — {{ dateLabel(dashboard.week.end, {
            day: 'numeric', month:
              'long', year: 'numeric'
          }) }}</span>
          <button aria-label="Semana siguiente" :disabled="dashboard.week.in_progress"
            @click="loadDashboard(addDays(selectedWeek, 7))">›</button>
        </div>
      </div>
      <p v-if="error" role="alert" class="page-error">{{ error }}</p>
      <div v-if="loading" class="loading-panel">Cargando tu semana…</div>
      <template v-else-if="dashboard">
        <div class="status-strip">
          <span class="week-badge">{{ dashboard.week.in_progress ? 'Semana en curso' : 'Semana completa' }}</span>
          <span v-if="dashboard.week.today_incomplete">El día de hoy aún puede cambiar</span>
          <span class="sync-status" :class="dashboard.data_status">{{ dashboard.data_status === 'fresh' ?
            'Sincronización recibida recientemente' : dashboard.data_status === 'stale' ? 'Datos pendientes de actualizar' : 'Frescura desconocida' }} · Última sincronización recibida: {{
              dateTimeLabel(dashboard.last_sync_at) }}</span>
        </div>
        <p v-if="dashboard.totals_provisional" role="status" class="conflict-warning">Hay actividades con coincidencias
          pendientes; los totales pueden incluir duplicados.</p>
        <section class="overview" aria-label="Resumen de la semana">
          <div class="overview-heading">
            <div><span class="section-kicker">LA SEMANA EN NÚMEROS</span>
              <h2>Tu esfuerzo, de un vistazo</h2>
            </div><span class="overview-meta">{{ totalSessions }} sesiones · {{ Math.round(totalMinutes / 60 * 10) / 10
            }} h</span>
          </div>
          <div class="sport-grid">
            <article v-for="sport in sportOrder" :key="sport" class="sport-card" :class="sport">
              <div class="sport-card-top"><span class="sport-badge" :data-sport="sport"><AppIcon :name="sport" :size="24" /></span><span class="sport-index">{{ sportNames[sport] }}</span></div>
              <div class="sport-card-main"><span class="sport-number">{{ dashboard.sports[sport].sessions }}</span><span
                  class="sport-unit">{{ dashboard.sports[sport].sessions === 1 ? 'sesión' : 'sesiones' }}</span></div>
              <p>{{ sportSubtitles[sport] }}</p>
              <div class="sport-card-footer"><strong>{{ dashboard.sports[sport].duration_minutes }} min</strong><strong
                  v-if="sport !== 'strength'">{{ dashboard.sports[sport].distance_km }} km</strong></div>
            </article>
          </div>
        </section>
        <div class="insight-grid">
          <section v-if="dashboard.load" class="insight-panel" aria-labelledby="load-title">
            <span class="section-kicker">CARGA DE ENTRENAMIENTO</span>
            <h2 id="load-title">Carga de la semana</h2>
            <p v-if="!dashboard.load.sessions_with_load" class="empty-state">Sin datos de carga esta semana.</p>
            <template v-else>
              <div class="insight-number"><strong>{{ dashboard.load.total }}</strong>
                <span v-if="dashboard.load.change_pct != null" class="insight-delta"
                  :class="{ up: dashboard.load.change_pct > 10, down: dashboard.load.change_pct < -10 }">{{ signed(dashboard.load.change_pct, ' %') }}</span>
              </div>
              <p class="insight-copy" v-if="dashboard.load.previous_weeks_average != null">Media de {{ dashboard.load.previous_weeks_counted === 1 ? 'la semana anterior' : `las ${dashboard.load.previous_weeks_counted} semanas anteriores` }}: {{ dashboard.load.previous_weeks_average }}<span v-if="dashboard.week.in_progress">. La semana aún no ha terminado.</span></p>
              <p class="insight-copy" v-else>Aún no hay semanas anteriores con las que comparar.</p>
              <ul v-if="loadSports.length" class="insight-chips">
                <li v-for="sport in loadSports" :key="sport" :class="sport">{{ sportNames[sport] }} {{ dashboard.load.by_sport[sport] }}</li>
              </ul>
              <p v-if="dashboard.load.sessions_with_load < dashboard.load.sessions" class="insight-note">{{ dashboard.load.sessions - dashboard.load.sessions_with_load }} {{ dashboard.load.sessions - dashboard.load.sessions_with_load === 1 ? 'sesión no tiene' : 'sesiones no tienen' }} dato de carga.</p>
            </template>
          </section>
          <section class="insight-panel" aria-labelledby="form-title">
            <span class="section-kicker">FORMA Y FATIGA</span>
            <h2 id="form-title">{{ dashboard.form ? formStates[dashboard.form.status]?.title : 'Forma y fatiga' }}</h2>
            <p v-if="!dashboard.form" class="empty-state">Sin datos de forma (CTL/ATL) para esta semana.</p>
            <template v-else>
              <p class="insight-copy">{{ formStates[dashboard.form.status]?.text }}</p>
              <dl class="form-metrics">
                <div><dt>Forma (CTL)</dt><dd>{{ dashboard.form.ctl }}<small v-if="dashboard.form.ctl_change_7d != null">{{ signed(dashboard.form.ctl_change_7d) }} en 7 días</small></dd></div>
                <div><dt>Fatiga (ATL)</dt><dd>{{ dashboard.form.atl }}</dd></div>
                <div><dt>Balance (TSB)</dt><dd>{{ signed(dashboard.form.tsb) }}</dd></div>
              </dl>
              <p class="insight-note">Dato del {{ dateLabel(dashboard.form.date) }}<span v-if="dashboard.form.source"> · {{ sourceNames[dashboard.form.source] || dashboard.form.source }}</span></p>
            </template>
          </section>
        </div>
        <div class="lower-grid">
          <section class="activity-panel">
            <div class="panel-heading">
              <div><span class="section-kicker">REGISTRO DE ACTIVIDAD</span>
                <h2>Sesiones de la semana</h2>
              </div><span class="count-pill">{{ dashboard.activities.length }}</span>
            </div>
            <p v-if="!dashboard.activities.length" class="empty-state">No hay sesiones registradas en esta semana.</p>
            <ul v-else class="activity-list">
              <li v-for="activity in dashboard.activities" :key="activity.id"><a
                  class="activity-row dashboard-activity-row" :href="activityHref(activity.id)"
                  @click.prevent="navigateTo(activityHref(activity.id))"><span class="activity-sport"
                    :class="activity.sport"><AppIcon :name="activity.sport || 'other'" :size="14" />{{ sportNames[activity.sport] || 'Otro' }}</span><span
                    class="activity-date">{{ dateLabel(activity.date, {
                      weekday: 'short', day: 'numeric', month: 'short'
                    }) }}</span><span class="activity-metrics">{{ activity.duration_minutes == null ? 'Sin dato' :
                      `${activity.duration_minutes} min` }}<span
                      v-if="activity.sport !== 'strength' && activity.distance_km != null"> · {{ activity.distance_km }}
                      km</span></span><span v-if="activity.intensity || activity.training_load != null" class="activity-load"><span
                      v-if="activity.intensity" class="intensity-chip" :class="activity.intensity.level">{{ intensityNames[activity.intensity.level] }}</span><span
                      v-if="activity.training_load != null">carga {{ activity.training_load }}</span></span><span class="row-arrow" aria-hidden="true">›</span></a></li>
            </ul>
          </section>
          <section class="source-panel">
            <div class="panel-heading">
              <div><span class="section-kicker">ORIGEN DE LOS DATOS</span>
                <h2>Estado de las fuentes</h2>
              </div>
            </div>
            <div v-for="kind in ['activity', 'wellness']" :key="kind" class="source-group">
              <h3>{{ kind === 'activity' ? 'Actividades' : 'Bienestar' }}</h3>
              <p v-if="!Object.keys(dashboard.providers[kind]).length" class="source-empty">Sin información del
                proveedor</p>
              <div v-for="(provider, name) in dashboard.providers[kind]" :key="name" class="source-row"><span
                  class="source-name">{{ name }}</span><span class="source-detail">{{ provider.status }}<small>Último
                    dato: {{ dateTimeLabel(provider.last_success_at) }}</small></span></div>
            </div>
          </section>
        </div>
      </template>
    </main>
  </div>
</template>
