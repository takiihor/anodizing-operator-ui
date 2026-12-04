<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import AgvControls from './AgvControls.vue'
import AgvMark from './AgvMark.vue'
import AgvTelemetry from './AgvTelemetry.vue'
import ChargerMark from './ChargerMark.vue'
import ChargerPanel from './ChargerPanel.vue'
import DryRunBar from './DryRunBar.vue'
import JobGatewayStatusPanel from './JobGatewayStatus.vue'
import OnsiteArm from './OnsiteArm.vue'
import ProductionControls from './ProductionControls.vue'
import RecipesPage from './RecipesPage.vue'
import RunBar from './RunBar.vue'
import SettingsPage from './SettingsPage.vue'
import TankPanel from './TankPanel.vue'
import TrackMap from './TrackMap.vue'
import { CHARGER, CHARGER_NAME, confirmedAgvArrival, confirmedPosition, emptyTracking, movingDestination, placeName, placeShort, updateTracking } from './agvTravel'
import type { AgvTracking } from './agvTravel'
import { useAgvFeedback } from './useAgvFeedback'
import { navigate, page, PATHS, TITLES } from './router'
import type { AgvStatus, Command, GatewayAgvStatus, JobGatewayStatus, LineStatus, Mode, Page, RecipeLibrary } from './types'

let token = document.querySelector<HTMLMetaElement>('meta[name="module-token"]')?.content ?? ''
const readOnlyPreview = !!document.querySelector('meta[name="operator-preview"][content="read-only"]')
const ipcStopConfigured = !!document.querySelector('meta[name="operator-ipc-stop"][content="enabled"]')
const showIpcStop = ipcStopConfigured && !readOnlyPreview
const onsiteArmPort = document.querySelector<HTMLMetaElement>('meta[name="operator-onsite-arm-port"]')?.content
const onsiteArmUrl = onsiteArmPort ? `http://127.0.0.1:${onsiteArmPort}/manual` : undefined
const showOnsiteArm = !readOnlyPreview && !!onsiteArmPort && window.location.port === onsiteArmPort
  && ['localhost', '127.0.0.1'].includes(window.location.hostname)
const modePeerPort = Number(document.querySelector<HTMLMetaElement>('meta[name="operator-mode-peer-port"]')?.content)
const snapshot = ref<LineStatus>()
const selected = ref(1)
const busy = ref(false)
const connected = ref(false)
const error = ref('')
const notice = ref<{ message: string; arrival?: boolean }>()
const wallTime = ref(Date.now())
const { feedback: ipcAgv, receive: receiveIpcAgv } = useAgvFeedback()
const ipcAgvError = ref(false)
const ipcStopState = ref<'sending' | 'waiting' | 'confirmed' | 'unconfirmed'>()
let ipcStopId: string | undefined
let ipcStopTimer: ReturnType<typeof setTimeout> | undefined
const ipcTracking = ref<AgvTracking>(emptyTracking)
watch(ipcAgv, device => {
  ipcTracking.value = updateTracking(ipcTracking.value, device ?? null, performance.now())
}, { flush: 'sync' })
let poll: AbortController | undefined
let ipcAgvPoll: AbortController | undefined
let timer: ReturnType<typeof setInterval> | undefined
let ipcAgvTimer: ReturnType<typeof setInterval> | undefined
let noticeTimer: ReturnType<typeof setTimeout> | undefined

const NAV: Page[] = ['run', 'manual', 'recipes', 'settings', 'agv']
const PAGE_MODE: Partial<Record<Page, Mode>> = { run: 'automatic', manual: 'manual' }
const IPC_MODE_LABELS = { read: 'View only', mock: 'Simulated moves', supervised: 'Supervised moves' }
const IPC_STOP_MESSAGES = {
  sending: 'Sending AGV Stop…',
  waiting: 'Stop sent. Waiting for IPC confirmation.',
  confirmed: 'The IPC confirmed that the AGV stopped.',
  unconfirmed: 'Stop unconfirmed. Use the physical E-stop if immediate stopping is needed.',
}
const CONSOLE_MODES = [
  { id: 'simulation', label: 'Simulation' },
  { id: 'supervised', label: 'Live AGV' },
] as const

