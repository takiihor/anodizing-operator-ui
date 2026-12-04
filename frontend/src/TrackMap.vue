<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { bodyHeading, CHARGER, CHARGER_NAME, CHARGING_STATION, estimatedProgress, MAX_ESTIMATED_PROGRESS, nextDryRunIndex, parkedHeading, selectedDryRun, simulatedTravelPose } from './agvTravel'
import type { LiveAgvTravel } from './agvTravel'
import AgvMark from './AgvMark.vue'
import ChargerMark from './ChargerMark.vue'
import type { LineStatus } from './types'

const props = withDefaults(defineProps<{
  status: LineStatus
  selected: number | null
  connected: boolean
  showRecipe?: boolean
  /** Tank order to show instead of the selected recipe (used by the recipe editor). */
  sequence?: number[] | null
  /** Clicking a tank adds it to the sequence rather than selecting it. */
  pick?: boolean
  animateTravel?: boolean
  liveTravel?: LiveAgvTravel | null
  title?: string
  hint?: string
}>(), { showRecipe: true, sequence: null, pick: false, title: 'Line map', hint: '' })
defineEmits<{ select: [id: number] }>()

// Map coordinates in a 1000 × 485 box. The guide track runs outside both rows,
// with two right-angle corners on the left and ultrasonic cleaning at the lower right.
const WIDTH = 1000
const HEIGHT = 485
const CARD_W = 88
const CARD_H = 92
const TRACK_TOP = 38
const TRACK_BOTTOM = 422
const TRACK_LEFT = 60
const TRACK_RIGHT = 990
const CHARGING_POINT_X = TRACK_RIGHT - 6
// Where the AGV parks in front of the dock (matches the docked marker's offset on a full-size map).
const CHARGER_PARK_X = CHARGING_POINT_X - 39
const ROW_LEFT = 265
const ROW_RIGHT = 935
const TANK_SPACING = (ROW_RIGHT - ROW_LEFT) / 6
const TRACK_PATH = `M ${TRACK_RIGHT} ${TRACK_TOP} H ${TRACK_LEFT} V ${TRACK_BOTTOM} H ${TRACK_RIGHT}`

function centre(tank: number) {
  if (tank <= 7) return { x: ROW_RIGHT - (tank - 1) * TANK_SPACING, y: 335 }
  if (tank <= 9) return { x: 151, y: tank === 8 ? 285 : 175 }
  return { x: ROW_LEFT + (tank - 10) * TANK_SPACING, y: 125 }
}

function trackPoint(tank: number) {
  if (tank === CHARGER) return { x: CHARGER_PARK_X, y: TRACK_BOTTOM }
  const { x, y } = centre(tank)
  if (tank <= 7) return { x, y: TRACK_BOTTOM }
  if (tank <= 9) return { x: TRACK_LEFT, y }
  return { x, y: TRACK_TOP }
}

function pct(x: number, y: number) {
  return { left: `${(x / WIDTH) * 100}%`, top: `${(y / HEIGHT) * 100}%` }
}

function cardStyle(tank: number) {
  const { x, y } = centre(tank)
  return {
    ...pct(x - CARD_W / 2, y - CARD_H / 2),
    width: `${(CARD_W / WIDTH) * 100}%`,
    height: `${(CARD_H / HEIGHT) * 100}%`,
  }
}

function markerStyle(tank: number) {
  const { x, y } = trackPoint(tank)
  return pct(x, y)
}

function trackDistance(tank: number) {
  const { x, y } = trackPoint(tank)
  if (tank >= 10) return TRACK_RIGHT - x
  const upperStraight = TRACK_RIGHT - TRACK_LEFT
  if (tank >= 8) return upperStraight + y - TRACK_TOP
  return upperStraight + TRACK_BOTTOM - TRACK_TOP + x - TRACK_LEFT
}

const trackLine = ref<SVGPathElement>()
const travelProgress = ref<number | null>(null)
const simulatedTravel = computed(() => props.animateTravel && props.status.simulation && props.status.agvSource !== 'ipc-gateway'
  ? props.status.simulatedTravel ?? props.status.manualTravel : null)
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)')
const liveTravel = computed(() => props.connected && !reducedMotion.matches ? props.liveTravel ?? null : null)
const estimated = computed(() => liveTravel.value !== null)
let frame = 0
let leg: string | undefined

