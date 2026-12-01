<script setup lang="ts">
import { computed } from 'vue'
import AgvMark from './AgvMark.vue'
import ChargerMark from './ChargerMark.vue'
import { CHARGER, CHARGER_NAME, CHARGING_STATION, placeName, visitLabel } from './agvTravel'
import type { Command, LineStatus } from './types'

const props = defineProps<{
  status: LineStatus
  connected: boolean
  disabled: boolean
  /** The AGV is confirmed at the dock. */
  occupied: boolean
  locationKnown: boolean
  /** Battery percentage from live AGV feedback, when reported. */
  battery?: number | null
  readOnlyPreview?: boolean
  showControls?: boolean
}>()
const emit = defineEmits<{ command: [command: Command] }>()

const manual = computed(() => props.status.mode === 'manual')
// The simulator drives its own AGV here; a live console requests a supervised IPC visit to Station 1.
const canMoveHere = computed(() => props.status.simulation && props.status.agvSource !== 'ipc-gateway'
  && !props.status.mockStationVisit && !props.status.stationVisit)
const liveVisit = computed(() => props.status.stationVisit)
const liveJob = computed(() => liveVisit.value?.job)
const chargerJob = computed(() => liveJob.value?.tank === CHARGER ? liveJob.value : null)
const liveMapped = computed(() => !!liveVisit.value?.tanks.includes(CHARGER))
const canRequestVisit = computed(() => !props.disabled && !props.occupied && !props.status.agv.moving && liveMapped.value
  && !liveVisit.value?.busy && liveJob.value?.state !== 'unknown')
const arriving = computed(() => props.connected && (props.status.agv.destination === CHARGER
  || (!!chargerJob.value && ['accepted', 'running'].includes(chargerJob.value.state))))

function requestVisit() {
  if (!canRequestVisit.value) return
  if (!window.confirm(`Request a supervised visit to ${CHARGER_NAME}? The IPC will wait for an operator to confirm and Arm on site.`)) return
  emit('command', { action: 'station-visit', tank: CHARGER, confirmed: true })
}
const dockState = computed(() => props.status.agvSource === 'ipc-gateway' ? 'Docked' : 'Charging')
const state = computed(() => {
  if (props.occupied) return dockState.value
  if (arriving.value) return 'AGV arriving'
  return props.locationKnown ? 'Vacant' : 'Unknown'
})
const agvPlace = computed(() => {
  if (props.occupied) return 'Here'
  const { station, destination, moving, stationConfirmed } = props.status.agv
  if (!props.connected) return 'Unknown'
  if (moving && destination !== null) return `To ${placeName(destination)}`
  if (station === null) return 'Unknown'
  return stationConfirmed ? placeName(station) : `Last seen at ${placeName(station)}`
})
</script>

