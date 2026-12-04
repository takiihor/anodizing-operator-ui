<script setup lang="ts">
/** The AGV seen from above, matching the marker on the line map: body, drive wheels and a front arrow. */
withDefaults(defineProps<{
  /** Print "AGV" on the body (for larger sizes). */
  label?: boolean
  tone?: 'default' | 'moving' | 'unconfirmed' | 'light'
}>(), { label: false, tone: 'default' })
</script>

<template>
  <svg class="agv-mark" :class="`tone-${tone}`" viewBox="0 0 48 30" aria-hidden="true" focusable="false">
    <g class="agv-mark-wheels">
      <rect x="9" y="0" width="9" height="4.5" rx="1.5" /><rect x="30" y="0" width="9" height="4.5" rx="1.5" />
      <rect x="9" y="25.5" width="9" height="4.5" rx="1.5" /><rect x="30" y="25.5" width="9" height="4.5" rx="1.5" />
    </g>
    <rect class="agv-mark-body" x="1.5" y="3" width="45" height="24" rx="6" />
    <path class="agv-mark-front" d="M39.5 10.5 45 15l-5.5 4.5z" />
    <text v-if="label" class="agv-mark-text" x="21.5" y="19.2" text-anchor="middle">AGV</text>
  </svg>
</template>
