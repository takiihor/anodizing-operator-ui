<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import AgvMark from './AgvMark.vue'
import { placeName, visitLabel } from './agvTravel'
import type { Command, DoorPilotAction, Field, LineStatus, MockStationVisit, Tank, TankControl } from './types'

const props = defineProps<{
  tank: Tank
  status: LineStatus
  disabled: boolean
  readOnlyPreview?: boolean
  showControls?: boolean
  testRun?: boolean
  checkPlc?: () => Promise<LineStatus['plc']>
}>()
const emit = defineEmits<{ command: [command: Command] }>()
const draft = ref<Record<string, string | number>>({})
const checkingPlc = ref(false)
const plcCheckPassed = ref(false)
const plcCheckMessage = ref('')
const DOOR_SIGNAL_LABELS = {
  opened: 'Door opened limit', closed: 'Door closed limit',
  openCommand: 'Open door command', closeCommand: 'Close door command',
}

const fields = computed(() => props.tank.fields)
const visits = computed(() => {
  const { recipe } = props.status
  return recipe.kind === 'dry-run' ? [] : recipe.steps.flatMap((step, index) =>
    step.tank === props.tank.id ? [{ ...step, number: index + 1 }] : [],
  )
})
const dryRunStops = computed(() => {
  const { recipe } = props.status
  return recipe.kind === 'dry-run' ? recipe.steps.flatMap((step, index) =>
    step.tank === props.tank.id ? [{ ...step, number: index + 1 }] : [],
  ) : []
})
const primary = computed(() => fields.value.filter(field => field.key === 'time' || field.key === 'temperature'))
const additional = computed(() => fields.value.filter(field => field.key === 'current' || field.key === 'swing'))
const readback = computed(() => fields.value.map(field => `${field.key}:${field.value}`).join(','))
const manual = computed(() => props.status.mode === 'manual')
const manualControls = computed(() => props.showControls && manual.value)
const live = computed(() => props.status.plc.quality === 'live')
const alarmActive = computed(() => Boolean(props.tank.alarm) && live.value)
const hasTemperature = computed(() => fields.value.some(field => field.key === 'temperature'))
const agvAtTank = computed(() => props.status.agv.stationConfirmed && props.status.agv.station === props.tank.id)
const agvHeading = computed(() => props.status.agv.destination === props.tank.id)
const ipcAgv = computed(() => props.status.agvSource === 'ipc-gateway')
const ipcStation = computed(() => props.status.agvTankStations?.[props.tank.id])
const mockVisit = computed(() => props.status.mockStationVisit)
const stationVisit = computed(() => props.status.stationVisit ?? mockVisit.value)
const stationJob = computed(() => stationVisit.value?.job)
const canRequestVisit = computed(() => !props.disabled && !agvAtTank.value && !props.status.agv.moving && !!stationVisit.value?.tanks.includes(props.tank.id)
  && !stationVisit.value.busy && stationJob.value?.state !== 'unknown' && (!mockVisit.value || manual.value))
const visitTest = computed(() => props.status.stationVisitTest)
const mockJob = computed(() => {
  const job = visitTest.value?.job
  return job?.tank === props.tank.id ? job : null
})
const doorPilot = computed(() => props.showControls && props.status.doorPilot?.tank === props.tank.id
  ? props.status.doorPilot : undefined)
const canTestDoor = computed(() => !props.disabled && live.value && plcCheckPassed.value && !checkingPlc.value)
const canEdit = computed(() => manualControls.value && !props.disabled && live.value && props.status.plc.remote)
const changed = computed(() => fields.value.filter(isEdited))

function isEdited(field: Field) {
  return field.editable && field.value !== null && String(field.value) !== String(draft.value[field.key] ?? '')
}

function inputLimit(field: Field, bound: 'min' | 'max') {
  if (field.value === null || isEdited(field)) return field[bound]
  // A tank can still report an older setpoint outside its current allowed range.
  return Math[bound](field[bound], field.value)
}

watch([() => props.tank.id, readback], () => {
  draft.value = Object.fromEntries(fields.value.map(field => [field.key, field.value === null ? '' : String(field.value)]))
}, { immediate: true })

watch(live, fresh => {
  if (!fresh && plcCheckPassed.value) {
    plcCheckPassed.value = false
    plcCheckMessage.value = 'PLC feedback was interrupted. Check communication again.'
  }
})

