import assert from 'node:assert/strict'
import test from 'node:test'
import { effectScope } from 'vue'
import { useAgvFeedback } from '../src/useAgvFeedback.ts'

const report = {
  fresh: true, connected: true, statusAge: 4.9, station: 2, tank: 1, arrived: true,
  targetStation: 3, targetTank: 2, motion: 'stopped', speed: 0, fault: 0, signals: { battery_percent: 80 },
}

function setup(t) {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const scope = effectScope()
  t.after(() => scope.stop())
  return scope.run(useAgvFeedback)
}

test('feedback expires at five seconds of report age while the next poll is pending', t => {
  const { feedback, receive } = setup(t)
  receive(report)
  t.mock.timers.tick(99)
  assert.equal(feedback.value.fresh, true)
  t.mock.timers.tick(1)
  assert.deepEqual(feedback.value, {
    fresh: false, connected: true, statusAge: 4.9, station: null, tank: null, arrived: false,
    targetStation: null, targetTank: null, motion: 'unknown', speed: null, fault: null, signals: {},
  })
})

test('new feedback replaces the pending expiry and a disconnected poll cancels it', t => {
  const { feedback, receive } = setup(t)
  receive(report)
  t.mock.timers.tick(50)
  receive({ ...report, statusAge: 1 })
  t.mock.timers.tick(100)
  assert.equal(feedback.value.fresh, true)
  receive(null)
  t.mock.timers.tick(5000)
  assert.equal(feedback.value, null)
})