const status = computed<LineStatus | undefined>(() => {
  const current = snapshot.value
  if (!current) return
  const plc = connected.value || current.plc.quality !== 'live'
    ? current.plc : { ...current.plc, quality: 'stale' as const }
  if (current.agvSource !== 'ipc-gateway') return { ...current, plc }
  const feedback = connected.value && ipcAgv.value?.fresh ? ipcAgv.value : null
  const position = confirmedPosition(feedback)
  const lastPosition = feedback ? ipcTracking.value.lastPosition : null
  return { ...current, plc, agv: {
    station: position ?? lastPosition,
    stationConfirmed: position !== null,
    destination: movingDestination(feedback),
    moving: feedback?.motion === 'moving',
  } }
})
const consoleMode = computed(() => {
  if (readOnlyPreview || !status.value) return
  if (status.value.jobGatewayMode === 'supervised') return 'supervised'
  if (status.value.simulation && !status.value.jobGatewayMode) return 'simulation'
})
const modeSwitchHref = computed(() => {
  if (!consoleMode.value || !Number.isInteger(modePeerPort) || modePeerPort < 1 || modePeerPort > 65535
    || modePeerPort === Number(window.location.port || 80)) return
  return `http://127.0.0.1:${modePeerPort}${PATHS[page.value]}`
})
const usesIpcAgv = computed(() => ipcStopConfigured || status.value?.agvSource === 'ipc-gateway')
/** The console tile: which console this is, and what it may do with the PLC and the AGV. */
const consoleName = computed(() => {
  if (readOnlyPreview) return 'Preview'
  if (!status.value) return ''
  if (status.value.simulation) return usesIpcAgv.value ? 'PLC simulation' : 'Simulation'
  if (status.value.production) return 'IPC console'
  return status.value.doorPilot ? 'PLC door pilot' : 'PLC monitor'
})
const consoleDetail = computed(() => {
  const current = status.value
  const parts: string[] = []
  if (current && !current.simulation && modeSwitchHref.value) parts.push(current.doorPilot ? 'PLC door pilot' : 'PLC monitor')
  if (readOnlyPreview) parts.push('View only')
  else if (current?.jobGatewayMode) {
    const access = showIpcStop && current.jobGatewayMode === 'read' ? 'View & stop' : IPC_MODE_LABELS[current.jobGatewayMode]
    parts.push(`AGV ${access.toLowerCase()}`)
  }
  if (!parts.length && current?.simulation) parts.push('Test conditions in Settings')
  return parts.join(' · ')
})
const liveConsole = computed(() => consoleMode.value === 'supervised' || (!!status.value && !status.value.simulation))
function docked(current: LineStatus | undefined) {
  return connected.value && current?.agv.station === CHARGER && current.agv.stationConfirmed && !current.agv.moving
}

function chargerLocationKnown(current: LineStatus) {
  if (!connected.value) return false
  if (current.agvSource === 'ipc-gateway') {
    const feedback = ipcAgv.value
    return !!feedback?.fresh && (feedback.arrived || feedback.motion === 'moving')
  }
  return current.agv.stationConfirmed || current.agv.moving
}

const agvAtCharger = computed(() => docked(status.value))
const agvBattery = computed(() => {
  const percent = ipcAgv.value?.fresh ? ipcAgv.value.signals.battery_percent : undefined
  return typeof percent === 'number' ? percent : null
})
const ipcAgvLabel = computed(() => {
  if (!connected.value) return 'Line service offline'
  if (ipcAgvError.value) return 'IPC unavailable'
  const device = ipcAgv.value
  if (device === undefined) return 'Checking…'
  if (!device) return 'No device feedback'
  if (!device.connected) return 'Disconnected'
  if (!device.fresh) return 'Status stale'
  if (agvAtCharger.value) return 'Charging station'
  if (device.tank != null) return `Tank #${device.tank}`
  const destination = movingDestination(device)
  if (destination !== null) return `To ${placeName(destination)}`
  return device.station === null ? 'Live feedback' : `Station #${device.station}`
})
const tank = computed(() => status.value?.tanks.find(item => item.id === selected.value))

/*
 * Run page test view (live console only). The bar and map show the private simulator's run of the
 * selected recipe; the tank readings and the checks stay live. Nothing here reaches the PLC or the AGV.
 */
