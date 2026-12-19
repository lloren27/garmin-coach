<script setup>
import { nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import ExerciseFigure from './ExerciseFigure.vue'

// Technique card of one exercise: start and end drawings, three keys and the usual mistake.
const props = defineProps({
  name: { type: String, required: true },
  guide: { type: Object, required: true },
})
const emit = defineEmits(['close'])
const closeButton = ref(null)
const onKey = (event) => { if (event.key === 'Escape') emit('close') }
onMounted(async () => {
  document.addEventListener('keydown', onKey)
  await nextTick()
  closeButton.value?.focus()
})
onBeforeUnmount(() => document.removeEventListener('keydown', onKey))
</script>

<template>
  <div class="exercise-guide-backdrop" @click.self="emit('close')">
    <section class="exercise-guide" role="dialog" aria-modal="true" :aria-label="`Cómo se hace: ${props.name}`">
      <header>
        <h3>{{ props.name }}</h3>
        <button ref="closeButton" type="button" class="link-button" @click="emit('close')">Cerrar</button>
      </header>
      <div class="exercise-guide-frames">
        <ExerciseFigure :pose="props.guide.start" label="Inicio" />
        <ExerciseFigure :pose="props.guide.end" label="Final" />
      </div>
      <h4>Claves</h4>
      <ol class="exercise-guide-keys">
        <li v-for="key in props.guide.keys" :key="key">{{ key }}</li>
      </ol>
      <p class="exercise-guide-mistake"><strong>Evita:</strong> {{ props.guide.mistake }}</p>
      <p class="exercise-guide-note">Si algo molesta, para y anótalo al registrar la sesión.</p>
    </section>
  </div>
</template>
