<script setup>
import { computed } from 'vue'
import { VIEW, layout } from './exerciseFigure.js'

// One frame (start or end) of an exercise, drawn as a side-view line figure.
const props = defineProps({
  pose: { type: Object, required: true },
  label: { type: String, default: '' },
})
const body = computed(() => layout(props.pose))
const line = (a, b) => ({ x1: a[0], y1: a[1], x2: b[0], y2: b[1] })
const behind = computed(() => body.value.props.filter((p) => ['box', 'bench', 'seat', 'cable', 'rope'].includes(p.type)))
const front = computed(() => body.value.props.filter((p) => !['box', 'bench', 'seat', 'cable', 'rope'].includes(p.type)))
function limbs(side) {
  const s = body.value[side]
  const root = side === 'far' ? body.value.farRoot : body.value
  return [line(root.shoulder, s.elbow), line(s.elbow, s.hand), line(root.hip, s.knee), line(s.knee, s.ankle),
    line(s.ankle, s.toe)]
}
function sledLine(p) {
  const a = (p.angle ?? 0) * Math.PI / 180
  const dx = Math.cos(a) * 16
  const dy = Math.sin(a) * 16
  return { x1: p.at[0] - dx, y1: p.at[1] - dy, x2: p.at[0] + dx, y2: p.at[1] + dy }
}
</script>

<template>
  <figure class="exercise-figure">
    <svg :viewBox="`0 0 ${VIEW.w} ${VIEW.h}`" role="img" :aria-label="label">
      <line class="ef-ground" x1="8" :y1="VIEW.ground" :x2="VIEW.w - 8" :y2="VIEW.ground" />
      <ellipse v-if="body.air" class="ef-shadow" :cx="body.hip[0]" :cy="VIEW.ground + 1" rx="18" ry="3" />
      <template v-for="(p, i) in behind" :key="`b${i}`">
        <rect v-if="p.type === 'box' || p.type === 'bench' || p.type === 'seat'" class="ef-prop" :x="p.x" :y="p.y"
              :width="p.w" :height="Math.max(2, VIEW.ground - p.y)" rx="3" />
        <g v-else-if="p.type === 'cable'">
          <line class="ef-cable" v-bind="line(p.from, p.to)" />
          <circle class="ef-equip" :cx="p.to[0]" :cy="p.to[1]" r="4" />
        </g>
        <path v-else-if="p.type === 'rope'" class="ef-band"
              :d="`M ${body.near.hand[0]} ${body.near.hand[1]} Q ${body.near.hand[0] + 34} ${VIEW.ground + 22} ${body.near.hand[0] - 6} ${VIEW.ground + 2}`" />
      </template>
      <g class="ef-far">
        <line v-for="(l, i) in limbs('far')" :key="`f${i}`" v-bind="l" />
      </g>
      <g class="ef-near">
        <line v-bind="line(body.hip, body.shoulder)" />
        <line v-bind="line(body.shoulder, body.neck)" />
        <line v-for="(l, i) in limbs('near')" :key="`n${i}`" v-bind="l" />
        <circle class="ef-head" :cx="body.head[0]" :cy="body.head[1]" :r="body.headRadius" />
      </g>
      <template v-for="(p, i) in front" :key="`p${i}`">
        <g v-if="p.type === 'dumbbell'" class="ef-equip-group" :transform="p.vertical ? `rotate(90 ${p.at[0]} ${p.at[1]})` : undefined">
          <line class="ef-bar" :x1="p.at[0] - 9" :y1="p.at[1]" :x2="p.at[0] + 9" :y2="p.at[1]" />
          <rect class="ef-equip" :x="p.at[0] - 12" :y="p.at[1] - 5" width="5" height="10" rx="1.5" />
          <rect class="ef-equip" :x="p.at[0] + 7" :y="p.at[1] - 5" width="5" height="10" rx="1.5" />
        </g>
        <circle v-else-if="p.type === 'barbell'" class="ef-equip ef-plate" :cx="p.at[0]" :cy="p.at[1]" r="12" />
        <g v-else-if="p.type === 'kettlebell'">
          <circle class="ef-equip" :cx="p.at[0] + (p.dx ?? 0)" :cy="p.at[1] + 9" r="7" />
          <line class="ef-bar" :x1="p.at[0] + (p.dx ?? 0)" :y1="p.at[1]" :x2="p.at[0] + (p.dx ?? 0)" :y2="p.at[1] + 3" />
        </g>
        <line v-else-if="p.type === 'band'" class="ef-band" v-bind="line(p.from, p.to)" />
        <ellipse v-else-if="p.type === 'loop'" class="ef-band ef-loop" :cx="p.at[0]" :cy="p.at[1]" rx="7" ry="3.5" />
        <line v-else-if="p.type === 'sled'" class="ef-bar ef-sled" v-bind="sledLine(p)" />
        <line v-else-if="p.type === 'bar'" class="ef-bar" :x1="p.at[0] - 14" :y1="p.at[1]" :x2="p.at[0] + 14" :y2="p.at[1]" />
      </template>
    </svg>
    <figcaption v-if="label">{{ label }}</figcaption>
  </figure>
</template>
