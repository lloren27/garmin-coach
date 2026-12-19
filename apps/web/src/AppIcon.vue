<script setup>
// Iconos propios de trAIner: trazo redondeado de 1.8 px sobre rejilla de 24 px,
// con un detalle relleno (opacidad .35) que les da el acento de la marca.
defineProps({
  name: { type: String, required: true },
  size: { type: [Number, String], default: 18 },
})
</script>

<template>
  <svg class="app-icon" :width="size" :height="size" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">
    <template v-if="name === 'cycling'">
      <circle cx="5.5" cy="16.5" r="3.6" />
      <circle cx="18.5" cy="16.5" r="3.6" />
      <circle cx="18.5" cy="16.5" r="1" fill="currentColor" stroke="none" opacity=".35" />
      <circle cx="5.5" cy="16.5" r="1" fill="currentColor" stroke="none" opacity=".35" />
      <path d="M5.5 16.5 9.6 9h6.2l2.7 7.5M9.6 9l3.4 7.5 2.8-7.5M8.4 6.5h3M15.8 9l-.9-3.2h2.3" />
    </template>
    <template v-else-if="name === 'running'">
      <circle cx="15.2" cy="4.4" r="1.9" fill="currentColor" fill-opacity=".35" />
      <path d="m8.4 21 2.7-5.4 3.3 2.3V22M11.1 15.6l1.6-6.1-3.8 1.4-1.9 3.2M12.7 9.5l2.9 3.1 3.6.8" />
      <path d="M3 9.5h3M2 13h2.6" opacity=".55" />
    </template>
    <template v-else-if="name === 'swimming'">
      <circle cx="16.8" cy="6.4" r="1.9" fill="currentColor" fill-opacity=".35" />
      <path d="m6.2 12.6 4.4-3.8 3.4 3.4M13 7.4l-2.4 1.4" />
      <path d="M2.5 16.4c1.6 0 1.6-1.2 3.2-1.2s1.6 1.2 3.2 1.2 1.6-1.2 3.2-1.2 1.6 1.2 3.2 1.2 1.6-1.2 3.2-1.2 1.6 1.2 3 1.2" />
      <path d="M2.5 20.2c1.6 0 1.6-1.2 3.2-1.2s1.6 1.2 3.2 1.2 1.6-1.2 3.2-1.2 1.6 1.2 3.2 1.2 1.6-1.2 3.2-1.2 1.6 1.2 3 1.2" opacity=".55" />
    </template>
    <template v-else-if="name === 'strength'">
      <path d="M8 12h8" />
      <rect x="4.6" y="7.2" width="3.4" height="9.6" rx="1.2" fill="currentColor" fill-opacity=".35" />
      <rect x="16" y="7.2" width="3.4" height="9.6" rx="1.2" fill="currentColor" fill-opacity=".35" />
      <path d="M2.4 9.6v4.8M21.6 9.6v4.8" />
    </template>
    <template v-else-if="name === 'recovery'">
      <path d="M12 20.4s-7.6-4.3-7.6-10A4.3 4.3 0 0 1 12 7.6a4.3 4.3 0 0 1 7.6 2.8c0 5.7-7.6 10-7.6 10Z" fill="currentColor" fill-opacity=".18" />
      <path d="M6.8 12.6h2.6l1.4-2.4 2.2 4.6 1.4-2.2h2.8" />
    </template>
    <template v-else-if="name === 'rest'">
      <path d="M19.4 14.6A8 8 0 0 1 9.4 4.6a8 8 0 1 0 10 10Z" fill="currentColor" fill-opacity=".25" />
      <path d="M15 4.5h3.2L15 8h3.2" />
    </template>
    <template v-else-if="name === 'plus'">
      <path d="M12 5.5v13M5.5 12h13" />
    </template>
    <template v-else-if="name === 'search'">
      <circle cx="10.6" cy="10.6" r="6.2" fill="currentColor" fill-opacity=".14" />
      <path d="m15.2 15.2 4.8 4.8M8 9a3 3 0 0 1 2.6-1.5" />
    </template>
    <template v-else-if="name === 'clock'">
      <circle cx="12" cy="13" r="7.6" />
      <path d="M12 9v4l2.6 1.8M9.8 2.8h4.4" />
    </template>
    <template v-else-if="name === 'bolt'">
      <path d="M13.2 2.8 5.6 13.4h5.6l-1.2 7.8 7.6-10.6h-5.6l1.2-7.8Z" fill="currentColor" fill-opacity=".25" />
    </template>
    <template v-else-if="name === 'gauge'">
      <path d="M4.2 17.4a8.6 8.6 0 1 1 15.6 0" />
      <path d="m12 14.2 3.6-4.6" />
      <circle cx="12" cy="14.4" r="1.6" fill="currentColor" fill-opacity=".35" />
    </template>
    <template v-else-if="name === 'trainer'">
      <circle cx="15.5" cy="12" r="4.4" />
      <circle cx="15.5" cy="12" r="1.2" fill="currentColor" stroke="none" opacity=".35" />
      <path d="M4 20.5h16M8 20.5 11.5 14M19 20.5l-2.2-4.4M4.5 8.5h4l3 3.5" />
    </template>
    <template v-else-if="name === 'download'">
      <path d="M12 3.8v11M7.6 10.6 12 15l4.4-4.4" />
      <path d="M4.5 16.5v1.8a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-1.8" />
      <rect x="9.5" y="17.6" width="5" height="1.2" rx=".6" fill="currentColor" stroke="none" opacity=".35" />
    </template>
    <template v-else-if="name === 'route'">
      <circle cx="6" cy="18" r="2.2" fill="currentColor" fill-opacity=".35" />
      <path d="M8.2 18H15a3 3 0 0 0 0-6H9a3 3 0 0 1 0-6h7.6" />
      <path d="m15.4 3.6 2.4 2.4-2.4 2.4" />
    </template>
    <template v-else-if="name === 'calendar'">
      <rect x="3.6" y="5" width="16.8" height="15.4" rx="3" />
      <path d="M3.6 10h16.8M8.2 3v3.6M15.8 3v3.6" />
      <rect x="7.4" y="13" width="3.2" height="3.2" rx=".8" fill="currentColor" stroke="none" opacity=".45" />
    </template>
    <template v-else-if="name === 'check'">
      <path d="m5.4 12.6 4.2 4.2 9-9.6" />
    </template>
    <template v-else-if="name === 'link'">
      <path d="M10.2 13.8a3.8 3.8 0 0 0 5.4 0l3-3a3.8 3.8 0 0 0-5.4-5.4l-1 1" />
      <path d="M13.8 10.2a3.8 3.8 0 0 0-5.4 0l-3 3a3.8 3.8 0 0 0 5.4 5.4l1-1" />
    </template>
    <template v-else-if="name === 'chevron'">
      <path d="m9 5.6 6.4 6.4L9 18.4" />
    </template>
    <template v-else-if="name === 'user'">
      <circle cx="12" cy="8.4" r="3.8" fill="currentColor" fill-opacity=".3" />
      <path d="M4.6 20.2a7.4 7.4 0 0 1 14.8 0" />
    </template>
    <template v-else-if="name === 'upload'">
      <path d="M12 15.4V4.6M7.8 8.6 12 4.4l4.2 4.2" />
      <path d="M4.4 14.6v2.8a2.6 2.6 0 0 0 2.6 2.6h10a2.6 2.6 0 0 0 2.6-2.6v-2.8" />
    </template>
    <template v-else-if="name === 'file'">
      <path d="M13.6 3.4H7.2a2.2 2.2 0 0 0-2.2 2.2v12.8a2.2 2.2 0 0 0 2.2 2.2h9.6a2.2 2.2 0 0 0 2.2-2.2V8.8Z" />
      <path d="M13.6 3.4v5.4H19" fill="currentColor" fill-opacity=".3" />
      <path d="M8.6 13.4h2l1.2-2.2 1.6 4.2 1.2-2h1.6" />
    </template>
    <template v-else-if="name === 'plug'">
      <path d="M8.6 3.6v4.2M15.4 3.6v4.2" />
      <path d="M6 7.8h12v3.4a6 6 0 0 1-12 0Z" fill="currentColor" fill-opacity=".22" />
      <path d="M12 17.2v3.4" />
    </template>
    <template v-else-if="name === 'heart'">
      <path d="M12 20.2s-7.8-4.4-7.8-10.2A4.4 4.4 0 0 1 12 7.4 4.4 4.4 0 0 1 19.8 10c0 5.8-7.8 10.2-7.8 10.2Z" fill="currentColor" fill-opacity=".22" />
    </template>
    <template v-else-if="name === 'chat'">
      <path d="M4.2 11.2c0-4 3.5-7 7.8-7s7.8 3 7.8 7-3.5 7-7.8 7c-1 0-2-.2-2.9-.5L4.6 19.6l1.2-3.6a6.6 6.6 0 0 1-1.6-4.8Z" fill="currentColor" fill-opacity=".18" />
      <path d="M8.6 11.2h.01M12 11.2h.01M15.4 11.2h.01" stroke-width="2.4" />
    </template>
    <template v-else-if="name === 'flag'">
      <path d="M5.6 21V4" />
      <path d="M5.6 4.6c4.6-2 7.2 2 12.8 0v8.6c-5.6 2-8.2-2-12.8 0Z" fill="currentColor" fill-opacity=".25" />
    </template>
    <template v-else-if="name === 'technique'">
      <circle cx="12" cy="12" r="8.4" fill="currentColor" fill-opacity=".14" />
      <circle cx="12" cy="7.6" r="1.4" fill="currentColor" stroke="none" />
      <path d="M12 10.6v6.2M9.6 13.2l2.4-1.6 2.4 1.6" />
    </template>
    <template v-else>
      <circle cx="12" cy="12" r="7.6" />
      <path d="m9.4 14.6 1.6-4.8 4.8-1.6-1.6 4.8-4.8 1.6Z" fill="currentColor" fill-opacity=".3" />
    </template>
  </svg>
</template>
