<script setup>
import { computed, nextTick, onMounted, reactive, ref } from 'vue'
import AppIcon from './AppIcon.vue'
import StrengthProfileSection from './StrengthProfileSection.vue'

const props = defineProps({ account: { type: Object, default: () => ({}) } })
const emit = defineEmits(['unauthorized'])

const FIELDS = {
  name: { label: 'Nombre', type: 'text', max: 80 },
  sex: { label: 'Sexo', type: 'select' },
  age: { label: 'Edad', unit: 'años', type: 'number', min: 12, max: 90, step: 1 },
  height_cm: { label: 'Altura', unit: 'cm', type: 'number', min: 100, max: 230, step: 0.5 },
  weight_kg: { label: 'Peso', unit: 'kg', type: 'number', min: 35, max: 200, step: 0.1 },
  ftp: { label: 'FTP', unit: 'W', type: 'number', min: 50, max: 600, step: 1, hint: 'Potencia que aguantas ~1 hora' },
  max_hr: { label: 'FC máxima', unit: 'ppm', type: 'number', min: 90, max: 230, step: 1 },
  resting_hr: { label: 'FC en reposo', unit: 'ppm', type: 'number', min: 30, max: 100, step: 1 },
  lactate_hr: { label: 'FC umbral', unit: 'ppm', type: 'number', min: 90, max: 220, step: 1, hint: 'Umbral de lactato' },
  vt1_hr: { label: 'VT1 · pulso', unit: 'ppm', type: 'number', min: 70, max: 190, step: 1, hint: 'Umbral aeróbico' },
  vt2_hr: { label: 'VT2 · pulso', unit: 'ppm', type: 'number', min: 90, max: 220, step: 1, hint: 'Umbral anaeróbico' },
  vt1_power: { label: 'VT1 · potencia', unit: 'W', type: 'number', min: 50, max: 600, step: 1 },
  vt2_power: { label: 'VT2 · potencia', unit: 'W', type: 'number', min: 50, max: 600, step: 1 },
  max_power: { label: 'Potencia máxima', unit: 'W', type: 'number', min: 100, max: 1000, step: 1, hint: 'Pico de la prueba en rampa' },
  vo2max: { label: 'VO2max', unit: 'ml/kg/min', type: 'number', min: 25, max: 90, step: 0.1 },
  running_threshold_pace: { label: 'Ritmo umbral', unit: '/km', type: 'pace', hint: 'Carrera a pie, M:SS' },
  notes: { label: 'Notas para el coach', type: 'textarea', max: 500 },
}
const SEX = { hombre: 'Hombre', mujer: 'Mujer', otro: 'Otro' }
const SECTIONS = {
  personal: ['name', 'sex', 'age', 'height_cm', 'weight_kg', 'notes'],
  performance: ['ftp', 'max_hr', 'resting_hr', 'lactate_hr', 'vt1_hr', 'vt2_hr', 'vt1_power', 'vt2_power', 'max_power', 'vo2max', 'running_threshold_pace'],
}
// What the coach and the plan need to set zones and loads.
const ESSENTIAL = ['sex', 'age', 'weight_kg', 'height_cm', 'ftp', 'max_hr', 'resting_hr']
const SOURCES = { garmin: 'Garmin', zepp: 'Zepp', intervals: 'intervals.icu', strava: 'Strava' }
const STATUS = {
  connected: { label: 'Conectada', tone: 'ok' },
  error: { label: 'Con errores', tone: 'warn' },
  not_connected: { label: 'Sin conectar', tone: 'off' },
}
const DATA_KINDS = { activities: 'actividades', wellness: 'bienestar' }

const data = ref(null)
const loading = ref(true)
const error = ref('')
const notice = ref('')
const busy = ref(false)
const editing = ref(null)
const draft = reactive({})
const uploading = ref(false)
const dragOver = ref(false)
const fileInput = ref(null)
const testDrafts = reactive({})
const confirmDiscard = ref(null)

