import type { GatewayAgvFeedback } from './types'

export interface LiveAgvTravel {
  from: number
  to: number
  startedAt: number
  durationMs: number
}

export interface AgvTracking {
  lastTank: number | null
  travel: LiveAgvTravel | null
}

export const emptyTracking: AgvTracking = { lastTank: null, travel: null }
export const MAX_ESTIMATED_PROGRESS = 0.9
export const CHARGING_STATION = 1

export function atChargingStation(feedback: GatewayAgvFeedback | null | undefined) {
  return feedback?.fresh === true && feedback.arrived && feedback.station === CHARGING_STATION
}

export function estimatedProgress(travel: LiveAgvTravel, now: number) {
  const elapsed = Math.max(0, now - travel.startedAt)
  return MAX_ESTIMATED_PROGRESS * Math.min(1, elapsed / travel.durationMs)
}

export function movingDestination(feedback: GatewayAgvFeedback | null | undefined) {
  return feedback?.fresh && feedback.motion === 'moving' ? feedback.targetTank ?? null : null
}

export function updateTracking(previous: AgvTracking, feedback: GatewayAgvFeedback | null, now: number): AgvTracking {
  if (!feedback?.fresh) return emptyTracking

  const { lastTank, travel } = previous
  if (feedback.arrived) return { lastTank: feedback.tank, travel: null }

  const target = movingDestination(feedback)
  if (lastTank !== null && target !== null && target !== lastTank) {
    if (travel?.from === lastTank && travel.to === target) return previous
    return { lastTank, travel: {
      from: lastTank, to: target, startedAt: now, durationMs: Math.min(16000, 2800 + 1200 * Math.abs(target - lastTank)),
    } }
  }
  return { lastTank, travel: null }
}
