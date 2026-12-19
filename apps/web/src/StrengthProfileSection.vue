<script setup>
import { reactive, ref } from 'vue'

// Stage 7 · strength profile (spec §1). Nothing is guessed: what is not filled stays "sin indicar".
const props = defineProps({
  profile: { type: Object, default: () => ({}) },
  busy: { type: Boolean, default: false },
})
const emit = defineEmits(['save'])

const LOAD = { ninguna: 'Ninguna', algo: 'Algo (técnica básica)', habitual: 'Entreno con cargas de forma habitual' }
const JUMPS = { ninguna: 'Ninguna', suaves: 'Comba o saltos suaves', habitual: 'Pliometría habitual' }
const EQUIPMENT = { peso_corporal: 'Peso corporal', bandas: 'Bandas', mancuernas: 'Mancuernas o kettlebell', barra: 'Barra y discos', maquinas: 'Máquinas de gimnasio', cajon: 'Cajón o banco' }
const MINUTES = [20, 30, 45]
const TYPES = { resuelto: 'Antecedente resuelto', sintomas: 'Hoy me da síntomas', restriccion: 'Restricción de un profesional' }
const ZONES = { rodilla: 'Rodilla', tobillo: 'Tobillo y Aquiles', cadera: 'Cadera', lumbar: 'Lumbar', hombro: 'Hombro', otra: 'Otra' }
const MOVEMENTS = { sentadilla_profunda: 'Sentadilla profunda', zancada: 'Zancada o búlgara', saltos: 'Saltos', peso_muerto: 'Peso muerto o bisagra con carga', carga_espalda: 'Barra sobre la espalda', gemelo_de_pie: 'Gemelo de pie con peso', por_encima_cabeza: 'Brazos por encima de la cabeza', excentrico: 'Bajadas lentas' }

const editing = ref(false)
const draft = reactive({})

function start() {
  const p = props.profile
  Object.assign(draft, {
    strength_load_experience: p.strength_load_experience || '',
    strength_jump_experience: p.strength_jump_experience || '',
    strength_equipment: [...(p.strength_equipment || [])],
    dumbbells: (p.strength_dumbbells_kg || []).join(', '),
    strength_session_minutes: p.strength_session_minutes || 30,
    strength_same_day_ok: p.strength_same_day_ok === true,
    strength_bike_handling: p.strength_bike_handling === true,
    strength_limitations: (p.strength_limitations || []).map((item) => ({ zone: '', movement: '', note: '', ...item })),
  })
  editing.value = true
}

function addLimitation() {
  draft.strength_limitations.push({ type: 'sintomas', zone: '', movement: '', note: '' })
}

function save() {
  const weights = String(draft.dumbbells || '').split(/[;,\s]+/).map((v) => Number(v.replace(',', '.'))).filter((v) => v > 0)
  emit('save', {
    strength_load_experience: draft.strength_load_experience || null,
    strength_jump_experience: draft.strength_jump_experience || null,
    strength_equipment: draft.strength_equipment.length ? draft.strength_equipment : null,
    strength_dumbbells_kg: weights.length ? weights : null,
    strength_session_minutes: Number(draft.strength_session_minutes),
    strength_same_day_ok: draft.strength_same_day_ok,
    strength_bike_handling: draft.strength_bike_handling,
    strength_limitations: draft.strength_limitations
      .filter((item) => item.zone || item.movement)
      .map((item) => ({ type: item.type, ...(item.zone ? { zone: item.zone } : {}), ...(item.movement ? { movement: item.movement } : {}), ...(item.note ? { note: item.note } : {}) })),
  })
}

defineExpose({ close: () => { editing.value = false } })
</script>