const runView = ref<'live' | 'test'>('live')
const dryRecipe = computed(() => status.value?.recipe.kind === 'dry-run' ? status.value.recipe : undefined)
const testing = computed(() => runView.value === 'test' && !dryRecipe.value && !!status.value?.recipeTest)
const liveAgvStart = computed(() => status.value?.agv.stationConfirmed ? status.value.agv.station : null)
const matchingTest = computed(() => {
  const current = status.value
  if (!current) return
  const test = current.recipeTest
  if (test?.recipe?.id === current.recipe.id && test.recipe.revision === current.recipe.revision) return test
})
const testStatus = computed<LineStatus | undefined>(() => {
  const current = status.value
  if (!current?.recipeTest) return
  const test = matchingTest.value
  const run = test?.run ?? {
    state: 'idle' as const, step: null, nextTank: current.recipe.steps[0]?.tank ?? null, phase: null, blockers: [],
  }
  const agv = test?.agv
    ?? { station: liveAgvStart.value ?? CHARGER, stationConfirmed: true, destination: null, moving: false }
  const tanks = current.tanks.map(item => ({ ...item, ...(test?.timers?.[item.id] ?? { timer: 0, timerDone: false }) }))
  return {
    ...current, simulation: true, mode: 'automatic', agvSource: undefined, stationVisit: undefined,
    mockStationVisit: undefined, stationVisitTest: undefined, run: { ...run, blockers: [] }, agv,
    simulatedTravel: test?.simulatedTravel ?? null, manualTravel: null, tanks,
  }
})
const runStatus = computed(() => {
  if (testing.value) return testStatus.value
  const current = status.value
  if (dryRecipe.value) return current
  if (current?.simulation && current.agvSource && snapshot.value) {
    // The Run page follows the line simulator when the PLC is simulated.
    return { ...current, agv: snapshot.value.agv, agvSource: undefined }
  }
  return current
})
const runTank = computed(() => runStatus.value?.tanks.find(item => item.id === selected.value))
const testRunning = computed(() => status.value?.recipeTest?.run?.state === 'running')

function runCommand(action: Command) {
  if (testing.value && action.action === 'start') {
    return command({ action: 'recipe-test', operation: 'start', recipeId: action.recipeId, revision: action.revision, agvStart: liveAgvStart.value })
  }
  if (testing.value && action.action === 'stop') return command({ action: 'recipe-test', operation: 'stop' })
  return command(action)
}
const active = computed(() => status.value?.run.state === 'running' || snapshot.value?.agv.moving === true
  || status.value?.mockStationVisit?.busy === true || status.value?.stationVisit?.busy === true
  || status.value?.production?.busy === true)
const controlsDisabled = computed(() => readOnlyPreview || busy.value || !connected.value || active.value)
const freshData = computed(() => connected.value && status.value?.plc.quality === 'live')
const alarms = computed(() => status.value?.tanks.filter(item => item.alarm) ?? [])
const alarmsIncomplete = computed(() => status.value?.tanks.some(item => !item.alarmKnown))
const pageMode = computed(() => page.value === 'run' && dryRecipe.value ? undefined : PAGE_MODE[page.value])
const modeMismatch = computed(() => status.value?.simulation && !!pageMode.value && status.value.mode !== pageMode.value)
const age = computed(() => {
  const stamp = status.value?.plc.sampleTime
  if (!stamp) return ''
  const seconds = Math.max(0, Math.floor((wallTime.value - Date.parse(stamp)) / 1000))
  return seconds < 60 ? `${seconds} s ago` : `${Math.floor(seconds / 60)} min ago`
})
const plcLabel = computed(() => {
  const plc = status.value?.plc
  if (!plc) return '—'
  if (!connected.value) return 'Disconnected'
  if (plc.quality === 'live') return plc.remote === null ? 'Mode unknown' : plc.remote ? 'Remote' : 'Local'
  return plc.quality === 'stale' ? 'Data stale' : 'Unavailable'
})

async function request<T>(path: string, init: RequestInit, refreshToken = init.method !== 'POST'): Promise<T> {
  if (readOnlyPreview && init.method === 'POST') throw new Error('This Operator UI preview is read-only.')
  const url = `/api/${path}`
  const headers = new Headers(init.headers)
  headers.set('X-Operator-Token', token)
  let response = await fetch(url, { ...init, headers })
  if (refreshToken && response.status === 403) {
    connected.value = false
    const tokenResponse = await fetch('/api/line/token', { signal: init.signal })
    if (!tokenResponse.ok) throw new Error('Could not reconnect to the line service.')
    const { token: refreshedToken } = await tokenResponse.json()
    if (typeof refreshedToken !== 'string' || !refreshedToken) {
      throw new Error('The line service returned an invalid token.')
    }
    if (token !== refreshedToken) notice.value = undefined
    token = refreshedToken
    headers.set('X-Operator-Token', token)
    response = await fetch(url, { ...init, headers })
  }
  const data = await response.json()
  if (!response.ok) throw Object.assign(new Error(data.error ?? 'The line service rejected the request.'), { setupUrl: data.setupUrl })
  return data
}

function confirmOnsiteArm(jobId: string, operator: string, key: string) {
  return request('agv/operator-arm', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ jobId, operator, key, confirmed: true }),
    signal: AbortSignal.timeout(16000),
  })
}