const profile = computed(() => data.value?.profile || {})
const devices = computed(() => data.value?.device_values || {})
const initials = computed(() => {
  const source = (profile.value.name || props.account?.email || 'T').trim()
  return source.split(/[\s@._-]+/).filter(Boolean).slice(0, 2).map((part) => part[0].toUpperCase()).join('')
})
const missing = computed(() => ESSENTIAL.filter((key) => profile.value[key] == null))
const completeness = computed(() => Math.round(((ESSENTIAL.length - missing.value.length) / ESSENTIAL.length) * 100))
const wattsPerKg = computed(() => {
  const { ftp, weight_kg: weight } = profile.value
  return ftp && weight ? (ftp / weight).toFixed(2) : null
})
const pendingTests = computed(() => (data.value?.lab_tests || []).filter((test) => test.status === 'pending'))
const connectedCount = computed(() => (data.value?.platforms || []).filter((p) => p.status === 'connected').length)

async function api(url, options = {}) {
  const init = { credentials: 'same-origin', ...options }
  if (options.method && options.method !== 'GET') {
    init.headers = { 'X-CSRF-Token': props.account?.csrf_token || '', ...(options.headers || {}) }
    if (options.json !== undefined) {
      init.headers['Content-Type'] = 'application/json'
      init.body = JSON.stringify(options.json)
    }
  }
  delete init.json
  const response = await fetch(url, init)
  if (response.status === 401) {
    emit('unauthorized')
    throw Object.assign(new Error('Sesión caducada'), { status: 401 })
  }
  const body = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(friendlyError(response.status, typeof body.detail === 'string' ? body.detail : ''))
  return body
}

function friendlyError(status, detail) {
  if (status === 413) return 'El archivo es demasiado grande (máximo 8 MB).'
  if (detail.includes('PDF or DOCX') || detail.includes('PDF o DOCX')) return 'Sube la prueba en PDF o DOCX.'
  if (detail === 'Could not read the document') return 'No he podido leer el documento. ¿Es un PDF con texto (no escaneado)?'
  if (detail === 'The test has no values to apply') return 'La prueba no tiene valores que aplicar.'
  const bounds = detail.match(/^(\w+) must be between ([\d.]+) and ([\d.]+)$/)
  if (bounds) return `${FIELDS[bounds[1]]?.label || bounds[1]}: debe estar entre ${bounds[2]} y ${bounds[3]}.`
  if (detail.endsWith('must be M:SS per km')) return 'Escribe el ritmo como M:SS (por ejemplo 4:35).'
  if (status === 404) return 'No encontrado.'
  return 'No se pudo completar. Inténtalo de nuevo.'
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    setData(await api('/api/web/profile'))
  } catch (cause) {
    if (cause.status !== 401) error.value = 'No se pudo cargar tu perfil.'
  } finally {
    loading.value = false
  }
}

function setData(body) {
  data.value = body
  for (const test of body.lab_tests || []) {
    if (test.status === 'pending' && !testDrafts[test.id]) testDrafts[test.id] = { ...test.profile_update }
  }
}

function display(key, value = profile.value[key]) {
  if (value == null || value === '') return null
  if (key === 'sex') return SEX[value] || value
  if (typeof value === 'number') return new Intl.NumberFormat('es-ES', { maximumFractionDigits: 1 }).format(value)
  return String(value)
}

function dateLabel(value, withTime = false) {
  if (!value) return ''
  const date = new Date(value.length <= 10 ? `${value}T12:00:00Z` : value)
  if (Number.isNaN(date.getTime())) return ''
  return new Intl.DateTimeFormat('es-ES', {
    day: 'numeric', month: 'short', year: withTime ? undefined : 'numeric',
    ...(withTime ? { hour: '2-digit', minute: '2-digit' } : {}), timeZone: 'Europe/Madrid',
  }).format(date)
}

async function startEdit(section, focusKey = null) {
  for (const key of Object.keys(draft)) delete draft[key]
  for (const key of SECTIONS[section]) draft[key] = profile.value[key] ?? ''
  editing.value = section
  notice.value = ''
  error.value = ''
  await nextTick()
  document.getElementById(`pf-${focusKey || SECTIONS[section][0]}`)?.focus()
}

function changes(section) {
  const update = {}
  for (const key of SECTIONS[section]) {
    const before = profile.value[key] ?? ''
    const after = typeof draft[key] === 'string' ? draft[key].trim() : draft[key]
    if (String(before) !== String(after ?? '')) update[key] = after === '' || after == null ? null : after
  }
  return update
}

