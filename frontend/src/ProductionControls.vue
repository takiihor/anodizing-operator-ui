<script setup lang="ts">
import { computed } from 'vue'
import type { Command, LineStatus, ManualProductionAction } from './types'

const props = defineProps<{
  status: LineStatus
  tank?: number
  connected: boolean
  disabled: boolean
  stopDisabled: boolean
}>()
const emit = defineEmits<{ command: [command: Command]; stop: [] }>()
const ACTION_LABELS = {
  'locate-pick': 'Locate pick target', 'locate-place': 'Locate place target', pick: 'Pick', place: 'Place',
  start: 'Start production',
} as const
const manualActions: ManualProductionAction[] = ['locate-pick', 'locate-place', 'pick', 'place']
const actions = computed(() => props.tank === undefined ? ['start' as const] : manualActions)
const production = computed(() => props.status.production)
const robot = computed(() => props.connected && production.value?.fresh ? production.value.robot : null)
const operation = computed(() => production.value?.operation)

function reason(action: ManualProductionAction | 'start') {
  if (!props.connected) return 'Line service offline.'
  const state = production.value
  if (!state) return 'Production controls require the IPC production profile.'
  if (state.actions[action]) return state.actions[action]
  const stations = props.status.agvTankStations
  if (action === 'start') {
    if (props.status.recipe.kind === 'dry-run') return 'Select a process recipe.'
    const unmapped = props.status.recipe.steps.find(step => stations?.[step.tank] == null)
    if (unmapped) return `Tank #${unmapped.tank} has no IPC station mapping.`
  } else if (props.tank === undefined || stations?.[props.tank] == null || stations[props.tank] !== state.station) {
    return 'Select the tank where the IPC confirms the AGV is stopped.'
  }
  return null
}

function submit(operation: ManualProductionAction | 'start') {
  const revision = production.value?.revision
  if (!revision || props.disabled || reason(operation)) return
  const context = operation === 'start' ? `${props.status.recipe.name}, revision ${props.status.recipe.revision}` : `Tank #${props.tank}`
  if (!window.confirm(`${ACTION_LABELS[operation]} · ${context}? The IPC will check on-site approval before execution.`)) return
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  const requestId = `op-${Array.from(bytes, value => value.toString(16).padStart(2, '0')).join('')}`
  if (operation === 'start') {
    emit('command', { action: 'production', operation, revision, requestId,
      recipeId: props.status.recipe.id, recipeRevision: props.status.recipe.revision })
  } else if (props.tank !== undefined) {
    emit('command', { action: 'production', operation, revision, requestId, tank: props.tank })
  }
}
</script>

<template>
  <section class="tank-controls production-controls" :aria-label="tank === undefined ? 'Production run' : 'Robot operations'">
    <h3>{{ tank === undefined ? 'Production run' : 'Robot operations' }}</h3>
    <dl v-if="tank !== undefined || production" class="production-feedback">
      <div><dt>UR10e RTDE</dt><dd>{{ robot?.connected === true ? robot.state ?? 'Connected' : robot?.connected === false ? 'Disconnected' : 'Unavailable' }}</dd></div>
      <div><dt>Robot fault</dt><dd>{{ robot?.fault ?? 'Unavailable' }}</dd></div>
      <div><dt>Gripper / bar</dt><dd>{{ robot?.gripper ?? 'Unknown' }} / {{ robot?.bar ?? 'Unknown' }}</dd></div>
      <div><dt>Travel pose</dt><dd>{{ robot?.travelPose === true ? 'Verified' : robot?.travelPose === false ? 'Unverified' : 'Unknown' }}</dd></div>
    </dl>
    <div v-if="operation" class="production-operation" role="status">
      <strong>{{ operation.recipe_name ?? operation.type?.replaceAll('_', ' ') ?? 'IPC operation' }}</strong>
      · {{ operation.state.replaceAll('_', ' ') }}<span v-if="!connected || !production?.fresh"> · Last report</span>
      <p v-if="operation.job_id || operation.request_id">{{ operation.job_id ?? operation.request_id }}</p>
      <p v-if="operation.station !== null || operation.step !== null || operation.phase">
        <span v-if="operation.station !== null">Station #{{ operation.station }} </span>
        <span v-if="operation.step !== null">Step {{ operation.step }}<template v-if="operation.total_steps !== null"> of {{ operation.total_steps }}</template> </span>
        <span v-if="operation.phase">{{ operation.phase }}</span>
      </p>
      <p v-if="operation.cycle">PLC cycle {{ operation.cycle }}</p>
      <p v-if="operation.reason">{{ operation.reason }}</p>
    </div>
    <div class="production-actions">
      <button v-for="action in actions" :key="action" type="button" class="button secondary"
        :disabled="disabled || !!reason(action)" @click="submit(action)">{{ ACTION_LABELS[action] }}</button>
      <button v-if="production" type="button" class="button danger" :disabled="stopDisabled"
        @click="emit('stop')">{{ !production.supported ? 'IPC Stop' : tank === undefined ? 'Stop production' : 'Stop robot job' }}</button>
    </div>
    <ul v-if="actions.some(action => reason(action))" class="production-blockers hint">
      <li v-for="message in [...new Set(actions.map(reason).filter(Boolean))]" :key="message!">{{ message }}</li>
    </ul>
  </section>
</template>
