import assert from 'node:assert/strict'
import test from 'node:test'
import { atChargingStation, bodyHeading, CHARGER, confirmedAgvArrival, emptyTracking, estimatedProgress, movingDestination, parkedHeading, placeName, placeShort, simulatedTravelPose, updateTracking } from '../src/agvTravel.ts'

const arrival = tank => ({ fresh: true, arrived: true, tank, motion: 'stopped', targetTank: tank })
const moving = { fresh: true, arrived: false, tank: null, motion: 'moving', targetTank: 2 }

test('simulated arrival confirms the requested tank once and only after stopping', () => {
  const journey = { simulation: true, agv: { station: 7, stationConfirmed: false, destination: 8, moving: true } }
  const stopped = { simulation: true, agv: { station: 8, stationConfirmed: true, destination: null, moving: false } }
  assert.deepEqual(confirmedAgvArrival(journey, stopped), { tank: 8, test: false })
  assert.equal(confirmedAgvArrival(undefined, stopped), undefined)
  assert.equal(confirmedAgvArrival(stopped, stopped), undefined)
  assert.equal(confirmedAgvArrival(journey, { ...stopped, agv: { ...stopped.agv, station: 9 } }), undefined)
  assert.equal(confirmedAgvArrival(journey, { ...stopped, agv: { ...stopped.agv, moving: true } }), undefined)
  assert.equal(confirmedAgvArrival(journey, { ...stopped, agv: { ...stopped.agv, stationConfirmed: false } }), undefined)
})

test('IPC arrival requires a completed job and distinguishes mock visits', () => {
  const line = { simulation: false, agvSource: 'ipc-gateway', agv: { destination: null } }
  const job = { jobId: 'visit-1', tank: 10, state: 'running' }
  const previous = { ...line, stationVisit: { job } }
  const done = { ...line, stationVisit: { job: { ...job, state: 'done' } } }
  assert.deepEqual(confirmedAgvArrival(previous, done), { tank: 10, test: false })
  assert.equal(confirmedAgvArrival(undefined, done), undefined)
  assert.equal(confirmedAgvArrival(done, done), undefined)
  assert.equal(confirmedAgvArrival(previous, { ...line, stationVisit: { job: { ...job, state: 'unknown' } } }), undefined)
  assert.deepEqual(confirmedAgvArrival(line, { ...line, stationVisitTest: done.stationVisit }), { tank: 10, test: true })
})

test('simulated AGV holds its position at each corner until it finishes the turn', () => {
  const lower = { x: 0, y: 20 }
  const upper = { x: 0, y: 0 }
  const tank7 = { x: 10, y: 20 }
  const tank8 = { x: 0, y: 10 }
  const tank9 = { x: 0, y: 10 }
  const tank10 = { x: 10, y: 0 }
  for (const [points, degrees, initialHeading] of [
    [[tank7, lower, tank8], 90, 180], [[tank9, upper, tank10], 90, -90],
    [[tank10, upper, tank9], -90, 180], [[tank8, lower, tank7], -90, 90],
  ]) {
    const [start, corner, destination] = points
    const pose = progress => simulatedTravelPose(points, [degrees], 1800, 800, progress)
    assert.deepEqual(pose(0), { ...start, heading: initialHeading, turn: 0 })
    assert.deepEqual(pose(.5), { ...corner, heading: initialHeading + degrees / 2, turn: degrees })
    assert.deepEqual(pose(1), { ...destination, heading: initialHeading + degrees, turn: 0 })
  }
})

test('a trip past both corners spins in place at each corner, right going up the line and left coming back', () => {
  const tank3 = { x: 20, y: 20 }
  const lower = { x: 0, y: 20 }
  const upper = { x: 0, y: 0 }
  const tank12 = { x: 20, y: 0 }
  // Three equal 1000 ms legs with a 300 ms spin at each corner.
  const at = (points, turns, ms) => simulatedTravelPose(points, turns, 3600, 300, ms / 3600)
  const close = (actual, expected) => {
    for (const key of Object.keys(expected)) assert.ok(Math.abs(actual[key] - expected[key]) < 1e-9, `${key}: ${actual[key]} ≠ ${expected[key]}`)
  }

  const outbound = [tank3, lower, upper, tank12]
  close(at(outbound, [90, 90], 500), { x: 10, y: 20, heading: 180, turn: 0 })
  close(at(outbound, [90, 90], 1150), { ...lower, heading: 225, turn: 90 })
  close(at(outbound, [90, 90], 1800), { x: 0, y: 10, heading: 270, turn: 0 })
  close(at(outbound, [90, 90], 2450), { ...upper, heading: 315, turn: 90 })
  close(at(outbound, [90, 90], 3600), { ...tank12, heading: 360, turn: 0 })

  const inbound = [tank12, upper, lower, tank3]
  close(at(inbound, [-90, -90], 500), { x: 10, y: 0, heading: 180, turn: 0 })
  close(at(inbound, [-90, -90], 1150), { ...upper, heading: 135, turn: -90 })
  close(at(inbound, [-90, -90], 1800), { x: 0, y: 10, heading: 90, turn: 0 })
  close(at(inbound, [-90, -90], 2450), { ...lower, heading: 45, turn: -90 })
  close(at(inbound, [-90, -90], 3600), { ...tank3, heading: 0, turn: 0 })
})