async function saveSection(section) {
  const update = changes(section)
  if (!Object.keys(update).length) {
    editing.value = null
    return
  }
  busy.value = true
  error.value = ''
  try {
    setData(await api('/api/web/profile', { method: 'PATCH', json: update }))
    editing.value = null
    notice.value = 'Perfil guardado. El coach y el plan ya usan estos datos.'
  } catch (cause) {
    if (cause.status !== 401) error.value = cause.message
  } finally {
    busy.value = false
  }
}

const strengthSection = ref(null)

async function saveStrength(update) {
  busy.value = true
  error.value = ''
  try {
    setData(await api('/api/web/profile', { method: 'PATCH', json: update }))
    strengthSection.value?.close()
    notice.value = 'Perfil de fuerza guardado. El plan lo usará la próxima vez que lo generes.'
  } catch (cause) {
    if (cause.status !== 401) error.value = cause.message
  } finally {
    busy.value = false
  }
}

async function useDeviceValue(key) {
  busy.value = true
  error.value = ''
  try {
    setData(await api('/api/web/profile', { method: 'PATCH', json: { [key]: devices.value[key].value } }))
    notice.value = `${FIELDS[key].label} actualizado con el dato de ${SOURCES[devices.value[key]?.source] || 'tu reloj'}.`
  } catch (cause) {
    if (cause.status !== 401) error.value = cause.message
  } finally {
    busy.value = false
  }
}

function pickFile() {
  fileInput.value?.click()
}

async function upload(file) {
  if (!file) return
  if (!/\.(pdf|docx)$/i.test(file.name)) {
    error.value = 'Sube la prueba en PDF o DOCX.'
    return
  }
  if (file.size > 8 * 1024 * 1024) {
    error.value = 'El archivo es demasiado grande (máximo 8 MB).'
    return
  }
  uploading.value = true
  error.value = ''
  notice.value = ''
  try {
    const body = await api('/api/web/profile/lab-tests', {
      method: 'POST', body: file,
      headers: { 'Content-Type': file.type || 'application/octet-stream', 'X-File-Name': encodeURIComponent(file.name) },
    })
    const test = body.lab_test
    testDrafts[test.id] = { ...test.profile_update }
    data.value = { ...data.value, lab_tests: [test, ...(data.value?.lab_tests || [])] }
    notice.value = Object.keys(test.profile_update).length
      ? 'Prueba leída. Revisa los valores y aplícalos a tu perfil.'
      : 'He leído la prueba, pero no encontré valores claros. Puedes introducirlos a mano en tu perfil.'
  } catch (cause) {
    if (cause.status !== 401) error.value = cause.message
  } finally {
    uploading.value = false
    if (fileInput.value) fileInput.value.value = ''
  }
}

function onDrop(event) {
  dragOver.value = false
  upload(event.dataTransfer?.files?.[0])
}

async function applyTest(test) {
  busy.value = true
  error.value = ''
  try {
    const values = Object.fromEntries(Object.entries(testDrafts[test.id] || {}).filter(([key]) => FIELDS[key]))
    setData(await api(`/api/web/profile/lab-tests/${encodeURIComponent(test.id)}/apply`, { method: 'POST', json: { values } }))
    notice.value = 'Valores de la prueba aplicados a tu perfil.'
  } catch (cause) {
    if (cause.status !== 401) error.value = cause.message
  } finally {
    busy.value = false
  }
}

