import { onScopeDispose, shallowRef } from 'vue'
import type { GatewayAgvFeedback } from './types'

// Match DEVICE_FRESH_SECONDS in the IPC gateway client.
const MAX_AGE_MS = 5000

export function useAgvFeedback() {
  const feedback = shallowRef<GatewayAgvFeedback | null>()
  let expiry: ReturnType<typeof setTimeout> | undefined

  function receive(report: GatewayAgvFeedback | null | undefined) {
    clearTimeout(expiry)
    feedback.value = report
    if (!report?.fresh) return
    const { connected, statusAge } = report

    function expire() {
      feedback.value = {
        connected, statusAge, fresh: false,
        station: null, tank: null, arrived: false, targetStation: null, targetTank: null,
        motion: 'unknown', speed: null, fault: null, signals: {},
      }
    }

    if (statusAge == null || !Number.isFinite(statusAge) || statusAge < 0 || statusAge * 1000 >= MAX_AGE_MS) {
      expire()
    } else {
      expiry = setTimeout(expire, Math.ceil(MAX_AGE_MS - statusAge * 1000))
    }
  }

  onScopeDispose(() => clearTimeout(expiry))
  return { feedback, receive }
}