const stationVisitJob = computed(() => status.value?.stationVisit?.job)
const pendingArmJob = computed(() => {
  const job = stationVisitJob.value
  return !readOnlyPreview && job && (job.state === 'claiming' || job.state === 'waiting_for_arm') ? job : undefined
})
const armDialogId = ref<string>()
const armDialogJob = computed(() => {
  const job = stationVisitJob.value
  return job && job.jobId === armDialogId.value ? job : undefined
})
watch([() => stationVisitJob.value?.jobId, () => stationVisitJob.value?.state], ([id, state], [previousId]) => {
  if (id !== previousId) armDialogId.value = pendingArmJob.value?.jobId
  else if (state && ['submitting', 'checking', 'accepted', 'running', 'done'].includes(state)) {
    armDialogId.value = undefined
  }
})

function dismissArmDialog() {
  armDialogId.value = undefined
}

function reopenArmDialog() {
  armDialogId.value = pendingArmJob.value?.jobId
}

function stopFromArmDialog() {
  dismissArmDialog()
  void stopIpcAgv()
}

function requestAgv(path: 'status' | 'command', init: RequestInit) {
  return request<AgvStatus>(`agv/${path}`, init)
}

function requestJobGateway(signal: AbortSignal) {
  return request<JobGatewayStatus>('job-gateway/status', { signal })
}

async function stopIpcAgv() {
  if (!showIpcStop || ipcStopState.value === 'sending') return
  clearTimeout(ipcStopTimer)
  ipcStopId = undefined
  ipcStopState.value = 'sending'
  try {
    const receipt = await request<{ accepted: boolean; stopId: string }>('agv/command', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'stop' }),
      signal: AbortSignal.timeout(9000),
    }, true)
    if (receipt.accepted !== true || typeof receipt.stopId !== 'string' || !receipt.stopId) {
      ipcStopState.value = 'unconfirmed'
      return
    }
    ipcStopId = receipt.stopId
    ipcStopState.value = 'waiting'
    ipcStopTimer = setTimeout(() => { ipcStopState.value = 'unconfirmed' }, 8000)
    void refreshIpcAgv()
  } catch {
    ipcStopState.value = 'unconfirmed'
  }
}

async function refreshIpcAgv() {
  if (!usesIpcAgv.value || ipcAgvPoll) return
  const controller = new AbortController()
  ipcAgvPoll = controller
  try {
    const response = await request<GatewayAgvStatus>('agv/status', {
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(3500)]),
    })
    if (!controller.signal.aborted) {
      receiveIpcAgv(response.device)
      ipcAgvError.value = false
      if ((ipcStopState.value === 'waiting' || ipcStopState.value === 'unconfirmed')
        && response.stop?.id === ipcStopId && response.stop?.confirmed === true) {
        clearTimeout(ipcStopTimer)
        ipcStopState.value = 'confirmed'
      }
    }
  } catch {
    if (!controller.signal.aborted) {
      receiveIpcAgv(undefined)
      ipcAgvError.value = true
    }
  } finally {
    ipcAgvPoll = undefined
  }
}

watch(usesIpcAgv, enabled => {
  if (enabled) {
    void refreshIpcAgv()
  } else {
    ipcAgvPoll?.abort()
    receiveIpcAgv(undefined)
    ipcAgvError.value = false
  }
}, { immediate: true })

function checkPlc() {
  return request<LineStatus['plc']>('plc/check', { signal: AbortSignal.timeout(6000) })
}

function loadLibrary() {
  return request<RecipeLibrary>('line/recipes', { signal: AbortSignal.timeout(5000) })
}

async function refresh() {
  if (poll || busy.value) return
  const controller = new AbortController()
  poll = controller
  try {
    snapshot.value = await request<LineStatus>('line/status', { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(4000)]) })
    connected.value = true
  } catch {
    if (!controller.signal.aborted) connected.value = false
  } finally {
    poll = undefined
  }
}

const NOTICES: Partial<Record<Command['action'], string>> = {
  'save-recipe': 'Recipe saved and selected for Run.',
  'delete-recipe': 'Recipe deleted.',
  'select-recipe': 'Recipe selected for Run.',
  'tank-setup': 'Tank setup saved.',
  'tank-setup-default': 'Tank setup restored to defaults.',
  reset: 'Simulation reset to the starting test conditions.',
}