async function discardTest(test) {
  busy.value = true
  error.value = ''
  try {
    setData(await api(`/api/web/profile/lab-tests/${encodeURIComponent(test.id)}/discard`, { method: 'POST' }))
    confirmDiscard.value = null
    notice.value = 'Prueba descartada.'
  } catch (cause) {
    if (cause.status !== 401) error.value = cause.message
  } finally {
    busy.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="profile-view">
    <div class="dashboard-top">
      <div>
        <div class="eyebrow">TU FICHA DE ATLETA</div>
        <h1 tabindex="-1">Perfil</h1>
        <p class="intro-copy">Tus datos, tus umbrales y de dónde salen. El coach y el plan los usan para calcular zonas y cargas.</p>
      </div>
    </div>

    <p v-if="error" role="alert" class="page-error">{{ error }}</p>
    <p v-if="notice" role="status" class="profile-notice"><AppIcon name="check" :size="16" />{{ notice }}</p>
    <div v-if="loading" class="loading-panel">Cargando tu perfil…</div>

    <template v-else-if="data">
      <section class="profile-hero" :class="{ editing: editing === 'personal' }" aria-labelledby="profile-personal">
        <div class="profile-avatar" aria-hidden="true">{{ initials }}</div>
        <div class="profile-hero-main">
          <div class="section-kicker">DATOS PERSONALES</div>
          <h2 id="profile-personal">
            <template v-if="profile.name">{{ profile.name }}</template>
            <button v-else-if="editing !== 'personal'" type="button" class="profile-name-add" @click="startEdit('personal')">Añade tu nombre</button>
            <template v-else>Tus datos</template>
          </h2>
          <p class="profile-email">{{ data.email }}</p>
          <form v-if="editing === 'personal'" class="profile-form" @submit.prevent="saveSection('personal')">
            <div v-for="key in SECTIONS.personal" :key="key" class="profile-field" :class="{ wide: key === 'notes' || key === 'name' }">
              <label :for="'pf-' + key">{{ FIELDS[key].label }}<small v-if="FIELDS[key].unit">({{ FIELDS[key].unit }})</small></label>
              <select v-if="FIELDS[key].type === 'select'" :id="'pf-' + key" v-model="draft[key]">
                <option value="">Sin indicar</option>
                <option v-for="(label, value) in SEX" :key="value" :value="value">{{ label }}</option>
              </select>
              <textarea v-else-if="FIELDS[key].type === 'textarea'" :id="'pf-' + key" v-model="draft[key]" rows="3"
                :maxlength="FIELDS[key].max" placeholder="Lesiones, preferencias, horarios…"></textarea>
              <input v-else :id="'pf-' + key" v-model="draft[key]" :type="FIELDS[key].type === 'number' ? 'number' : 'text'"
                :min="FIELDS[key].min" :max="FIELDS[key].type === 'number' ? FIELDS[key].max : undefined"
                :maxlength="FIELDS[key].type === 'text' ? FIELDS[key].max : undefined" :step="FIELDS[key].step"
                :autocomplete="key === 'name' ? 'name' : 'off'" />
            </div>
            <div class="profile-form-actions">
              <button class="primary-button" type="submit" :disabled="busy">{{ busy ? 'Guardando…' : 'Guardar' }}</button>
              <button class="text-button" type="button" @click="editing = null">Cancelar</button>
            </div>
          </form>
          <template v-else>
            <ul class="profile-chips">
              <li v-for="key in ['age', 'sex', 'weight_kg', 'height_cm']" :key="key" :class="{ empty: profile[key] == null }">
                <button type="button" @click="startEdit('personal', key)">
                  <template v-if="profile[key] != null">{{ display(key) }}{{ FIELDS[key].unit ? ' ' + FIELDS[key].unit : '' }}</template>
                  <template v-else>+ {{ FIELDS[key].label.toLowerCase() }}</template>
                </button>
              </li>
              <li v-if="wattsPerKg" class="accent"><span>{{ wattsPerKg }} W/kg</span></li>
            </ul>
            <p v-if="profile.notes" class="profile-hero-note"><strong>Notas para el coach:</strong> {{ profile.notes }}</p>
          </template>
        </div>
        <div class="profile-hero-side">
          <button v-if="editing !== 'personal'" class="secondary-button" type="button" @click="startEdit('personal')">Editar</button>
          <div class="profile-meter" :style="{ '--fill': completeness + '%' }">
            <div class="profile-meter-ring"><span class="profile-meter-value"><b>{{ completeness }}</b><small>%</small></span></div>
            <p v-if="missing.length">Faltan: {{ missing.map((key) => FIELDS[key].label.toLowerCase()).join(', ') }}</p>
            <p v-else>Perfil completo</p>
          </div>
        </div>
      </section>

      <section class="profile-section" aria-labelledby="profile-performance">
        <div class="panel-heading">
          <div><span class="section-kicker">TU MOTOR</span><h2 id="profile-performance">Rendimiento y umbrales</h2></div>
          <button v-if="editing !== 'performance'" class="secondary-button" type="button" @click="startEdit('performance')">Editar</button>
        </div>
        <form v-if="editing === 'performance'" class="profile-form" @submit.prevent="saveSection('performance')">
          <div v-for="key in SECTIONS.performance" :key="key" class="profile-field">
            <label :for="'pf-' + key">{{ FIELDS[key].label }}<small v-if="FIELDS[key].unit"> ({{ FIELDS[key].unit }})</small></label>
            <input :id="'pf-' + key" v-model="draft[key]" :type="FIELDS[key].type === 'number' ? 'number' : 'text'"
              :min="FIELDS[key].min" :max="FIELDS[key].max" :step="FIELDS[key].step"
              :placeholder="FIELDS[key].type === 'pace' ? '4:35' : ''" :pattern="FIELDS[key].type === 'pace' ? '\\d{1,2}:[0-5]\\d' : undefined" />
          </div>
          <div class="profile-form-actions">
            <button class="primary-button" type="submit" :disabled="busy">{{ busy ? 'Guardando…' : 'Guardar' }}</button>
            <button class="text-button" type="button" @click="editing = null">Cancelar</button>
          </div>
        </form>
        <dl v-else class="profile-grid performance">
          <div v-for="key in SECTIONS.performance" :key="key" class="profile-tile" :class="{ featured: key === 'ftp' }">
            <dt>{{ FIELDS[key].label }}<span v-if="FIELDS[key].hint" class="tile-hint">{{ FIELDS[key].hint }}</span></dt>
            <dd v-if="display(key)">{{ display(key) }}<small v-if="FIELDS[key].unit"> {{ FIELDS[key].unit }}</small></dd>
            <dd v-else class="empty">Sin indicar</dd>
            <p v-if="key === 'ftp' && wattsPerKg" class="tile-sub">{{ wattsPerKg }} W/kg</p>
            <p v-if="devices[key] && devices[key].value !== profile[key]" class="tile-device">
              <span>{{ SOURCES[devices[key].source] || 'Reloj' }}: <strong>{{ display(key, devices[key].value) }}</strong></span>
              <button type="button" class="link-button" :disabled="busy" @click="useDeviceValue(key)">Usar</button>
            </p>
          </div>
        </dl>
        <p class="goal-meta">Si tu reloj estima un valor distinto, lo verás debajo. Solo cambia en tu perfil si pulsas «Usar».</p>
      </section>

      <StrengthProfileSection ref="strengthSection" :profile="profile" :busy="busy" @save="saveStrength" />

      <section class="profile-section" aria-labelledby="profile-tests">
        <div class="panel-heading">
          <div><span class="section-kicker">LABORATORIO</span><h2 id="profile-tests">Pruebas de esfuerzo</h2></div>
          <span v-if="pendingTests.length" class="count-pill">{{ pendingTests.length }} por revisar</span>
        </div>
        <div class="profile-drop" :class="{ over: dragOver, busy: uploading }" @dragover.prevent="dragOver = true"
          @dragleave="dragOver = false" @drop.prevent="onDrop">
          <span class="profile-drop-icon"><AppIcon name="upload" :size="26" /></span>
          <div>
            <strong>{{ uploading ? 'Leyendo la prueba…' : 'Sube tu prueba de esfuerzo' }}</strong>
            <p>PDF o DOCX, hasta 8 MB. Leo FC máxima, VT1, VT2, potencias, ritmos y VO2max. El archivo no se guarda: solo los valores que detecto.</p>
          </div>
          <button class="secondary-button" type="button" :disabled="uploading" @click="pickFile">Elegir archivo</button>
          <input ref="fileInput" class="visually-hidden" type="file" accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            aria-label="Archivo de la prueba de esfuerzo" @change="upload($event.target.files[0])" />
        </div>

        <p v-if="!data.lab_tests.length" class="empty-state">Aún no has subido ninguna prueba. También puedes enviarla al bot de Telegram.</p>
        <ul v-else class="profile-tests">
          <li v-for="test in data.lab_tests" :key="test.id" class="profile-test" :class="test.status">
            <div class="profile-test-head">
              <span class="profile-test-icon"><AppIcon name="file" :size="20" /></span>
              <div>
                <strong>{{ test.name }}</strong>
                <span class="goal-meta"><template v-if="test.test_date">Prueba del {{ dateLabel(test.test_date) }} · </template>{{ test.origin === 'web' ? 'subida' : 'enviada por Telegram' }} el {{ dateLabel(test.created_at) }}</span>
              </div>
              <span class="profile-status" :data-tone="test.status === 'applied' ? 'ok' : 'warn'">
                {{ test.status === 'applied' ? 'Aplicada' : 'Por revisar' }}</span>
            </div>
            <template v-if="test.status === 'pending'">
              <div v-if="Object.keys(testDrafts[test.id] || {}).length" class="profile-test-values">
                <label v-for="(value, key) in testDrafts[test.id]" :key="key" v-show="FIELDS[key]">
                  <span>{{ FIELDS[key]?.label }}<small v-if="FIELDS[key]?.unit"> {{ FIELDS[key].unit }}</small></span>
                  <input v-model="testDrafts[test.id][key]" :type="FIELDS[key]?.type === 'number' ? 'number' : 'text'"
                    :step="FIELDS[key]?.step" />
                  <small v-if="profile[key] != null" class="was">Ahora: {{ display(key) }}</small>
                </label>
              </div>
              <p v-if="test.hr_zones?.length" class="profile-test-zones"><strong>Zonas de pulso del informe:</strong>
                <span v-for="(zone, index) in test.hr_zones" :key="index">Z{{ index + 1 }} {{ zone }}</span></p>
              <ul v-if="test.notes.length" class="profile-test-notes">
                <li v-for="note in test.notes" :key="note">{{ note }}</li>
              </ul>
              <div class="profile-test-actions">
                <button v-if="Object.keys(testDrafts[test.id] || {}).length" class="primary-button" type="button" :disabled="busy"
                  @click="applyTest(test)">Aplicar a mi perfil</button>
                <template v-if="confirmDiscard === test.id">
                  <span>¿Descartar esta prueba?</span>
                  <button class="secondary-button" type="button" :disabled="busy" @click="discardTest(test)">Sí, descartar</button>
                  <button class="text-button" type="button" @click="confirmDiscard = null">No</button>
                </template>
                <button v-else class="text-button" type="button" @click="confirmDiscard = test.id">Descartar</button>
              </div>
            </template>
            <p v-else class="profile-test-summary">
              <span v-for="(value, key) in test.profile_update" :key="key" v-show="FIELDS[key]">{{ FIELDS[key]?.label }} {{ display(key, value) }}{{ FIELDS[key]?.unit ? ' ' + FIELDS[key].unit : '' }}</span>
            </p>
          </li>
        </ul>
      </section>

      <section class="profile-section" aria-labelledby="profile-platforms">
        <div class="panel-heading">
          <div><span class="section-kicker">DE DÓNDE SALEN TUS DATOS</span><h2 id="profile-platforms">Plataformas</h2></div>
          <span class="count-pill">{{ connectedCount }} conectadas</span>
        </div>
        <ul class="platform-grid">
          <li v-for="platform in data.platforms" :key="platform.id" class="platform-card" :data-status="platform.status">
            <div class="platform-head">
              <span class="platform-logo" aria-hidden="true">{{ platform.label.slice(0, 1) }}</span>
              <div class="platform-title"><strong>{{ platform.label }}</strong>
                <span class="profile-status" :data-tone="STATUS[platform.status].tone">{{ STATUS[platform.status].label }}</span></div>
            </div>
            <p>{{ platform.offers }}</p>
            <p class="goal-meta">
              <template v-if="platform.last_success_at">Último dato: {{ dateLabel(platform.last_success_at, true) }}</template>
              <template v-else>Sin datos recibidos</template>
              <template v-if="platform.data.length"> · {{ platform.data.map((kind) => DATA_KINDS[kind]).join(' y ') }}</template>
              <template v-if="platform.priority && platform.status === 'connected'"> · prioridad {{ platform.priority }}</template>
            </p>
          </li>
        </ul>
        <h3 class="platform-subtitle">Próximamente</h3>
        <ul class="platform-grid upcoming">
          <li v-for="platform in data.upcoming_platforms" :key="platform.id" class="platform-card" data-status="upcoming">
            <div class="platform-head">
              <span class="platform-logo" aria-hidden="true">{{ platform.label.slice(0, 1) }}</span>
              <div class="platform-title"><strong>{{ platform.label }}</strong>
                <span class="profile-status" data-tone="soon">Próximamente</span></div>
            </div>
            <p>{{ platform.offers }}</p>
          </li>
        </ul>
        <p class="goal-meta">Las conexiones se configuran en el ordenador que sincroniza tus datos. trAIner usa los dispositivos que tengas, sin depender de una marca.</p>
      </section>
    </template>
  </div>
</template>
