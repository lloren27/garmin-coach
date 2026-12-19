<script setup>
import { computed, reactive, ref } from 'vue'
import AppIcon from './AppIcon.vue'
import ExerciseGuide from './ExerciseGuide.vue'
import { guideFor } from './exerciseGuide.js'

// Stage 7: the exercises of a strength session, the form to log what was done and the two short questions.
const props = defineProps({
  session: { type: Object, required: true },
  account: { type: Object, default: () => ({}) },
  logged: { type: Object, default: null },
  canLog: { type: Boolean, default: false },
})
const emit = defineEmits(['logged', 'unauthorized'])

const open = ref(false)
const busy = ref(false)
const error = ref('')
const feedbackSaved = ref({})
const rows = reactive([])
const guideItem = ref(null)
const exercises = computed(() => props.session.strength?.exercises || [])

function restLabel(seconds) {
  if (!seconds) return ''
  return seconds >= 60 ? `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}` : `${seconds} s`
}

function span(pair) {
  if (!Array.isArray(pair)) return ''
  return pair[0] === pair[1] ? `${pair[0]}` : `${pair[0]}–${pair[1]}`
}

function volume(item) {
  if (item.role === 'jump') return `${item.sets} × ${item.reps?.[0]} ${item.unit || ''}`.trim()
  if (item.hold_s) return `${item.sets} × ${item.hold_s} s${item.unilateral ? ' por lado' : ''}`
  return `${item.sets} × ${span(item.reps)}${item.unilateral ? ' por lado' : ''}`
}

function loadLabel(item) {
  if (item.role === 'jump') return ''
  return item.load_text || ''
}

function startLog() {
  rows.splice(0, rows.length, ...exercises.value.map((item) => ({
    variant_id: item.id,
    name: item.name,
    hold: !!item.hold_s,
    bodyweight: item.load == null && ['peso corporal', 'banda'].includes(item.load_text),
    jump: item.role === 'jump',
    weight: item.load ?? '',
    per_hand: item.per_hand === true,
    reps: Array.from({ length: item.sets || 1 }, () => (item.hold_s ? item.hold_s : item.reps?.[1] ?? '')),
    rir: Array.from({ length: item.sets || 1 }, () => ''),
    done: true,
    mastered: false,
    tolerated: true,
  })))
  error.value = ''
  open.value = true
}

function payload() {
  const entries = []
  for (const row of rows) {
    if (!row.done) continue
    const reps = row.reps.map((value) => Number(value)).filter((value) => Number.isInteger(value) && value > 0)
    if (!reps.length) continue
    const rirs = row.rir.map((value) => (value === '' ? null : Number(value)))
    const entry = { variant_id: row.variant_id, reps, mastered: row.mastered, tolerated: row.tolerated }
    if (!row.hold && !row.jump && !row.bodyweight && row.weight !== '' && row.weight != null) {
      entry.weight_kg = Number(String(row.weight).replace(',', '.'))
      entry.per_hand = row.per_hand
    }
    if (!row.hold && !row.jump) {
      if (rirs.length === reps.length && rirs.every((value) => value != null && !Number.isNaN(value))) entry.rir_sets = rirs
      else if (rirs[rirs.length - 1] != null && !Number.isNaN(rirs[rirs.length - 1])) entry.rir = rirs[rirs.length - 1]
    }
    entries.push(entry)
  }
  return { plan_session_id: props.session.id, date: props.session.date, entries }
}

async function call(url, method, json) {
  const response = await fetch(url, {
    method, credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': props.account?.csrf_token || '' },
    body: JSON.stringify(json),
  })
  if (response.status === 401) {
    emit('unauthorized')
    throw new Error('Tu sesión ha caducado.')
  }
  const body = await response.json().catch(() => ({}))
  if (!response.ok) {
    if (body.detail === 'This plan session is already logged') throw new Error('Esta sesión ya está registrada.')
    if (body.detail === 'Log at least one exercise with reps or weight') throw new Error('Marca al menos un ejercicio con sus repeticiones.')
    throw new Error('No se pudo guardar. Revisa los números e inténtalo de nuevo.')
  }
  return body
}

async function save() {
  busy.value = true
  error.value = ''
  try {
    const body = await call('/api/web/strength/sessions', 'POST', payload())
    open.value = false
    emit('logged', body.session)
  } catch (cause) {
    error.value = cause.message
  } finally {
    busy.value = false
  }
}

async function answer(key, value) {
  if (!props.logged) return
  busy.value = true
  error.value = ''
  try {
    await call(`/api/web/strength/sessions/${encodeURIComponent(props.logged.id)}/feedback`, 'PATCH', { [key]: value })
    feedbackSaved.value = { ...feedbackSaved.value, [key]: value }
  } catch (cause) {
    error.value = cause.message
  } finally {
    busy.value = false
  }
}

function answered(key) {
  if (key in feedbackSaved.value) return feedbackSaved.value[key]
  return props.logged?.feedback?.[key]
}
</script>

