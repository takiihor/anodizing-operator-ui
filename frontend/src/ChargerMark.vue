<script setup lang="ts">
/** Charging station 1 as drawn on the line map: a bolt tile that turns green while the AGV charges. */
defineProps<{ active?: boolean }>()
</script>

<template>
  <svg class="charger-mark" :class="{ 'is-active': active }" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
    <rect class="charger-mark-tile" x="1" y="1" width="22" height="22" rx="5.5" />
    <path class="charger-mark-bolt" transform="translate(3.6 3.4) scale(.7)" d="M13.5 2 4.5 13.5h6.5L10 22l9.5-12h-6.6z" />
  </svg>
</template>