async function checkCommunication() {
  if (!props.checkPlc || checkingPlc.value) return
  checkingPlc.value = true
  plcCheckPassed.value = false
  plcCheckMessage.value = ''
  try {
    await props.checkPlc()
    plcCheckPassed.value = true
    plcCheckMessage.value = 'PLC communication verified. Fresh reading received.'
  } catch (failure) {
    plcCheckMessage.value = failure instanceof Error ? failure.message : 'Could not check PLC communication.'
  } finally {
    checkingPlc.value = false
  }
}

function recipeTarget(field: Field) {
  const visit = visits.value[0]
  if (!visit) return null
  if (field.key === 'time') return visit.plcTime
  if (field.key === 'temperature') return visit.temperature
  return null
}

function mismatch(field: Field) {
  const target = recipeTarget(field)
  return live.value && target !== null && field.value !== null && field.value !== target
}

function controlLabel(control: TankControl) {
  if (control.id === 'cycle') return control.active ? 'Stop cycle' : 'Start cycle'
  if (control.id === 'door') return control.active ? 'Close door' : 'Open door'
  return control.label
}

function controlState(control: TankControl) {
  if (control.active === null) return 'Unknown'
  if (control.id === 'cycle') return control.active ? 'Running' : 'Idle'
  if (control.id === 'door') return control.active ? 'Open' : 'Closed'
  return control.active ? 'On' : 'Off'
}

function requestStationVisit() {
  if (!canRequestVisit.value) return
  emit('command', { action: 'station-visit', tank: props.tank.id, confirmed: true })
}

function sendDoor(operation: DoorPilotAction) {
  const pilot = doorPilot.value
  if (props.disabled || !live.value || !pilot?.revision || pilot.nextAction !== operation) return
  if ((operation === 'open' || operation === 'close') && !canTestDoor.value) return
  const messages = {
    open: 'Open the physical door on tank #1? Confirm that the area is clear and you can observe the movement.',
    close: 'Close the physical door on tank #1? Confirm that the area is clear and you can observe the movement.',
    clear: 'Confirm that you observed the door on tank #1 reach its requested position and stop moving. Clear the PLC command?',
    resolve: 'Confirm that you inspected the door on tank #1 and verified at the line that both PLC commands are clear.',
  }
  if (!window.confirm(messages[operation])) return
  emit('command', { action: 'plc-door', tank: pilot.tank, operation, revision: pilot.revision, confirmed: true })
}

function revealInvalid(event: Event) {
  if (event.target instanceof HTMLInputElement) {
    const disclosure = event.target.closest('details')
    if (disclosure) disclosure.open = true
  }
}

function submit() {
  if (!canEdit.value || !changed.value.length || changed.value.some(field => !String(draft.value[field.key] ?? '').trim())) return
  emit('command', {
    action: 'settings',
    tank: props.tank.id,
    values: Object.fromEntries(changed.value.map(field => [field.key, Number(draft.value[field.key])])),
  })
}
</script>