test('the AGV reverses down the line without turning around and spins the specified way at each corner', () => {
  const corner = { 7: { x: 0, y: 20 }, 9: { x: 0, y: 0 } }
  const point = { 7: { x: 10, y: 20 }, 8: { x: 0, y: 10 }, 9: { x: 0, y: 10 }, 10: { x: 10, y: 0 } }
  const normal = degrees => ((degrees % 360) + 360) % 360
  // Positive is clockwise from above: a right spin.
  for (const [from, to, spin] of [[7, 8, 90], [9, 10, 90], [10, 9, -90], [8, 7, -90]]) {
    const points = [point[from], corner[Math.min(from, to) === 7 ? 7 : 9], point[to]]
    const body = progress => {
      const pose = simulatedTravelPose(points, [spin], 1800, 800, progress)
      return bodyHeading(pose.heading, to > from)
    }
    assert.equal(normal(body(0)), parkedHeading(from), `${from}→${to} departs facing as parked`)
    assert.equal(normal(body(1)), parkedHeading(to), `${from}→${to} arrives facing as parked`)
    assert.equal(normal(body(.5) - body(0)), normal(spin / 2), `${from}→${to} spins ${spin > 0 ? 'right' : 'left'}`)
  }
  // Going back the way it came keeps the same orientation: no 180° turn at the tank.
  assert.equal(normal(bodyHeading(180 + 90, true)), normal(bodyHeading(90, false)))
})

test('Charging station 1 is named in messages and the AGV keeps facing up the line there', () => {
  assert.equal(placeName(CHARGER), 'Charging station 1')
  assert.equal(placeName(7), 'Tank #7')
  assert.equal(placeShort(CHARGER), 'charger')
  assert.equal(placeShort(12), '#12')
  // The charger is the low end of the line: the AGV reverses in and drives forward out, facing west.
  assert.equal(parkedHeading(CHARGER), parkedHeading(1))
  assert.equal(bodyHeading(0, false), parkedHeading(CHARGER))
  assert.equal(bodyHeading(180, true), parkedHeading(CHARGER))
})

test('a live AGV heading for Station 1 is shown travelling to the charger', () => {
  const toCharger = { fresh: true, arrived: false, tank: null, motion: 'moving', targetTank: null, targetStation: 1, signals: { mode: 2 } }
  assert.equal(movingDestination(toCharger), CHARGER)
  assert.equal(movingDestination({ ...toCharger, targetStation: 7 }), null)
  assert.equal(movingDestination({ ...toCharger, motion: 'stopped' }), null)
  assert.equal(movingDestination({ ...toCharger, signals: { mode: 0 } }), null)
  const atTankOne = updateTracking(emptyTracking, arrival(1), 0)
  const enRoute = updateTracking(atTankOne, toCharger, 100)
  assert.deepEqual([enRoute.travel.from, enRoute.travel.to], [1, CHARGER])
  assert.deepEqual(updateTracking(enRoute, { ...arrival(null), station: 1 }, 5000), { lastPosition: CHARGER, travel: null })
})

test('a live AGV can start an estimate from the last confirmed arrival at the charger', () => {
  const docked = updateTracking(emptyTracking, { ...arrival(null), station: 1 }, 0)
  const enRoute = updateTracking(docked, moving, 100)
  assert.deepEqual([enRoute.travel.from, enRoute.travel.to], [CHARGER, 2])
  assert.deepEqual(updateTracking(enRoute, { ...moving, fresh: false }, 5000), emptyTracking)
})

test('the charging station is occupied only with a fresh, confirmed Station 1 arrival', () => {
  const chargingArrival = { ...arrival(null), station: 1 }
  assert.equal(atChargingStation(chargingArrival), true)
  assert.equal(atChargingStation({ ...chargingArrival, arrived: false }), false)
  assert.equal(atChargingStation({ ...chargingArrival, fresh: false }), false)
  assert.equal(atChargingStation({ ...arrival(1), station: 2 }), false)
})

test('consecutive confirmed arrivals put the marker at the latest tank immediately', () => {
  const first = updateTracking(emptyTracking, arrival(1), 0)
  assert.deepEqual(updateTracking(first, arrival(2), 1500), { lastPosition: 2, travel: null })
})

test('an estimate waits short of the destination until the arrival report ends it', () => {
  const first = updateTracking(emptyTracking, arrival(1), 0)
  const enRoute = updateTracking(first, moving, 1500)
  assert.equal(estimatedProgress(enRoute.travel, 12000), 0.9)
  assert.deepEqual(updateTracking(enRoute, arrival(2), 12001), { lastPosition: 2, travel: null })
})

test('a fresh mapped target is visible before the first known position', () => {
  assert.equal(movingDestination(moving), 2)
  assert.deepEqual(updateTracking(emptyTracking, moving, 0), { lastPosition: null, travel: null })
  assert.equal(movingDestination(arrival(2)), null)
  assert.equal(movingDestination({ ...moving, targetTank: null }), null)
  assert.equal(movingDestination({ ...moving, fresh: false }), null)
})