watch([simulatedTravel, liveTravel, () => props.connected], ([travel, liveLeg, connected]) => {
  cancelAnimationFrame(frame)
  if (liveLeg) {
    leg = undefined
    const travelEstimate = liveLeg
    function update(now: number) {
      const progress = estimatedProgress(travelEstimate, now)
      travelProgress.value = progress
      if (progress < MAX_ESTIMATED_PROGRESS) frame = requestAnimationFrame(update)
    }
    update(performance.now())
    return
  }
  const { station, destination } = props.status.agv
  if (!travel || station === null || destination === null || reducedMotion.matches) {
    travelProgress.value = null
    leg = undefined
    return
  }
  const nextLeg = `${station}:${destination}`
  if (leg !== nextLeg) travelProgress.value = null
  leg = nextLeg
  if (!connected) return

  const { durationMs, remainingMs } = travel
  const startProgress = Math.max(travelProgress.value ?? 0, 1 - remainingMs / durationMs)
  const startTime = performance.now()
  travelProgress.value = startProgress
  function update(now: number) {
    const progress = Math.min(1, startProgress + (now - startTime) / durationMs)
    travelProgress.value = progress
    if (progress < 1) frame = requestAnimationFrame(update)
  }
  frame = requestAnimationFrame(update)
}, { immediate: true })

onBeforeUnmount(() => cancelAnimationFrame(frame))

function simulatedPoseAt(status: LineStatus, progress: number) {
  const travel = status.simulatedTravel
  const { station, destination } = status.agv
  if (!travel || station === null || destination === null) return
  const corners = travel.turns.map(({ corner }) => ({ x: TRACK_LEFT, y: corner === 'lower' ? TRACK_BOTTOM : TRACK_TOP }))
  return simulatedTravelPose([trackPoint(station), ...corners, trackPoint(destination)],
    travel.turns.map(({ degrees }) => degrees), travel.durationMs, travel.turnDurationMs, progress)
}

const simulatedPose = computed(() => simulatedTravel.value && travelProgress.value !== null
  ? simulatedPoseAt(props.status, travelProgress.value) : undefined)
// Only the simulator's orientation is known; the live AGV reports its station, not its heading.
const showsHeading = computed(() => props.animateTravel && props.status.simulation && props.status.agvSource !== 'ipc-gateway')
const reversing = computed(() => {
  const { station, destination } = props.status.agv
  return !!simulatedPose.value && station !== null && destination !== null && destination < station
})
const vehicleHeading = computed(() => {
  if (!showsHeading.value) return undefined
  const { station, destination } = props.status.agv
  if (simulatedPose.value && station !== destination) return bodyHeading(simulatedPose.value.heading, !reversing.value)
  return station === null ? undefined : parkedHeading(station)
})
const simulatedTurnLabel = computed(() => simulatedPose.value?.turn === 90 ? 'Right 90°'
  : simulatedPose.value?.turn === -90 ? 'Left 90°' : reversing.value ? 'Reversing' : '')
const vehicleTag = computed(() => simulatedTurnLabel.value || (estimated.value ? 'Estimated' : ''))

const vehicleStyle = computed(() => {
  if (simulatedPose.value) return pct(simulatedPose.value.x, simulatedPose.value.y)
  const station = liveTravel.value?.from ?? props.status.agv.station
  const destination = liveTravel.value?.to ?? props.status.agv.destination
  if (station === null) return undefined
  if (travelProgress.value === null || destination === null || !trackLine.value) return markerStyle(station)
  const start = trackDistance(station)
  const end = trackDistance(destination)
  const point = trackLine.value.getPointAtLength(start + (end - start) * travelProgress.value)
  return pct(point.x, point.y)
})

const live = computed(() => props.connected && props.status.plc.quality === 'live')
const dryRun = computed(() => {
  if (!props.showRecipe || props.sequence !== null || !props.connected || props.status.recipe.kind !== 'dry-run') return null
  const run = selectedDryRun(props.status)
  return run?.state === 'running' ? run : null
})
const dryRunPhase = computed(() => {
  const run = dryRun.value
  if (!run) return ''
  if (run.waitRemainingSeconds !== null) return 'Waiting'
  return run.job?.state === 'running' || run.job?.state === 'accepted' ? 'En route' : 'Queued'
})

const stations = computed(() => {
  const { status, connected, showRecipe, sequence } = props
  const visits = new Map<number, number[]>()
  const order = showRecipe ? (sequence ?? status.recipe.steps.map(step => step.tank)) : []
  order.forEach((tank, index) => {
    const previous = visits.get(tank) ?? []
    previous.push(index + 1)
    visits.set(tank, previous)
  })
  const dry = dryRun.value
  const processStep = status.recipe.kind !== 'dry-run' && showRecipe && sequence === null && connected && status.run.state === 'running'
    ? status.run.step : null
  const activeStep = dry?.step ?? processStep
  const nextStep = dry && status.recipe.kind === 'dry-run' ? nextDryRunIndex(status.recipe, dry)
    : processStep !== null && status.run.nextTank !== null ? processStep + 1 : null
  return status.tanks.map(tank => ({
    ...tank,
    hasTemperature: tank.fields.some(field => field.key === 'temperature'),
    // A single long word cannot wrap, so it gets a slightly smaller label on narrow cards.
    longName: tank.name.split(/\s+/).some(word => word.length >= 10),
    steps: visits.get(tank.id) ?? [],
    current: activeStep !== null && status.recipe.steps[activeStep].tank === tank.id ? activeStep + 1 : null,
    next: nextStep !== null && status.recipe.steps[nextStep]?.tank === tank.id ? nextStep + 1 : null,
    alarmActive: Boolean(tank.alarm) && live.value,
  }))
})

