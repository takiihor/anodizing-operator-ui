import assert from 'node:assert/strict'
import test from 'node:test'
import { atChargingStation, emptyTracking, estimatedProgress, movingDestination, updateTracking } from '../src/agvTravel.ts'

const arrival = tank => ({ fresh: true, arrived: true, tank, motion: 'stopped', targetTank: tank })
const moving = { fresh: true, arrived: false, tank: null, motion: 'moving', targetTank: 2 }

test('the charging station is occupied only with a fresh, confirmed Station 1 arrival', () => {
  const chargingArrival = { ...arrival(null), station: 1 }
  assert.equal(atChargingStation(chargingArrival), true)
  assert.equal(atChargingStation({ ...chargingArrival, arrived: false }), false)
  assert.equal(atChargingStation({ ...chargingArrival, fresh: false }), false)
  assert.equal(atChargingStation({ ...arrival(1), station: 2 }), false)
})

test('consecutive confirmed arrivals put the marker at the latest tank immediately', () => {
  const first = updateTracking(emptyTracking, arrival(1), 0)
  assert.deepEqual(updateTracking(first, arrival(2), 1500), { lastTank: 2, travel: null })
})

test('an estimate waits short of the destination until the arrival report ends it', () => {
  const first = updateTracking(emptyTracking, arrival(1), 0)
  const enRoute = updateTracking(first, moving, 1500)
  assert.equal(estimatedProgress(enRoute.travel, 12000), 0.9)
  assert.deepEqual(updateTracking(enRoute, arrival(2), 12001), { lastTank: 2, travel: null })
})

test('a fresh mapped target is visible before the first known position', () => {
  assert.equal(movingDestination(moving), 2)
  assert.deepEqual(updateTracking(emptyTracking, moving, 0), { lastTank: null, travel: null })
  assert.equal(movingDestination(arrival(2)), null)
  assert.equal(movingDestination({ ...moving, targetTank: null }), null)
  assert.equal(movingDestination({ ...moving, fresh: false }), null)
})