<template>
  <section class="panel tank-panel charger-panel" :class="{ 'is-charging': occupied }" aria-labelledby="charger-title">
    <div class="tank-heading">
      <p class="eyebrow">Charging station · IPC Station #{{ CHARGING_STATION }}</p>
      <h2 id="charger-title" class="heading-mark"><ChargerMark :active="occupied" />{{ CHARGER_NAME }}</h2>
      <div class="tank-chips">
        <span v-if="occupied" class="chip chip-ok"><ChargerMark active />{{ dockState === 'Docked' ? 'AGV docked' : 'AGV charging' }}</span>
        <span v-else-if="arriving" class="chip chip-info"><AgvMark tone="moving" />AGV on the way</span>
        <span v-else class="chip">{{ state }}</span>
      </div>
    </div>

    <div class="tank-content">
      <div class="readings">
        <div>
          <span>Status</span>
          <strong class="charger-reading" :class="{ 'is-charging': occupied }">
            <svg v-if="occupied" viewBox="0 0 24 24" aria-hidden="true"><path d="M13.5 2 4.5 13.5h6.5L10 22l9.5-12h-6.6z" /></svg>{{ state }}
          </strong>
        </div>
        <div v-if="battery != null">
          <span>AGV battery</span>
          <strong>{{ battery }}<small> %</small></strong>
        </div>
        <div v-else>
          <span>AGV position</span>
          <strong class="charger-reading">{{ agvPlace }}</strong>
        </div>
      </div>

      <section v-if="showControls" class="tank-controls" aria-labelledby="charger-move-title">
        <div class="settings-heading">
          <h3 id="charger-move-title">Go to charging station</h3>
          <span v-if="canMoveHere" class="plc-mode">Simulation</span>
          <span v-else-if="liveMapped" class="plc-mode">IPC Station #{{ CHARGING_STATION }}</span>
        </div>
        <template v-if="canMoveHere">
          <button
            type="button"
            class="button secondary full large"
            :disabled="disabled || !manual || occupied"
            @click="$emit('command', { action: 'move', tank: CHARGER })"
          >{{ occupied ? 'AGV is at the charging station' : 'Move AGV to charging station' }}</button>
          <p v-if="!manual" class="hint">Switch the line to Manual to move the AGV.</p>
          <p v-else-if="!occupied" class="hint">The AGV reverses down the line and parks at the dock beyond tank #1.</p>
        </template>
        <template v-else-if="liveVisit">
          <button type="button" class="button secondary full large" :disabled="!canRequestVisit" @click="requestVisit">
            {{ occupied ? 'AGV is at the charging station' : 'Move AGV to charging station' }}
          </button>
          <p v-if="readOnlyPreview" class="hint">Request moves from the console on the Operator PC.</p>
          <p v-else-if="!liveMapped" class="hint">This console's IPC map does not include the charger.</p>
          <p v-else-if="liveVisit.busy && !chargerJob" class="hint">Wait for the current station visit to finish.</p>
          <p v-else-if="status.agv.moving && !chargerJob" class="hint">Wait for the AGV to stop at a station.</p>
          <p v-else-if="canRequestVisit" class="hint">An operator on site must approve the move before the AGV starts.</p>
          <p v-if="chargerJob" class="hint" role="status">
            <strong>{{ visitLabel(chargerJob.state, false) }}</strong>
            <template v-if="chargerJob.message"> · {{ chargerJob.message }}</template>
            <template v-else-if="chargerJob.state === 'waiting_for_arm' && chargerJob.arm"> · Approve for {{ chargerJob.arm.owner }}.</template>
          </p>
          <dl v-if="chargerJob" class="status-list">
            <div v-if="chargerJob.state === 'waiting_for_arm' && chargerJob.arm">
              <dt>Time left to approve the move</dt><dd>{{ chargerJob.arm.remainingSeconds }} s</dd>
            </div>
            <div><dt>AGV station</dt><dd>{{ chargerJob.station }}</dd></div>
            <div><dt>Job ID</dt><dd class="job-id">{{ chargerJob.jobId }}</dd></div>
          </dl>
        </template>
        <p v-else-if="readOnlyPreview" class="hint">Request moves from the console on the Operator PC.</p>
        <p v-else-if="status.mockStationVisit" class="hint">The mock IPC map does not include the charger.</p>
        <p v-else class="hint">This console can show AGV status only. Move requests are disabled.</p>
      </section>
      <p v-else-if="canMoveHere && !status.recipeTest && !status.jobGatewayMode" class="hint">Open the <a href="/manual" data-nav="manual">Manual</a> page to move the AGV to the charging station.</p>
    </div>
  </section>
</template>

<style scoped>
.charger-panel.is-charging { border-color: var(--run-line); }
.charger-panel.is-charging .tank-heading { background: var(--run-soft); }
.readings .charger-reading { display: inline-flex; align-items: center; gap: 6px; font-size: 1.15rem; letter-spacing: 0; }
.charger-reading.is-charging { color: var(--run); }
.charger-reading svg { width: 1.1em; height: 1.1em; fill: currentColor; flex: none; }
.job-id { overflow-wrap: anywhere; text-align: right; }
</style>