<template>
  <section class="profile-section" aria-labelledby="profile-strength">
    <div class="panel-heading">
      <div><span class="section-kicker">FUERZA</span><h2 id="profile-strength">Tu perfil de fuerza</h2></div>
      <button v-if="!editing" class="secondary-button" type="button" @click="start">Editar</button>
    </div>
    <form v-if="editing" class="profile-form" @submit.prevent="save">
      <div class="profile-field">
        <label for="sf-load">Experiencia con cargas</label>
        <select id="sf-load" v-model="draft.strength_load_experience">
          <option value="">Sin indicar</option>
          <option v-for="(label, value) in LOAD" :key="value" :value="value">{{ label }}</option>
        </select>
      </div>
      <div class="profile-field">
        <label for="sf-jumps">Experiencia con saltos</label>
        <select id="sf-jumps" v-model="draft.strength_jump_experience">
          <option value="">Sin indicar</option>
          <option v-for="(label, value) in JUMPS" :key="value" :value="value">{{ label }}</option>
        </select>
      </div>
      <div class="profile-field">
        <label for="sf-minutes">Duración de la sesión</label>
        <select id="sf-minutes" v-model="draft.strength_session_minutes">
          <option v-for="m in MINUTES" :key="m" :value="m">{{ m }} min</option>
        </select>
      </div>
      <fieldset class="profile-field wide">
        <legend class="section-kicker">Material</legend>
        <div class="strength-options">
          <label v-for="(label, value) in EQUIPMENT" :key="value" class="strength-inline">
            <input v-model="draft.strength_equipment" type="checkbox" :value="value" /> {{ label }}
          </label>
        </div>
      </fieldset>
      <div v-if="draft.strength_equipment.includes('mancuernas')" class="profile-field">
        <label for="sf-dumbbells">Mancuernas que tienes <small>(kg, por mano)</small></label>
        <input id="sf-dumbbells" v-model="draft.dumbbells" placeholder="8, 10, 12" inputmode="decimal" />
      </div>
      <div class="profile-field wide strength-options">
        <label class="strength-inline"><input v-model="draft.strength_same_day_ok" type="checkbox" /> Puedo hacer fuerza el mismo día que una sesión de calidad</label>
        <label class="strength-inline"><input v-model="draft.strength_bike_handling" type="checkbox" /> En gravel o MTB me cuesta el manejo o se me cargan brazos y manos</label>
      </div>
      <fieldset class="profile-field wide">
        <legend class="section-kicker">Molestias, lesiones o restricciones</legend>
        <p class="goal-meta">Un antecedente resuelto no cambia nada. Si algo hoy te da síntomas, el plan quita ese movimiento y solo te ofrece una alternativa que ya toleres. No es un tratamiento: si el dolor empeora, consulta a un profesional.</p>
        <div v-for="(item, index) in draft.strength_limitations" :key="index" class="strength-limit-row">
          <label>Tipo
            <select v-model="item.type"><option v-for="(label, value) in TYPES" :key="value" :value="value">{{ label }}</option></select>
          </label>
          <label>Zona
            <select v-model="item.zone"><option value="">—</option><option v-for="(label, value) in ZONES" :key="value" :value="value">{{ label }}</option></select>
          </label>
          <label>Movimiento
            <select v-model="item.movement"><option value="">—</option><option v-for="(label, value) in MOVEMENTS" :key="value" :value="value">{{ label }}</option></select>
          </label>
          <label>Nota
            <input v-model="item.note" maxlength="200" />
          </label>
          <button type="button" class="text-button" @click="draft.strength_limitations.splice(index, 1)">Quitar</button>
        </div>
        <button type="button" class="secondary-button" @click="addLimitation">Añadir</button>
      </fieldset>
      <div class="profile-form-actions">
        <button class="primary-button" type="submit" :disabled="busy">{{ busy ? 'Guardando…' : 'Guardar' }}</button>
        <button class="text-button" type="button" @click="editing = false">Cancelar</button>
      </div>
    </form>
    <dl v-else class="strength-profile-grid">
      <div class="profile-tile"><dt>Experiencia con cargas</dt>
        <dd v-if="profile.strength_load_experience">{{ LOAD[profile.strength_load_experience] }}</dd><dd v-else class="empty">Sin indicar</dd></div>
      <div class="profile-tile"><dt>Experiencia con saltos</dt>
        <dd v-if="profile.strength_jump_experience">{{ JUMPS[profile.strength_jump_experience] }}</dd><dd v-else class="empty">Sin indicar</dd></div>
      <div class="profile-tile"><dt>Duración de la sesión</dt><dd>{{ profile.strength_session_minutes || 30 }} min</dd></div>
      <div class="profile-tile"><dt>Material</dt>
        <dd v-if="profile.strength_equipment?.length"><ul class="strength-chips"><li v-for="item in profile.strength_equipment" :key="item">{{ EQUIPMENT[item] }}</li></ul></dd>
        <dd v-else class="empty">Sin indicar</dd>
        <p v-if="profile.strength_dumbbells_kg?.length" class="tile-sub">Mancuernas: {{ profile.strength_dumbbells_kg.join(', ') }} kg</p></div>
      <div class="profile-tile"><dt>Molestias y restricciones</dt>
        <dd v-if="profile.strength_limitations?.length"><ul class="strength-chips">
          <li v-for="(item, index) in profile.strength_limitations" :key="index">{{ TYPES[item.type] }}: {{ [ZONES[item.zone], MOVEMENTS[item.movement]].filter(Boolean).join(' · ') }}</li></ul></dd>
        <dd v-else class="empty">Ninguna</dd></div>
    </dl>
    <p class="goal-meta">El plan elige ejercicios y pesos con lo que registras en cada sesión (en el plan o con /fuerza en Telegram). La edad no cambia nada.</p>
  </section>
</template>
