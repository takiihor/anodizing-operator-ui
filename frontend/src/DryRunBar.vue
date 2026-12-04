<script setup lang="ts">
import { computed } from 'vue'
import { nextDryRunIndex, selectedDryRun, visitLabel } from './agvTravel'
import RecipePicker from './RecipePicker.vue'
import type { Command, DryRunRecipe, LineStatus } from './types'

const props = defineProps<{
  status: LineStatus
  recipe: DryRunRecipe
  connected: boolean
  disabled: boolean
  stopDisabled: boolean
  command: (action: Command) => Promise<boolean>
}>()
defineEmits<{ select: [id: number]; stop: [] }>()

const run = computed(() => selectedDryRun(props.status))
const running = computed(() => run.value?.state === 'running')
const stop = computed(() => props.recipe.steps[run.value?.step ?? 0])
const waiting = computed(() => run.value?.waitRemainingSeconds ?? null)
const next = computed(() => run.value && nextDryRunIndex(props.recipe, run.value))
const passCount = computed(() => `${props.recipe.repeatCount} ${props.recipe.repeatCount === 1 ? 'pass' : 'passes'}`)
const missing = computed(() => {
  const mapped = props.status.stationVisit?.tanks ?? []
  return [...new Set(props.recipe.steps.map(stop => stop.tank).filter(tank => !mapped.includes(tank)))]
})
const blocked = computed(() => {
  if (!props.status.stationVisit) return 'Use a supervised AGV console to start this dry run.'
  if (missing.value.length) return `IPC station mapping required for ${missing.value.map(tank => `#${tank}`).join(', ')}.`
  if (props.status.stationVisit.job?.state === 'unknown' && run.value?.state !== 'unknown') {
    return 'Review the previous IPC outcome before starting another move.'
  }
  if (props.status.agv.moving) return 'Wait for the AGV to stop at a station.'
  return ''
})
const canStart = computed(() => !props.disabled && !blocked.value && !running.value && run.value?.state !== 'unknown')
const label = computed(() => {
  if (!props.connected) return 'Disconnected'
  const progress = run.value
  if (progress?.state === 'running') {
    if (waiting.value !== null) return 'Waiting at tank'
    return progress.job ? visitLabel(progress.job.state, false) : 'Requesting IPC control'
  }
  if (progress?.state === 'complete') return 'Complete'
  if (progress?.state === 'unknown') return 'Outcome unconfirmed'
  if (progress?.state === 'stopped') return 'Stopped'
  if (progress?.state === 'refused') return 'Refused'
  if (progress?.state === 'failed') return 'Failed'
  return blocked.value ? 'Unavailable' : 'Ready'
})
const tone = computed(() => {
  if (!props.connected) return 'caution'
  if (running.value) return 'running'
  if (run.value?.state === 'complete') return 'done'
  if (blocked.value || run.value?.state === 'stopped') return 'caution'
  return run.value ? 'alert' : 'ready'
})

function progressClass(index: number) {
  const progress = run.value
  if (!progress) return ''
  if (progress.state === 'complete') return 'is-done'
  if (index === progress.step) return running.value ? 'is-current' : 'is-halted'
  if (index === next.value) return 'is-next'
  return index < progress.step ? 'is-done' : ''
}

function start() {
  if (!canStart.value) return
  if (!window.confirm(`Start “${props.recipe.name}” on the physical AGV for ${passCount.value}? Confirm the route is clear and Arm on site when prompted.`)) return
  void props.command({ action: 'dry-run', recipeId: props.recipe.id, revision: props.recipe.revision, confirmed: true })
}
</script>

<template>
  <section class="panel run-bar" :class="`tone-${tone}`" aria-labelledby="dry-run-title">
    <div class="run-row">
      <RecipePicker :selected="recipe.id" :recipes="status.recipes" :disabled="disabled" :command="command">
        {{ recipe.steps.length }} {{ recipe.steps.length === 1 ? 'stop' : 'stops' }} · {{ passCount }}
      </RecipePicker>
      <div class="run-state">
        <h2 id="dry-run-title" class="eyebrow">AGV dry run</h2>
        <div role="status">
          <p class="run-headline"><span class="run-status" :class="`tone-${tone}`"><i aria-hidden="true"></i>{{ label }}</span></p>
          <p id="dry-run-progress" class="run-description">
            <template v-if="!connected">Reconnecting to dry run status.</template>
            <template v-else-if="run?.state === 'running'">
              <strong>Pass {{ run.passNumber }} of {{ recipe.repeatCount }} · Stop {{ run.step + 1 }} of {{ recipe.steps.length }}</strong>
              <span> · Tank #{{ stop?.tank }}</span>
              <span v-if="waiting !== null"> · {{ waiting }} s remaining</span>
              <span v-else-if="run.job?.arm"> · Arm for {{ run.job.arm.owner }} at the IPC within {{ run.job.arm.remainingSeconds }} s.</span>
              <span v-else-if="run.job?.message"> · {{ run.job.message }}</span>
            </template>
            <template v-else-if="run?.state === 'complete'">{{ passCount }} finished.<template v-if="run.job?.message"> {{ run.job.message }}</template></template>
            <template v-else-if="run?.job?.message">{{ run.job.message }}</template>
            <template v-else-if="run">Dry run ended at stop {{ run.step + 1 }} of pass {{ run.passNumber }}.</template>
            <template v-else>{{ blocked || 'Requires on-site IPC Arm. Each wait starts after the AGV is confirmed stopped.' }}</template>
          </p>
          <p v-if="connected && run && !running && blocked" class="run-description">{{ blocked }}</p>
        </div>
      </div>
      <div v-if="status.stationVisit" class="run-actions" role="group" aria-label="Dry run actions">
        <button type="button" class="button primary large" :disabled="!canStart" aria-describedby="dry-run-progress" @click="start">
          <span class="play-mark" aria-hidden="true"></span>Start dry run
        </button>
        <button type="button" class="button danger large" :disabled="!running || stopDisabled" @click="$emit('stop')">
          <span class="stop-mark" aria-hidden="true"></span>Stop dry run
        </button>
      </div>
    </div>
    <ol class="progress" aria-label="Dry run tank sequence">
      <li v-for="(item, index) in recipe.steps" :key="index" :class="progressClass(index)">
        <button type="button" :aria-current="running && run?.step === index ? 'step' : undefined"
          :aria-label="`Stop ${index + 1}, tank #${item.tank}, wait ${item.waitSeconds} seconds`" @click="$emit('select', item.tank)">
          <span class="progress-step">{{ index + 1 }}</span>
          <span class="progress-tank">#{{ item.tank }}</span>
          <span class="progress-step">{{ item.waitSeconds }} s wait</span>
        </button>
      </li>
    </ol>
  </section>
</template>
