<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, useId } from 'vue'
import type { MockStationVisit } from './types'

const props = defineProps<{
  job: NonNullable<MockStationVisit['job']>
  destination: string
  enabled: boolean
  onsiteUrl?: string
  connected: boolean
  confirmArm: (jobId: string, operator: string, key: string) => Promise<unknown>
  showStop: boolean
  stopSending: boolean
}>()
const emit = defineEmits<{ dismiss: []; stop: [] }>()

const operator = ref('')
const key = ref('')
const confirmed = ref(false)
const sending = ref(false)
const requested = ref(false)
const error = ref('')
const dialog = ref<HTMLDialogElement>()
const headingId = useId()
const pending = computed(() => props.job.state === 'waiting_for_arm' ? props.job.arm : undefined)

onMounted(() => dialog.value?.showModal())
onBeforeUnmount(() => dialog.value?.close())

function dismiss() {
  if (!sending.value) emit('dismiss')
}

async function submit() {
  const arm = pending.value
  if (!arm || !props.enabled || sending.value || requested.value || !props.connected || arm.remainingSeconds <= 0
      || !confirmed.value || !operator.value.trim() || !key.value.trim()) return
  sending.value = true
  error.value = ''
  const credential = key.value
  key.value = ''
  confirmed.value = false
  try {
    await props.confirmArm(props.job.jobId, operator.value, credential)
    requested.value = true
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : 'Could not confirm Arm. Check the AGV and visit status.'
  } finally {
    sending.value = false
  }
}
</script>

<template>
  <dialog ref="dialog" class="panel onsite-arm" :aria-labelledby="headingId" @cancel.prevent="dismiss">
    <div class="onsite-arm-heading">
      <h2 :id="headingId">Arm AGV for {{ destination }}</h2>
      <template v-if="pending">
        <p class="hint">IPC control held by <strong>{{ pending.owner }}</strong> · {{ pending.remainingSeconds }} s remaining</p>
        <p v-if="enabled">The AGV may start moving after you confirm.</p>
      </template>
    </div>
    <p v-if="job.state === 'claiming'" role="status">Requesting IPC control…</p>
    <p v-else-if="!pending" role="status">{{ job.message || 'This move is no longer waiting for Arm.' }}</p>
    <p v-else-if="!enabled">
      Open the Operator UI in the browser on the production-line Operator PC to continue.
      <code v-if="onsiteUrl" class="onsite-url">{{ onsiteUrl }}</code>
    </p>
    <p v-else-if="requested" role="status">Arm request sent. Waiting for IPC confirmation…</p>
    <form v-else autocomplete="off" @submit.prevent="submit">
      <label>
        Operator name
        <input v-model="operator" required maxlength="80" :disabled="sending" />
      </label>
      <label>
        On-site operator key
        <input v-model="key" type="password" required maxlength="512" autocomplete="off" :disabled="sending" />
      </label>
      <label class="arm-confirmation">
        <input v-model="confirmed" type="checkbox" required :disabled="sending" />
        <span>I am at the e-stop, the arm is folded, and the path and tank equipment are clear.</span>
      </label>
      <button class="button primary" type="submit"
        :disabled="sending || !connected || pending.remainingSeconds <= 0 || !confirmed || !operator.trim() || !key.trim()">
        {{ sending ? 'Requesting Arm…' : 'Confirm and Arm' }}
      </button>
      <p v-if="error" class="arm-error" role="alert">{{ error }}</p>
    </form>
    <div class="arm-dialog-actions">
      <button v-if="showStop" type="button" class="ipc-stop-button" :disabled="stopSending" @click="$emit('stop')">
        <span class="stop-mark" aria-hidden="true"></span>AGV Stop
      </button>
      <button type="button" class="button secondary" autofocus :disabled="sending" @click="dismiss">Close</button>
    </div>
  </dialog>
</template>

<style scoped>
.onsite-arm {
  width: min(540px, calc(100vw - 32px));
  max-height: calc(100dvh - 32px);
  margin: auto;
  padding: 20px;
  color: var(--ink);
  border-color: var(--accent);
}
.onsite-arm[open] { display: grid; gap: 14px; }
.onsite-arm::backdrop { background: rgb(18 28 43 / .58); }
.onsite-arm h2 { font-size: 1.25rem; }
.onsite-arm-heading { display: grid; gap: 6px; }
.onsite-url { display: block; margin-top: 6px; overflow-wrap: anywhere; }
form { display: grid; gap: 12px; }
label { display: grid; gap: 4px; font-size: .85rem; font-weight: 650; }
input:not([type="checkbox"]) {
  width: 100%;
  min-width: 0;
  min-height: 40px;
  padding: 6px 9px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--surface);
  color: var(--ink);
  font: inherit;
}
.arm-confirmation { display: flex; align-items: center; min-height: 40px; }
.arm-confirmation input { width: 18px; height: 18px; flex: none; margin: 0 4px 0 0; }
.arm-error { color: var(--danger, #9f2222); }
.arm-dialog-actions { display: flex; justify-content: flex-end; align-items: center; gap: 12px; flex-wrap: wrap; }
.arm-dialog-actions .ipc-stop-button { width: auto; height: 42px; margin-right: auto; }
</style>