async function command(action: Command): Promise<boolean> {
  if (busy.value || !connected.value) return false
  busy.value = true
  poll?.abort()
  error.value = ''
  notice.value = undefined
  try {
    snapshot.value = await request<LineStatus>('line/command', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(action),
      signal: AbortSignal.timeout(action.action === 'plc-door' || action.action === 'production' ? 10000 : 5000),
    })
    let message = NOTICES[action.action]
    if (action.action === 'settings') message = `Settings confirmed for tank #${action.tank}.`
    else if (action.action === 'station-visit') message = `Station visit requested for ${placeName(action.tank)}.`
    else if (action.action === 'dry-run') message = 'Dry run requested. Follow its status on the Run page.'
    else if (action.action === 'production') message = 'Request received by the IPC. Follow the operation status.'
    else if (action.action === 'recipe-test') message = action.operation === 'start' ? 'Test run started in simulation.' : 'Test run stopped.'
    else if (action.action === 'move') message = snapshot.value.mockStationVisit
      ? `Mock station visit requested for tank #${action.tank}.` : `Move to ${placeName(action.tank)} requested.`
    if (message) notice.value = { message }
    if (action.action === 'reset') selected.value = 1
    return true
  } catch (failure) {
    if (action.action === 'plc-door' && (failure instanceof DOMException || failure instanceof TypeError)) {
      error.value = 'Door request outcome is unknown. Check the door and PLC feedback before continuing.'
    } else if (action.action === 'station-visit' && (failure instanceof DOMException || failure instanceof TypeError)) {
      error.value = 'Request receipt not received. Check the station visit status before trying again.'
    } else if (action.action === 'dry-run' && (failure instanceof DOMException || failure instanceof TypeError)) {
      error.value = 'Dry run receipt not received. Check the run status before trying again.'
    } else if (action.action === 'production' && (failure instanceof DOMException || failure instanceof TypeError)) {
      error.value = 'Operator request outcome is unknown. Check the IPC operation status.'
    } else {
      error.value = failure instanceof Error ? failure.message : 'Could not reach the line service.'
    }
    return false
  } finally {
    busy.value = false
    void refresh()
  }
}

watch(snapshot, (current, previous) => {
  const arrival = current && confirmedAgvArrival(previous, current)
  if (arrival) {
    const subject = arrival.test ? 'Simulated AGV' : 'AGV'
    notice.value = { message: `${subject} arrived and stopped at ${placeName(arrival.tank)}.`, arrival: true }
  }
})

watch(notice, value => {
  clearTimeout(noticeTimer)
  if (value) noticeTimer = setTimeout(() => { notice.value = undefined }, value.arrival ? 8000 : 5000)
})

function switchMode(mode: Mode) {
  if (!status.value?.simulation || status.value.mode === mode) return
  void command({ action: 'mode', mode })
}

/** Run and Manual pages put the line in their mode; other pages leave it alone. */
function go(target: Page) {
  if (!navigate(target)) return
  const mode = pageMode.value
  if (mode && !controlsDisabled.value) switchMode(mode)
}

function tankName(id: number) {
  if (id === CHARGER) return CHARGER_NAME
  return status.value?.tanks.find(item => item.id === id)?.name ?? ''
}

function selectFirstAlarm() {
  if (!freshData.value || !alarms.value.length) return
  selected.value = alarms.value[0].id
  if (page.value !== 'run' && page.value !== 'manual') go(status.value?.mode === 'manual' ? 'manual' : 'run')
}

function interceptLinks(event: MouseEvent) {
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
  const link = (event.target as Element | null)?.closest<HTMLAnchorElement>('a[data-nav]')
  if (!link) return
  event.preventDefault()
  go(link.dataset.nav as Page)
}

onMounted(() => {
  document.addEventListener('click', interceptLinks)
  void refresh()
  timer = setInterval(() => {
    wallTime.value = Date.now()
    void refresh()
  }, 700)
  ipcAgvTimer = setInterval(refreshIpcAgv, 1500)
})

onUnmounted(() => {
  document.removeEventListener('click', interceptLinks)
  clearInterval(timer)
  clearInterval(ipcAgvTimer)
  clearTimeout(noticeTimer)
  clearTimeout(ipcStopTimer)
  poll?.abort()
  ipcAgvPoll?.abort()
})
</script>