<template>
  <div class="strength-session">
    <p v-if="session.recommended" class="strength-recommended"><AppIcon name="strength" :size="14" />Recomendada en esta fase</p>
    <div class="strength-table-wrap">
      <table class="strength-table">
        <caption class="visually-hidden">Ejercicios de {{ session.title }}</caption>
        <thead>
          <tr><th scope="col">Ejercicio</th><th scope="col">Series</th><th scope="col">RIR</th><th scope="col">Peso</th><th scope="col">Descanso</th></tr>
        </thead>
        <tbody>
          <tr v-for="item in exercises" :key="item.id" :data-role="item.role">
            <th scope="row">
              <span class="strength-name">{{ item.name }}</span>
              <button v-if="guideFor(item.id)" type="button" class="link-button strength-how" @click="guideItem = item">
                <AppIcon name="technique" :size="14" />Cómo se hace
              </button>
              <span v-if="item.adaptation" class="strength-tag">Adaptación</span>
              <span v-if="item.technique" class="strength-technique">{{ item.technique }}</span>
            </th>
            <td>{{ volume(item) }}</td>
            <td>{{ item.rir && !item.hold_s ? span(item.rir) : '—' }}</td>
            <td class="strength-load">{{ loadLabel(item) || '—' }}</td>
            <td>{{ restLabel(item.rest_s) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <ExerciseGuide v-if="guideItem" :name="guideItem.name" :guide="guideFor(guideItem.id)" @close="guideItem = null" />
    <p v-if="session.strength?.reduction" class="strength-note">Semana más suave: {{ session.strength.reduction }}.</p>
    <ul v-if="session.strength?.omitted?.length" class="strength-omitted">
      <li v-for="note in session.strength.omitted" :key="note">{{ note }}</li>
    </ul>

    <div v-if="logged" class="strength-logged">
      <p class="strength-done"><AppIcon name="check" :size="15" />Registrada: {{ logged.entries?.length || 0 }} ejercicios.</p>
      <fieldset class="strength-feedback">
        <legend>Dos preguntas para ajustar la fuerza</legend>
        <div>
          <span>¿Tienes agujetas que te limiten el movimiento?</span>
          <button type="button" class="chip-button" :aria-pressed="answered('soreness_limits') === true" :disabled="busy" @click="answer('soreness_limits', true)">Sí</button>
          <button type="button" class="chip-button" :aria-pressed="answered('soreness_limits') === false" :disabled="busy" @click="answer('soreness_limits', false)">No</button>
        </div>
        <div>
          <span>En tu siguiente sesión clave, ¿notaste las piernas cargadas por la fuerza?</span>
          <button type="button" class="chip-button" :aria-pressed="answered('legs_heavy_key') === true" :disabled="busy" @click="answer('legs_heavy_key', true)">Sí</button>
          <button type="button" class="chip-button" :aria-pressed="answered('legs_heavy_key') === false" :disabled="busy" @click="answer('legs_heavy_key', false)">No</button>
        </div>
      </fieldset>
    </div>
    <template v-else-if="canLog">
      <button v-if="!open" type="button" class="secondary-button icon-button strength-log-button" @click="startLog"><AppIcon name="check" :size="16" />Registrar</button>
      <form v-else class="strength-log-form" @submit.prevent="save">
        <p class="goal-meta">Corrige lo que cambió. Solo se guarda lo que confirmes. El RIR son las repeticiones que te quedaban en cada serie.</p>
        <fieldset v-for="(row, index) in rows" :key="row.variant_id" class="strength-log-row" :disabled="!row.done">
          <legend>
            <label><input v-model="row.done" type="checkbox" :disabled="false" /> {{ row.name }}</label>
          </legend>
          <div v-if="!row.hold && !row.jump && !row.bodyweight" class="strength-log-weight">
            <label :for="`sw-${session.id}-${index}`">Peso (kg)</label>
            <input :id="`sw-${session.id}-${index}`" v-model="row.weight" inputmode="decimal" placeholder="—" />
            <label class="strength-inline"><input v-model="row.per_hand" type="checkbox" /> por mano</label>
          </div>
          <div class="strength-log-sets">
            <div v-for="(value, set) in row.reps" :key="set" class="strength-log-set">
              <span>Serie {{ set + 1 }}</span>
              <label :for="`sr-${session.id}-${index}-${set}`" class="visually-hidden">Repeticiones de la serie {{ set + 1 }}</label>
              <input :id="`sr-${session.id}-${index}-${set}`" v-model="row.reps[set]" inputmode="numeric" :placeholder="row.hold ? 's' : 'reps'" />
              <template v-if="!row.hold && !row.jump">
                <label :for="`sq-${session.id}-${index}-${set}`" class="visually-hidden">RIR de la serie {{ set + 1 }}</label>
                <input :id="`sq-${session.id}-${index}-${set}`" v-model="row.rir[set]" inputmode="numeric" placeholder="RIR" />
              </template>
            </div>
          </div>
          <div class="strength-log-flags">
            <label class="strength-inline"><input v-model="row.mastered" type="checkbox" /> La domino</label>
            <label class="strength-inline"><input v-model="row.tolerated" type="checkbox" /> La tolero bien</label>
          </div>
        </fieldset>
        <p v-if="error" role="alert" class="page-error">{{ error }}</p>
        <div class="profile-form-actions">
          <button class="primary-button" type="submit" :disabled="busy">{{ busy ? 'Guardando…' : 'Guardar sesión' }}</button>
          <button class="text-button" type="button" @click="open = false">Cancelar</button>
        </div>
      </form>
    </template>
    <p v-if="error && !open" role="alert" class="page-error">{{ error }}</p>
  </div>
</template>