<template>
  <section class="panel tank-panel" :class="{ 'is-alarm': alarmActive }" aria-labelledby="tank-title">
    <div class="tank-heading">
      <p class="eyebrow">Tank #{{ tank.id }}</p>
      <h2 id="tank-title">{{ tank.name }}</h2>
      <div class="tank-chips">
        <span v-if="alarmActive" class="chip chip-alert">Alarm</span>
        <span v-if="agvAtTank" class="chip chip-dark"><AgvMark />{{ testRun ? 'Simulated AGV here' : 'AGV here' }}</span>
        <span v-else-if="agvHeading" class="chip chip-info"><AgvMark tone="moving" />{{ testRun ? 'Simulated AGV on the way' : 'AGV on the way' }}</span>
        <span v-if="visits.length" class="chip chip-info">{{ visits.length === 1 ? 'Step' : 'Steps' }} {{ visits.map(visit => visit.number).join(', ') }}</span>
        <span v-else-if="dryRunStops.length" class="chip chip-info">{{ dryRunStops.length === 1 ? 'Stop' : 'Stops' }} {{ dryRunStops.map(stop => stop.number).join(', ') }}</span>
        <span v-else-if="!showControls" class="chip">Not in recipe</span>
      </div>
    </div>

    <div class="tank-content">
      <p v-if="alarmActive" class="tank-alert" role="status"><span class="alert-mark" aria-hidden="true">!</span>{{ tank.alarm }}</p>
      <p v-if="!live" class="tank-alert tank-caution">
        {{ status.plc.quality === 'stale' ? 'PLC readings are stale.' : 'PLC readings are unavailable.' }}
      </p>
      <ul v-if="!showControls && dryRunStops.length" class="visit-notes">
        <li v-for="stop in dryRunStops" :key="stop.number">Stop {{ stop.number }} · {{ stop.waitSeconds }} s wait</li>
      </ul>

      <div class="readings">
        <div v-if="hasTemperature">
          <span>Actual temperature</span>
          <strong :class="{ 'is-stale': !live }">{{ tank.temperature === null ? '—' : tank.temperature }}<small v-if="tank.temperature !== null"> °C</small></strong>
        </div>
        <div>
          <span>{{ testRun ? 'Simulated timer' : 'PLC timer' }}</span>
          <strong :class="{ 'is-stale': !testRun && !live }">
            <template v-if="tank.timer === null">—</template>
            <template v-else-if="tank.timerDone">Complete</template>
            <template v-else>{{ tank.timer }}<small> s</small></template>
          </strong>
        </div>
        <div v-if="tank.doorPosition">
          <span>Door position</span>
          <strong class="door-position" :class="{ 'is-stale': !live }">{{ tank.doorPosition }}</strong>
        </div>
      </div>

      <section v-if="checkPlc && !status.simulation" class="tank-controls" aria-label="PLC communication">
        <button type="button" class="button secondary full" :disabled="checkingPlc" @click="checkCommunication">
          {{ checkingPlc ? 'Checking PLC…' : 'Check PLC communication' }}
        </button>
        <p v-if="plcCheckMessage" class="hint" role="status">{{ plcCheckMessage }}</p>
      </section>

      <section v-if="doorPilot" class="tank-controls" aria-labelledby="door-pilot-title">
        <div class="settings-heading">
          <h3 id="door-pilot-title">Door control</h3>
          <span class="plc-mode">Live PLC</span>
        </div>
        <p class="hint" role="status">
          {{ live ? doorPilot.message : 'Fresh PLC feedback is required.' }}
          <template v-if="live && !plcCheckPassed && (doorPilot.nextAction === 'open' || doorPilot.nextAction === 'close')"> Check PLC communication before requesting movement.</template>
        </p>
        <div class="tank-control-grid">
          <button type="button" class="button secondary" :disabled="!canTestDoor || doorPilot.nextAction !== 'open'" @click="sendDoor('open')">Open door</button>
          <button type="button" class="button secondary" :disabled="!canTestDoor || doorPilot.nextAction !== 'close'" @click="sendDoor('close')">Close door</button>
        </div>
        <button v-if="doorPilot.nextAction === 'clear'" type="button" class="button primary" :disabled="disabled || !live" @click="sendDoor('clear')">Clear PLC command</button>
        <button v-if="doorPilot.nextAction === 'resolve'" type="button" class="button secondary" :disabled="disabled || !live" @click="sendDoor('resolve')">Acknowledge after inspection</button>
      </section>

      <section v-if="showControls && tank.doorSignals" class="tank-controls" aria-labelledby="door-signals-title">
        <div class="settings-heading">
          <h3 id="door-signals-title">Door signals</h3>
          <span v-if="tank.doorSignals.tagTank !== tank.id" class="plc-mode">PLC Tank {{ tank.doorSignals.tagTank }} tags</span>
        </div>
        <dl class="door-signal-grid" :class="{ 'is-stale': !live }">
          <div v-for="(label, signal) in DOOR_SIGNAL_LABELS" :key="signal">
            <dt>{{ label }}</dt>
            <dd>{{ tank.doorSignals[signal] === null ? 'Unavailable' : tank.doorSignals[signal] ? 'On' : 'Off' }}</dd>
          </div>
        </dl>
      </section>

      <section v-if="showControls && (ipcAgv || mockVisit)" class="tank-controls" aria-labelledby="go-to-tank-title">
        <div class="settings-heading">
          <h3 id="go-to-tank-title">Go to Tank</h3>
          <span v-if="mockVisit" class="plc-mode">Mock IPC</span>
          <span v-else-if="ipcStation !== undefined" class="plc-mode">IPC Station #{{ ipcStation }}</span>
        </div>
        <button type="button" class="button secondary full" :disabled="!canRequestVisit" @click="requestStationVisit">
          {{ agvAtTank ? 'AGV is at this tank' : `Go to Tank #${tank.id}` }}
        </button>
        <p v-if="readOnlyPreview" class="hint">Request moves from the console on the Operator PC.</p>
        <p v-else-if="!stationVisit" class="hint">Move requests are disabled. Use AGV Stop in the top bar to stop the AGV.</p>
        <p v-else-if="!stationVisit.tanks.includes(tank.id)" class="hint">
          {{ mockVisit ? `Mock IPC serves tank #${mockVisit.tanks.join(', #')}.` : 'Station mapping pending.' }}
        </p>
        <p v-else-if="status.agv.moving && !stationVisit.busy" class="hint">Wait for the AGV to stop at a station.</p>
        <p v-else-if="canRequestVisit && !mockVisit" class="hint">Review and Arm in the confirmation dialog.</p>
        <p v-if="stationJob" class="hint" role="status">
          <strong>{{ placeName(stationJob.tank) }} · {{ visitLabel(stationJob.state, !!mockVisit) }}</strong>
          <template v-if="stationJob.message"> · {{ stationJob.message }}</template>
          <template v-else-if="!mockVisit && stationJob.state === 'waiting_for_arm' && stationJob.arm">
            · Approve for {{ stationJob.arm.owner }}.
          </template>
        </p>
        <dl v-if="stationJob" class="status-list">
          <div v-if="!mockVisit && stationJob.state === 'waiting_for_arm' && stationJob.arm">
            <dt>Time left to approve the move</dt><dd>{{ stationJob.arm.remainingSeconds }} s</dd>
          </div>
          <div><dt>AGV station</dt><dd>{{ stationJob.station }}</dd></div>
          <div><dt>Job ID</dt><dd class="mock-job-id">{{ stationJob.jobId }}</dd></div>
        </dl>
      </section>
      <button
        v-else-if="manualControls && !mockVisit"
        type="button"
        class="button secondary full large"
        :disabled="disabled || agvAtTank"
        @click="$emit('command', { action: 'move', tank: tank.id })"
      >{{ agvAtTank ? 'AGV is at this tank' : `Move AGV to tank #${tank.id}` }}</button>

      <slot name="robot" />

      <section v-if="showControls && visitTest?.tanks.includes(tank.id)" class="tank-controls" aria-label="Simulated station visit">
        <button type="button" class="button secondary full"
          :disabled="disabled || visitTest.busy || mockJob?.state === 'unknown'"
          @click="$emit('command', { action: 'test-station-visit' })"
        >Test move to Tank #{{ tank.id }} (simulation)</button>
        <p v-if="mockJob" class="hint" role="status">
          {{ visitLabel(mockJob.state, true) }}<template v-if="mockJob.message"> · {{ mockJob.message }}</template>
        </p>
      </section>

      <details v-if="tank.details.length" class="disclosure">
        <summary>More status</summary>
        <dl class="status-list">
          <div v-for="detail in tank.details" :key="detail.label"><dt>{{ detail.label }}</dt><dd>{{ detail.value }}</dd></div>
        </dl>
      </details>

      <section v-if="showControls && tank.controls?.length" class="tank-controls" aria-labelledby="tank-controls-title">
        <div class="settings-heading">
          <h3 id="tank-controls-title">{{ status.simulation ? 'Tank controls' : 'Equipment status' }}</h3>
          <span v-if="status.simulation" class="plc-mode">Simulation</span>
        </div>
        <div v-if="status.simulation" class="tank-control-grid">
          <button
            v-for="control in tank.controls"
            :key="control.id"
            type="button"
            class="button secondary tank-control"
            :class="{ 'is-active': control.active }"
            :disabled="!canEdit || control.active === null"
            :aria-pressed="control.id === 'cycle' || control.id === 'door' ? undefined : control.active ?? undefined"
            @click="$emit('command', { action: 'tank-control', tank: tank.id, control: control.id, active: !control.active })"
          >
            <span>{{ controlLabel(control) }}</span>
            <small>{{ controlState(control) }}</small>
          </button>
        </div>
        <dl v-else class="status-list">
          <div v-for="control in tank.controls" :key="control.id">
            <dt>{{ control.label }}</dt><dd>{{ controlState(control) }}</dd>
          </div>
        </dl>
      </section>

      <form class="settings" @invalid.capture="revealInvalid" @submit.prevent="submit">
        <div class="settings-heading">
          <h3>Settings</h3>
          <span v-if="live && status.plc.remote !== null" class="plc-mode">PLC {{ status.plc.remote ? 'Remote' : 'Local' }}</span>
        </div>
        <table class="setpoints">
          <thead>
            <tr>
              <th scope="col"><span class="sr-only">Setting</span></th>
              <th scope="col">PLC setting</th>
              <th scope="col">{{ visits.length ? 'Recipe target' : '' }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="field in primary" :key="field.key" :class="{ 'is-mismatch': mismatch(field) }">
              <th scope="row">{{ field.label }}</th>
              <td>
                <label v-if="manualControls && field.editable" class="input-unit">
                  <span class="sr-only">{{ field.label }} PLC setting</span>
                  <input v-model="draft[field.key]" type="number" inputmode="decimal" :min="inputLimit(field, 'min')" :max="inputLimit(field, 'max')" :step="field.step" :disabled="!canEdit" :title="`Allowed ${field.min}–${field.max} ${field.unit}`" required>
                  <span>{{ field.unit }}</span>
                </label>
                <strong v-else>{{ field.value === null ? 'Unavailable' : `${field.value} ${field.unit}` }}</strong>
                <small v-if="manualControls && field.editable" class="range">{{ field.min }}–{{ field.max }} {{ field.unit }}</small>
                <small v-else-if="manualControls" class="range">Locked in Settings</small>
              </td>
              <td class="target">
                <template v-if="recipeTarget(field) !== null">
                  <span v-if="mismatch(field)" class="mismatch-mark" title="PLC setting differs from recipe">≠</span>{{ recipeTarget(field) }} {{ field.unit }}
                </template>
                <template v-else-if="visits.length">—</template>
              </td>
            </tr>
          </tbody>
        </table>

        <ul v-if="visits.length" class="visit-notes">
          <li v-for="visit in visits" :key="visit.number">
            Step {{ visit.number }}: {{ visit.dwell }} s process<span v-if="visit.dwell !== visit.plcTime">, {{ visit.plcTime - visit.dwell }} s pad</span>
          </li>
        </ul>

        <details v-if="additional.length" class="disclosure">
          <summary>More settings</summary>
          <div class="setting-grid">
            <label v-for="field in additional" :key="field.key">
              <span>{{ field.label }}</span>
              <span v-if="manualControls && field.editable" class="input-unit">
                <input v-model="draft[field.key]" type="number" inputmode="decimal" :min="inputLimit(field, 'min')" :max="inputLimit(field, 'max')" :step="field.step" :disabled="!canEdit" :title="`Allowed ${field.min}–${field.max} ${field.unit}`" required>
                <span>{{ field.unit }}</span>
              </span>
              <strong v-else>{{ field.value === null ? 'Unavailable' : `${field.value} ${field.unit}` }}</strong>
              <small v-if="manualControls" class="range">{{ field.editable ? `${field.min}–${field.max} ${field.unit}` : 'Locked in Settings' }}</small>
            </label>
          </div>
        </details>

        <p v-if="manualControls && live && !status.plc.remote" class="hint">The PLC is in Local. Switch it to Remote to change settings here.</p>
        <button v-if="manualControls" class="button primary full large" :disabled="!canEdit || !changed.length" type="submit">
          Apply settings<span v-if="changed.length && canEdit" class="count"> ({{ changed.length }})</span>
        </button>
      </form>

      <p v-if="status.simulation && !showControls && !testRun" class="hint">Open the <a href="/manual" data-nav="manual">Manual</a> page to use manual controls.</p>
      <p v-else-if="!manual && status.simulation" class="hint">Switch the line to Manual to use these tank controls.</p>
    </div>
  </section>
</template>

<style scoped>
.mock-job-id { overflow-wrap: anywhere; text-align: right; }
[aria-labelledby="go-to-tank-title"] dt { flex: none; }
.door-signal-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; margin: 0; }
.door-signal-grid dt { font-size: .78rem; color: var(--muted); }
.door-signal-grid dd { margin: 2px 0 0; font-weight: 650; }
.door-signal-grid.is-stale dd { color: var(--muted); }
</style>