const agvConfirmed = computed(() => props.connected && props.status.agv.stationConfirmed && !estimated.value)
const agvAtCharger = computed(() => agvConfirmed.value && props.status.agv.station === CHARGER && !props.status.agv.moving)
const chargerOccupancy = computed(() => props.status.agvSource === 'ipc-gateway' ? 'AGV docked' : 'AGV charging')
/** Shown dashed: the marker is the last confirmed station, not a live or animated position. */
const vehicleUnconfirmed = computed(() => !agvConfirmed.value && (!props.connected || travelProgress.value === null))

function number(tank: number) {
  return String(tank).padStart(2, '0')
}

function formatTimer(seconds: number) {
  const s = Math.max(0, Math.round(seconds))
  return s >= 60 ? `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}` : `${s} s`
}
</script>

<template>
  <section class="panel map-panel" aria-labelledby="map-title">
    <div class="panel-heading">
      <div>
        <h2 id="map-title">{{ title }}</h2>
        <p>{{ hint || 'Select a tank to see its status.' }}<template v-if="!hint && showRecipe"> Numbered chips show visits in {{ status.recipe.name }}.</template></p>
      </div>
      <slot name="actions"><span class="chip">16 tanks</span></slot>
    </div>
    <div class="route-scroll" tabindex="0" aria-label="U-shaped tank and AGV layout">
      <div class="diagram" :class="{ 'is-pick': pick }">
        <svg class="track" :viewBox="`0 0 ${WIDTH} ${HEIGHT}`" aria-hidden="true" focusable="false">
          <path class="track-bed" :d="TRACK_PATH" />
          <path ref="trackLine" class="track-line" :d="TRACK_PATH" />
          <g class="track-stops">
            <circle v-for="tank in stations" :key="tank.id" :cx="trackPoint(tank.id).x" :cy="trackPoint(tank.id).y" r="4" />
          </g>
        </svg>

        <!-- Charging dock at the end of the track. It turns green and pulses while the AGV charges. -->
        <component
          :is="pick ? 'div' : 'button'"
          :type="pick ? undefined : 'button'"
          class="charger"
          :class="{ 'is-occupied': agvAtCharger, 'is-charging': agvAtCharger && !status.agvSource, 'is-selected': !pick && selected === CHARGER, 'is-destination': status.agv.destination === CHARGER }"
          :style="pct(CHARGING_POINT_X, TRACK_BOTTOM)"
          :role="pick ? 'img' : undefined"
          :aria-pressed="pick ? undefined : selected === CHARGER"
          :aria-label="[CHARGER_NAME, agvAtCharger ? chargerOccupancy : '', status.agv.destination === CHARGER ? 'AGV destination' : ''].filter(Boolean).join(', ')"
          :title="`${CHARGER_NAME} · IPC Station #${CHARGING_STATION}${agvAtCharger ? ` · ${chargerOccupancy}` : ''}`"
          @click="pick || $emit('select', CHARGER)"
        >
          <span v-if="agvAtCharger" class="charger-agv" aria-hidden="true"
            :style="showsHeading ? { '--vehicle-heading': `${parkedHeading(CHARGER)}deg` } : undefined">
            <span class="vehicle-body" :class="{ 'is-oriented': showsHeading }"></span><span class="vehicle-label">AGV</span>
          </span>
          <span class="charger-dock" aria-hidden="true">
            <svg viewBox="0 0 24 24" focusable="false"><path d="M13.5 2 4.5 13.5h6.5L10 22l9.5-12h-6.6z" /></svg>
          </span>
        </component>

        <div class="map-legend" aria-hidden="true">
          <span class="legend-title">AGV guide track</span>
          <template v-if="showRecipe">
            <span><i class="key key-recipe"></i>In recipe</span>
            <span><i class="key key-unused"></i>Skipped</span>
            <span><i class="key key-step">1</i>Visit order</span>
          </template>
          <span v-if="agvAtCharger"><i class="key key-agv"><AgvMark /></i>AGV</span>
          <span v-else-if="status.agv.station !== null"><i class="key key-agv"><AgvMark :tone="vehicleUnconfirmed ? 'unconfirmed' : 'default'" /></i>{{ estimated ? 'Estimated AGV' : vehicleUnconfirmed ? 'Last confirmed AGV' : 'AGV' }}</span>
          <span v-if="status.simulation || status.agv.destination !== null"><i class="key key-destination"></i>Destination</span>
          <span><i class="key key-alarm">!</i>Alarm</span>
          <span><i class="key key-charger"><ChargerMark /></i>Charging station</span>
        </div>

        <button
          v-for="tank in stations"
          :key="tank.id"
          type="button"
          class="station"
          :class="{
            'is-selected': tank.id === selected,
            'is-alarm': tank.alarmActive,
            'is-destination': tank.id === status.agv.destination,
            'is-current': tank.current !== null,
            'is-next': tank.next !== null,
            'is-used': tank.steps.length,
            'is-unused': showRecipe && !tank.steps.length,
          }"
          :style="cardStyle(tank.id)"
          :aria-pressed="pick ? undefined : tank.id === selected"
          :aria-label="[
            pick ? `Add tank #${tank.id} ${tank.name} to the recipe` : `Tank #${tank.id} ${tank.name}`,
            tank.steps.length ? `Recipe steps ${tank.steps.join(', ')}` : showRecipe ? 'Not in the recipe' : '',
            tank.current !== null ? dryRun ? `${dryRunPhase}, stop ${tank.current}`
              : `${status.run.phase === 'travel' ? 'AGV en route' : 'Processing'} step ${tank.current}` : '',
            tank.next !== null ? `Next ${dryRun ? 'stop' : 'step'} ${tank.next}` : '',
            tank.alarmActive ? `Alarm: ${tank.alarm}` : '',
            tank.id === status.agv.destination ? 'AGV destination' : '',
          ].filter(Boolean).join(', ')"
          @click="$emit('select', tank.id)"
        >
          <span class="station-top">
            <span class="station-number">{{ number(tank.id) }}</span>
            <span v-if="tank.steps.length" class="station-steps" :title="`Steps ${tank.steps.join(', ')}`">
              <span v-for="step in tank.steps.slice(0, 2)" :key="step" class="step-chip" :class="{ 'is-current': step === tank.current, 'is-next': step === tank.next }">{{ step }}</span>
              <span v-if="tank.steps.length > 2" class="step-more">+{{ tank.steps.length - 2 }}</span>
            </span>
          </span>
          <span class="station-name" :class="{ 'is-long': tank.longName }">{{ tank.name }}</span>
          <span v-if="tank.current !== null" class="station-foot foot-current">
            {{ dryRun ? dryRun.waitRemainingSeconds === null ? dryRunPhase : formatTimer(dryRun.waitRemainingSeconds)
              : status.run.phase === 'travel' ? 'En route' : tank.timer !== null && !tank.timerDone ? formatTimer(tank.timer) : 'Processing' }}
          </span>
          <span v-else-if="tank.next !== null" class="station-foot foot-next">Next</span>
          <span v-else-if="tank.alarmActive" class="station-foot foot-alarm">Alarm<span class="alarm-flag" aria-hidden="true">!</span></span>
          <span v-else-if="tank.hasTemperature" class="station-foot foot-reading" :class="{ 'is-stale': !live }">
            {{ tank.temperature === null ? '—' : `${tank.temperature} °C` }}
          </span>
          <span v-if="tank.alarmActive && (tank.current !== null || tank.next !== null)" class="alarm-flag is-corner" aria-hidden="true">!</span>
        </button>

        <span
          v-if="status.agv.destination !== null && status.agv.destination !== CHARGER"
          class="destination"
          :style="markerStyle(status.agv.destination)"
          title="Requested destination"
          aria-hidden="true"
        ></span>
        <span
          v-if="status.agv.station !== null && !agvAtCharger"
          class="vehicle"
          :class="{ 'is-unconfirmed': vehicleUnconfirmed, 'is-moving': connected && (status.agv.moving || estimated) }"
          :style="[vehicleStyle, vehicleHeading !== undefined ? { '--vehicle-heading': `${vehicleHeading}deg` } : undefined]"
          :title="estimated ? 'Estimated AGV position between tanks' : agvConfirmed ? 'Current AGV station' : travelProgress === null ? 'Last confirmed station' : connected ? 'Simulated AGV in transit' : 'Last displayed simulated position'"
        >
          <!-- The body spins in place at the corners; the label above it stays upright. -->
          <span aria-hidden="true" class="vehicle-body" :class="{ 'is-oriented': vehicleHeading !== undefined }"></span>
          <span class="vehicle-label">AGV</span>
        </span>
        <span v-if="vehicleTag" class="vehicle-turn-label" :class="{ 'is-neutral': !simulatedPose?.turn }" :style="vehicleStyle">{{ vehicleTag }}</span>
      </div>
    </div>
    <p class="map-scroll-hint">Scroll sideways to see all tanks.</p>
  </section>
</template>
