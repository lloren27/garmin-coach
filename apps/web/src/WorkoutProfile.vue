<script setup>
import { computed, ref } from 'vue'

const props = defineProps({
  profile: { type: Array, default: () => [] },
  totalS: { type: Number, default: 0 },
  ftp: { type: Number, default: null },
  ftpSource: { type: String, default: '' },
})

const WIDTH = 320
const HEIGHT = 72
const MAX = 1.3
const zoneLabels = { z1: 'Z1 recuperación', z2: 'Z2 resistencia', z3: 'Z3 tempo', z4: 'Z4 umbral', z5: 'Z5 VO2máx', z6: 'Z6 anaeróbico', free: 'Libre (a tope)' }
const hovered = ref(null)

function minutes(seconds) {
  const m = Math.round(seconds / 60)
  if (seconds < 60) return `${seconds} s`
  return m >= 60 ? `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, '0')}` : `${m} min`
}

function power(fraction) {
  return props.ftp ? `${Math.round(fraction * props.ftp)} W` : `${Math.round(fraction * 100)} % FTP`
}

function target(step) {
  if (step.zone === 'free') return 'a tope'
  const low = Math.min(step.low, step.high)
  const high = Math.max(step.low, step.high)
  return Math.abs(high - low) < 0.005 ? power(low) : `${power(step.low)} → ${power(step.high)}`
}

const bars = computed(() => {
  const total = props.totalS || props.profile.reduce((sum, step) => sum + step.duration_s, 0) || 1
  return props.profile.map((step, index) => {
    const x = (step.start_s / total) * WIDTH
    const width = Math.max(0.8, (step.duration_s / total) * WIDTH)
    const y = (value) => HEIGHT - Math.min(value, MAX) / MAX * HEIGHT
    const low = step.zone === 'free' ? 1 : step.low
    const high = step.zone === 'free' ? 1 : step.high
    // ramps (warm-up, cool-down) are drawn as trapezoids
    const points = `${x},${HEIGHT} ${x},${y(low)} ${x + width},${y(high)} ${x + width},${HEIGHT}`
    return { index, points, zone: step.zone, label: step.label, text: `${step.label || zoneLabels[step.zone]} · ${minutes(step.duration_s)} · ${target(step)}` }
  })
})

const ftpLine = HEIGHT - 1 / MAX * HEIGHT
const summary = computed(() => {
  const intervals = props.profile.filter(step => step.kind === 'interval' || step.kind === 'freeride')
  return `Perfil del entreno: ${minutes(props.totalS)} en total${intervals.length ? `, ${intervals.length} bloques de intensidad` : ''}.`
})
</script>

<template>
  <figure class="workout-profile">
    <svg :viewBox="`0 0 ${WIDTH} ${HEIGHT}`" preserveAspectRatio="none" role="img" :aria-label="summary" @mouseleave="hovered = null">
      <defs>
        <pattern id="workout-free" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
          <rect width="5" height="5" class="workout-free-bg" />
          <line x1="0" y1="0" x2="0" y2="5" class="workout-free-line" />
        </pattern>
      </defs>
      <line x1="0" :y1="ftpLine" :x2="WIDTH" :y2="ftpLine" class="workout-ftp-line" />
      <polygon v-for="bar in bars" :key="bar.index" :points="bar.points" class="workout-bar" :data-zone="bar.zone"
        :data-active="hovered === bar.index" @mouseenter="hovered = bar.index" @focus="hovered = bar.index" tabindex="-1">
        <title>{{ bar.text }}</title>
      </polygon>
    </svg>
    <figcaption>
      <span v-if="hovered !== null" class="workout-hover" aria-live="polite">{{ bars[hovered]?.text }}</span>
      <span v-else class="workout-axis"><span>0</span><span>FTP {{ ftp ? `${ftp} W` : '100 %' }}<template v-if="ftpSource"> ({{ ftpSource }})</template> - - -</span><span>{{ minutes(totalS) }}</span></span>
    </figcaption>
  </figure>
</template>