<template>
  <div class="app-shell">
    <header class="top-bar" :class="{ 'has-ipc-stop': showIpcStop }">
      <div class="top-inner">
        <a href="/" data-nav="run" class="brand" aria-label="Anodizing line, Run page">
          <span class="brand-mark" aria-hidden="true"><i></i><i></i><i></i></span>
          <span>Anodizing line</span>
        </a>

        <nav class="page-nav" aria-label="Pages">
          <a
            v-for="item in NAV"
            :key="item"
            :href="item === 'run' ? '/' : `/${item}`"
            :data-nav="item"
            :class="{ 'is-current': page === item, 'is-mode': !!PAGE_MODE[item], 'mode-active': status?.mode === PAGE_MODE[item] }"
            :aria-current="page === item ? 'page' : undefined"
          >
            <span class="nav-icon" aria-hidden="true"><AgvMark v-if="item === 'agv'" /><template v-else>{{ { run: '▶', manual: '✋', recipes: '☰', settings: '⚙' }[item] }}</template></span>
            {{ item === 'agv' && usesIpcAgv ? 'AGV status' : TITLES[item] }}
            <span v-if="PAGE_MODE[item] && status?.mode === PAGE_MODE[item]" class="nav-mode" title="Current line mode">mode</span>
          </a>
        </nav>

        <button v-if="showIpcStop" type="button" class="ipc-stop-button"
          :disabled="ipcStopState === 'sending'" @click="stopIpcAgv">
          <span class="stop-mark" aria-hidden="true"></span>{{ status?.production?.supported ? 'Line Stop' : 'AGV Stop' }}
        </button>
        <dl v-if="status" class="top-status" aria-label="Line status">
          <div class="status-tile" :class="{ caution: !freshData }">
            <dt>Tank PLC</dt>
            <dd>
              <strong><i class="dot" aria-hidden="true"></i>{{ plcLabel }}</strong>
              <small>{{ status.production ? 'IPC Gateway · ' : '' }}{{ freshData ? 'Readings up to date' : age ? `Last good reading ${age}` : 'Awaiting PLC data' }}</small>
            </dd>
          </div>
          <div class="status-tile" :class="{
            caution: !connected || (usesIpcAgv && !ipcAgv?.fresh),
            moving: connected && (usesIpcAgv ? ipcAgv?.motion === 'moving' : status.agv.moving),
          }">
            <dt><AgvMark tone="light" />AGV</dt>
            <dd v-if="usesIpcAgv">
              <strong><ChargerMark v-if="agvAtCharger" active /><i v-else class="dot" aria-hidden="true"></i>{{ ipcAgvLabel }}</strong>
              <small v-if="connected">
                <template v-if="agvAtCharger || ipcAgv?.tank != null">Station #{{ ipcAgv?.station }}</template><template v-else>IPC feedback</template>
                <template v-if="ipcAgv?.motion === 'stopped'"> · Stopped</template><template v-else-if="ipcAgv?.motion === 'moving'"> · Moving</template>
              </small>
            </dd>
            <dd v-else-if="connected && status.agv.moving && status.agv.destination !== null">
              <strong><i class="dot" aria-hidden="true"></i>Moving to {{ placeShort(status.agv.destination) }}</strong>
              <small>{{ status.agv.station !== null ? `Last confirmed at ${placeShort(status.agv.station)}` : 'Departure station unavailable' }}</small>
            </dd>
            <dd v-else-if="status.agv.station !== null">
              <strong v-if="connected && status.agv.stationConfirmed"><ChargerMark v-if="agvAtCharger" active /><i v-else class="dot" aria-hidden="true"></i>At {{ status.agv.station === CHARGER ? 'charger' : `tank #${status.agv.station}` }}</strong>
              <strong v-else><i class="dot" aria-hidden="true"></i>Last seen at {{ placeShort(status.agv.station) }}</strong>
              <small v-if="connected && !status.agv.stationConfirmed">Stopped between stations</small>
              <small v-else>{{ tankName(status.agv.station) }}</small>
            </dd>
            <dd v-else>
              <strong>Station unavailable</strong>
              <small>{{ status.mockStationVisit ? 'Mock station visit' : 'See AGV jog for link status' }}</small>
            </dd>
          </div>
          <div class="status-tile" :class="{ alarm: freshData && alarms.length > 0, caution: !freshData || alarmsIncomplete }">
            <dt>{{ status.simulation ? 'Alarms' : 'Tank alarms' }}</dt>
            <dd>
              <component
                :is="freshData && alarms.length ? 'button' : 'span'"
                :type="freshData && alarms.length ? 'button' : undefined"
                class="alarm-summary"
                @click="selectFirstAlarm"
              >
                <strong><i class="dot" aria-hidden="true"></i>{{ freshData ? alarms.length ? `${alarms.length} active` : alarmsIncomplete ? 'Incomplete' : 'None' : '—' }}</strong>
                <small>{{ !freshData ? 'Fresh PLC data required' : alarms.length ? alarms[0].alarm : alarmsIncomplete ? 'Some alarm readings unavailable' : 'No tank alarms reported' }}</small>
              </component>
            </dd>
          </div>
        </dl>
        <dl v-else class="top-status is-loading" aria-label="Line status">
          <div v-for="label in ['Tank PLC', 'AGV', 'Alarms']" :key="label" class="status-tile">
            <dt><AgvMark v-if="label === 'AGV'" tone="light" />{{ label }}</dt>
            <dd><strong>—</strong><small>Connecting…</small></dd>
          </div>
        </dl>
        <div v-if="status || readOnlyPreview" class="console-tile" :class="{ 'is-live': liveConsole }" role="group" aria-label="Console">
          <span class="console-head">
          <span class="console-label">Console</span>
          <nav v-if="modeSwitchHref" class="console-mode-switch" aria-label="Operator consoles">
            <component v-for="item in CONSOLE_MODES" :key="item.id" :is="item.id === consoleMode ? 'span' : 'a'"
              :href="item.id === consoleMode ? undefined : modeSwitchHref"
              :aria-current="item.id === consoleMode ? 'true' : undefined"
              :class="{ 'is-supervised': item.id === 'supervised' }">
              {{ item.label }}
            </component>
          </nav>
          <a v-else-if="status?.simulation && !readOnlyPreview" href="/settings" data-nav="settings" class="console-name"
            title="Simulation controls are on the Settings page"><i class="console-dot" aria-hidden="true"></i>{{ consoleName }}</a>
          <strong v-else class="console-name"><i class="console-dot" aria-hidden="true"></i>{{ consoleName }}</strong>
          </span>
          <small role="status">{{ consoleDetail }}</small>
        </div>
        <div v-else class="console-tile" role="group" aria-label="Console">
          <span class="console-head"><span class="console-label">Console</span></span>
          <small>Connecting…</small>
        </div>
      </div>
    </header>

    <div class="page-body">
      <div v-if="pendingArmJob && !armDialogJob" class="banner banner-caution mode-banner">
        <span>{{ placeName(pendingArmJob.tank) }} is waiting for Arm.</span>
        <button type="button" class="button secondary" @click="reopenArmDialog">
          Open Arm dialog
        </button>
      </div>
      <OnsiteArm v-if="armDialogJob"
        :key="armDialogJob.jobId" :job="armDialogJob" :destination="placeName(armDialogJob.tank)"
        :enabled="showOnsiteArm" :onsite-url="onsiteArmUrl"
        :connected="connected" :confirm-arm="confirmOnsiteArm"
        :show-stop="showIpcStop" :stop-sending="ipcStopState === 'sending'"
        @dismiss="dismissArmDialog" @stop="stopFromArmDialog" />

      <main v-if="page === 'agv'" class="page agv-page">
        <AgvTelemetry v-if="usesIpcAgv" :device="ipcAgv" :unavailable="ipcAgvError" />
        <JobGatewayStatusPanel
          :request="requestJobGateway"
          :live-agv="usesIpcAgv ? ipcAgv ?? null : undefined"
          :station-visit="status?.stationVisitTest"
          :test-disabled="controlsDisabled"
          @test-visit="command({ action: 'test-station-visit' })"
        />
        <AgvControls v-if="status && !usesIpcAgv" :request="requestAgv" :read-only="readOnlyPreview" />
      </main>

      <main v-else-if="!status" class="page">
        <p class="banner banner-alert" role="status">Connecting to the line service…</p>
      </main>

      <main v-else class="page" :class="`page-${page}`">
        <h1 class="sr-only">{{ TITLES[page] }}</h1>

        <p v-if="modeMismatch" class="banner banner-caution mode-banner" role="status">
          <span>The line is in <strong>{{ status.mode === 'automatic' ? 'Automatic' : 'Manual' }}</strong>.
            {{ page === 'manual' ? 'Switch to Manual to use manual controls.' : 'Switch to Automatic to run a recipe.' }}</span>
          <button type="button" class="button secondary" :disabled="controlsDisabled" @click="switchMode(pageMode!)">
            Switch line to {{ pageMode === 'manual' ? 'Manual' : 'Automatic' }}
          </button>
          <small v-if="active">Available once the current run or AGV move finishes.</small>
        </p>

        <div v-if="page === 'run' && (tank || selected === CHARGER)" class="run-page">
          <DryRunBar
            v-if="dryRecipe"
            class="area-bar"
            :status="runStatus!"
            :recipe="dryRecipe"
            :connected="connected"
            :disabled="controlsDisabled || testRunning"
            :stop-disabled="!showIpcStop || ipcStopState === 'sending'"
            :command="command"
            @select="id => selected = id"
            @stop="stopIpcAgv"
          />
          <RunBar
            v-else
            class="area-bar"
            :status="runStatus!"
            :connected="connected"
            :busy="busy || readOnlyPreview"
            :disabled="controlsDisabled || testRunning"
            :command="runCommand"
            :view="status.recipeTest ? runView : undefined"
            :test-estimate="matchingTest?.estimate"
            :test-start="liveAgvStart"
            @select="id => selected = id"
            @view="view => runView = view"
          >
            <template v-if="status.production && !testing" #production>
              <ProductionControls :status="status" :connected="connected" :disabled="controlsDisabled || testRunning"
                :stop-disabled="!showIpcStop || ipcStopState === 'sending'" @command="command" @stop="stopIpcAgv" />
            </template>
          </RunBar>
          <TrackMap class="area-map" :class="{ 'is-test': testing }" :status="runStatus!" :selected="selected" :connected="connected"
            :live-travel="runStatus?.agvSource ? ipcTracking.travel : null" animate-travel
            :title="dryRecipe ? 'Dry run map' : testing ? 'Test run map · Simulation' : status.agvSource && status.simulation ? 'Simulated line map' : 'Line map'"
            :hint="testing ? 'Simulated AGV and timers. The live line, PLC and AGV are not affected.' : ''"
            @select="id => selected = id" />
          <ChargerPanel v-if="selected === CHARGER" class="area-side" :status="runStatus!" :connected="connected" :disabled="controlsDisabled"
            :occupied="docked(runStatus)" :location-known="chargerLocationKnown(runStatus!)"
            :battery="runStatus?.agvSource ? agvBattery : null" @command="command" />
          <TankPanel v-else-if="runTank" class="area-side" :tank="runTank" :status="runStatus!" :disabled="controlsDisabled"
            :test-run="testing" @command="command" />
        </div>

        <div v-else-if="page === 'manual' && (tank || selected === CHARGER)" class="manual-page">
          <TrackMap
            class="area-map"
            :status="status"
            :selected="selected"
            :connected="connected"
            :live-travel="ipcTracking.travel"
            :show-recipe="false"
            :title="status.simulation ? 'Manual control' : 'Tank monitor'"
            :hint="status.simulation && !usesIpcAgv ? 'Select any tank or the charging station to access its controls, PLC settings, and AGV move command.' : 'Select any tank to view its PLC readings and equipment status.'"
            animate-travel
            @select="id => selected = id"
          >
            <template #actions>
              <a href="/agv" data-nav="agv" class="button ghost button-link">{{ usesIpcAgv ? 'AGV status' : 'AGV jog controls' }}</a>
            </template>
          </TrackMap>
          <ChargerPanel v-if="selected === CHARGER" class="area-side" :status="status" :connected="connected" :disabled="controlsDisabled"
            :occupied="agvAtCharger" :location-known="chargerLocationKnown(status)"
            :battery="agvBattery" :read-only-preview="readOnlyPreview" show-controls @command="command" />
          <TankPanel v-else-if="tank" class="area-side" :tank="tank" :status="status" :disabled="controlsDisabled" :check-plc="checkPlc" :read-only-preview="readOnlyPreview"
            show-controls @command="command">
            <template v-if="usesIpcAgv" #robot>
              <ProductionControls :status="status" :tank="tank.id" :connected="connected" :disabled="controlsDisabled"
                :stop-disabled="!showIpcStop || ipcStopState === 'sending'" @command="command" @stop="stopIpcAgv" />
            </template>
          </TankPanel>
        </div>

        <RecipesPage
          v-else-if="page === 'recipes'"
          :status="status"
          :connected="connected"
          :disabled="controlsDisabled || testRunning"
          :active="active"
          :test-running="testRunning"
          :command="command"
          :load-library="loadLibrary"
        />

        <SettingsPage
          v-else-if="page === 'settings'"
          :status="status"
          :connected="connected"
          :disabled="controlsDisabled"
          :active="active"
          :command="command"
        />
      </main>
    </div>

    <div class="toasts" aria-live="polite">
      <p v-if="ipcStopState" class="toast"
        :class="{ 'toast-alert': ipcStopState === 'unconfirmed', 'toast-success': ipcStopState === 'confirmed', 'toast-info': ipcStopState === 'sending' || ipcStopState === 'waiting' }"
        :role="ipcStopState === 'unconfirmed' ? 'alert' : 'status'">
        <span>{{ IPC_STOP_MESSAGES[ipcStopState] }}</span>
        <button v-if="ipcStopState === 'confirmed' || ipcStopState === 'unconfirmed'" type="button" class="toast-close"
          aria-label="Dismiss AGV Stop notice" @click="ipcStopState = undefined">✕</button>
      </p>
      <p v-if="!connected && status" class="toast toast-alert" role="status">Line service disconnected. Showing the last received status.</p>
      <p v-if="error" class="toast toast-alert" role="alert">
        <span>{{ error }}</span>
        <button type="button" class="toast-close" aria-label="Dismiss" @click="error = ''">✕</button>
      </p>
      <p v-if="notice" class="toast" :class="notice.arrival ? 'toast-success' : 'toast-info'" role="status">
        <span>{{ notice.message }}</span>
        <button v-if="notice.arrival" type="button" class="toast-close" aria-label="Dismiss arrival notification" @click="notice = undefined">✕</button>
      </p>
    </div>
  </div>
</template>
