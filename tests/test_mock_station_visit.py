from contextlib import contextmanager
import json
from threading import Event, Thread
from time import monotonic, sleep, time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from backend.job_gateway import GatewayAgvMonitor, JobGatewayUnavailable, MockStationVisit, SupervisedStationVisit, running_mock_ipc
from backend.job_gateway.mock_ipc import MockIPC
from backend.job_gateway.operator_arm import OperatorArm
from backend.server import ONSITE_ARM_PATH, Server


class RecordedIPC(MockIPC):
    def __init__(self):
        super().__init__()
        self.calls = []

    def request(self, method, path, body):
        self.calls.append((method, path, body))
        return super().request(method, path, body)


class SupervisedIPC(RecordedIPC):
    """Serve installed IPC response shapes over loopback without a device adapter."""

    def __init__(self, battery=90, station=1):
        super().__init__()
        self.allow_arm = Event()
        self.window_open = True
        self.battery = battery
        self.station = station

    def request(self, method, path, body):
        reply = super().request(method, path, body)
        if method == 'GET' and path == '/v1/health':
            reply.update(simulated=False, motion_enabled=False, manual_travel_until=time() + 60 if self.window_open else 0,
                         manual_travel_min_battery=20, manual_travel_missing_evidence=False,
                         manual_travel_isolated_track=True)
        return reply

    def _status(self, now, job_id):
        reply = super()._status(now, job_id)
        reply.update(device={'connected': True, 'stale': False, 'status_age_s': .1, 'status': {
            'mode': 2, 'current_station': self.station, 'station_arrival': True, 'max_stations': 9,
            'actual_speed_m_h': 0, 'stopped': True, 'obstacle_stop': False,
            'fault_code': 0, 'battery_percent': self.battery,
        }})
        if not self.allow_arm.is_set():
            reply.update(armed=False, armed_for=None)
        reply['module_attestation'] = {'owner': reply['owner'], 'remaining_s': 30} if reply['armed'] else None
        return reply


@contextmanager
def mock_console(gateway, *, live_gateway=None, supervised=False, onsite_arm=None):
    with Server(0, job_gateway=live_gateway or gateway,
                agv_controller=GatewayAgvMonitor(gateway) if supervised else None,
                mock_station_visit=MockStationVisit(gateway) if live_gateway is None and not supervised else None,
                supervised_station_visit=SupervisedStationVisit(gateway) if supervised else None,
                onsite_arm=onsite_arm,
                station_visit_test=MockStationVisit(gateway, repeatable=True) if live_gateway is not None else None) as server:
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        thread.start()
        try:
            def request(body=None, *, command_path='/api/line/command', same_origin=True):
                base = f'http://127.0.0.1:{server.server_port}'
                path = '/api/line/status' if body is None else command_path
                data = json.dumps(body).encode() if body is not None else None
                headers = {'X-Operator-Token': server.token, 'Content-Type': 'application/json'}
                if same_origin:
                    headers['Origin'] = base
                with urlopen(Request(base + path, data, headers), timeout=3) as response:
                    return json.load(response)
            yield request
        finally:
            server.shutdown()
            thread.join()


def follow(request, *, field='mockStationVisit', until_state=None):
    observed = set()
    until = monotonic() + 10
    while monotonic() < until:
        status = request()
        visit = status[field]
        observed.add(visit['job']['state'])
        if not visit['busy'] or visit['job']['state'] == until_state:
            return status, observed
        sleep(.05)
    raise AssertionError('The mock visit did not settle.')


class MockStationVisitTest(unittest.TestCase):
    def test_onsite_arm_authorizes_only_the_pending_lease(self):
        state = SupervisedIPC()
        native = {
            'module_arm_enrolled': True, 'executor_session': 'session', 'connection_id': 2,
            'connected': True, 'stale': False, 'executor_reachable': True, 'executor_control_compatible': True,
            'armed': False, 'arming': False, 'halt_pending': False, 'stop_unconfirmed': False,
            'recovery_required': False, 'stop_generation': -1,
        }
        arm = OperatorArm()
        with patch.object(arm, '_request', side_effect=[{'enrollment': 'test-enrollment'}, native,
                                                       {'enrollment': 'test-enrollment'}, native, {}]) as call, \
                running_mock_ipc(state) as gateway, mock_console(gateway, supervised=True, onsite_arm=arm) as request:
            request({'action': 'station-visit', 'tank': 2, 'confirmed': True})
            pending, _ = follow(request, field='stationVisit', until_state='waiting_for_arm')
            job = pending['stationVisit']['job']
            claim = gateway.status()
            native.update(owner=claim['owner'], module_lease_id='fixture-arm-review', executor_boot=claim['boot'])
            body = {'jobId': job['jobId'], 'operator': 'Test Operator', 'key': 'test-key', 'confirmed': True}
            for change, same_origin, code in (({}, False, 403), ({'confirmed': False}, True, 400),
                                               ({'jobId': 'old-job'}, True, 400), ({}, True, 400)):
                with self.assertRaises(HTTPError) as refused:
                    request({**body, **change}, command_path=ONSITE_ARM_PATH, same_origin=same_origin)
                with refused.exception as response:
                    self.assertEqual(response.code, code)
            self.assertEqual(call.call_count, 2, 'A changed stop generation must block the native Arm POST')
            self.assertFalse(any(path == '/v1/submit' for _, path, _ in state.calls))
            native['stop_generation'] = claim['stop_generation']
            self.assertEqual(request(body, command_path=ONSITE_ARM_PATH), {'requested': True})
            self.assertFalse(any(path == '/v1/submit' for _, path, _ in state.calls))
            state.allow_arm.set()
            finished, _ = follow(request, field='stationVisit')

        args, keywords = call.call_args
        self.assertEqual(args[:2], ('POST', '/api/agv'))
        self.assertEqual(args[3]['X-Operator-Enrollment'], 'test-enrollment')
        self.assertTrue(keywords['arm'])
        self.assertEqual(json.loads(args[2]), {
            'action': 'arm', 'armed': True, 'executor_boot': claim['boot'], 'executor_session': 'session',
            'stop_generation': claim['stop_generation'], 'connection_id': 2, 'executor_owner': claim['owner'],
            'module_attestation': {'confirmed': True, 'operator': 'Test Operator',
                                   'lease_id': native['module_lease_id'], 'owner': claim['owner']},
        })
        self.assertEqual(finished['stationVisit']['job']['state'], 'done')

    def test_stop_cancels_onsite_arm_during_enrollment(self):
        state = SupervisedIPC()
        enrolling, stopped = Event(), Event()

        def confirm(_binding, _operator, _key, still_pending):
            enrolling.set()
            stopped.wait(2)
            still_pending()
            self.fail('Arm must stay cancelled after AGV Stop')

        arm = Mock(confirm=confirm)
        with running_mock_ipc(state) as gateway, mock_console(gateway, supervised=True, onsite_arm=arm) as request:
            request({'action': 'station-visit', 'tank': 2, 'confirmed': True})
            pending, _ = follow(request, field='stationVisit', until_state='waiting_for_arm')
            result = []

            def request_arm():
                try:
                    request({'jobId': pending['stationVisit']['job']['jobId'], 'operator': 'Test Operator',
                             'key': 'test-key', 'confirmed': True}, command_path=ONSITE_ARM_PATH)
                except HTTPError as refused:
                    with refused:
                        result.append(refused.code)

            confirm_thread = Thread(target=request_arm, daemon=True)
            confirm_thread.start()
            try:
                self.assertTrue(enrolling.wait(2))
                self.assertTrue(request({'action': 'stop'}, command_path='/api/agv/command')['accepted'])
            finally:
                stopped.set()
                confirm_thread.join(3)
            finished, _ = follow(request, field='stationVisit')

        self.assertEqual(result, [400])
        self.assertEqual(finished['stationVisit']['job']['state'], 'cancelled')
        self.assertFalse(any(path == '/v1/submit' for _, path, _ in state.calls))

    def test_station_visit_test_uses_a_separate_mock_and_leaves_line_position_alone(self):
        live_gateway = Mock()
        state = RecordedIPC()
        with running_mock_ipc(state) as gateway, mock_console(gateway, live_gateway=live_gateway) as request:
            position = request()['agv']
            for _ in range(2):
                request({'action': 'test-station-visit'})
                arrived, _ = follow(request, field='stationVisitTest')
                self.assertEqual(arrived['stationVisitTest']['job']['state'], 'done')
                self.assertEqual(arrived['agv'], position)

        self.assertEqual(live_gateway.mock_calls, [])
        submits = [body for method, path, body in state.calls if method == 'POST' and path == '/v1/submit']
        self.assertEqual([job['params'] for job in submits], [{'station': 3}, {'station': 3}])
        self.assertEqual(len({job['job_id'] for job in submits}), 2)

    def test_tank_three_submits_one_station_visit_and_confirms_arrival(self):
        state = RecordedIPC()
        with running_mock_ipc(state) as gateway, mock_console(gateway) as request:
            self.assertEqual(request()['mode'], 'manual')
            with self.assertRaises(HTTPError) as unrelated:
                request({'action': 'move', 'tank': 4})
            self.assertEqual(unrelated.exception.code, 400)
            unrelated.exception.close()
            self.assertEqual(state.calls, [])

            with self.assertRaises(HTTPError) as unconfirmed:
                request({'action': 'station-visit', 'tank': 3})
            with unconfirmed.exception as response:
                self.assertEqual(response.code, 400)
            self.assertEqual(state.calls, [])

            started = request({'action': 'station-visit', 'tank': 3, 'confirmed': True})
            job_id = started['mockStationVisit']['job']['jobId']
            self.assertIsNone(started['agv']['station'])
            with self.assertRaises(HTTPError) as duplicate:
                request({'action': 'move', 'tank': 3})
            self.assertEqual(duplicate.exception.code, 400)
            duplicate.exception.close()
            arrived, phases = follow(request)

        self.assertTrue({'accepted', 'running', 'done'} <= phases)
        self.assertEqual(arrived['mockStationVisit']['job']['jobId'], job_id)
        self.assertEqual(arrived['agv'], {'station': 3, 'stationConfirmed': True, 'destination': None, 'moving': False})
        self.assertIsNone(arrived['manualTravel'])
        writes = [(path, body) for method, path, body in state.calls if method == 'POST']
        self.assertEqual(writes[0], ('/v1/claim', {}))
        self.assertEqual(writes[-1][0], '/v1/release')
        self.assertEqual([body['sequence'] for path, body in writes if path == '/v1/heartbeat'], list(range(1, state.sequence + 1)))
        self.assertGreaterEqual(state.sequence, 2)
        submits = [body for path, body in writes if path == '/v1/submit']
        lease = writes[-1][1]['lease_id']
        self.assertEqual(submits, [{'lease_id': lease, 'stop_generation': 1, 'job_id': job_id,
                                    'type': 'station_visit', 'version': 1, 'params': {'station': 3}}])
        self.assertIn(('GET', f'/v1/status?job_id={job_id}', {}), state.calls)
        self.assertNotIn(lease, json.dumps(arrived))

    def test_missing_submit_receipt_checks_same_job_without_resending(self):
        state = RecordedIPC()
        with running_mock_ipc(state) as gateway:
            send = gateway.request

            def drop_submit_receipt(method, path, body=None):
                reply = send(method, path, body)
                if method == 'POST' and path == 'submit':
                    raise JobGatewayUnavailable('Receipt lost in the test.')
                return reply

            with patch.object(gateway, 'request', side_effect=drop_submit_receipt), mock_console(gateway) as request:
                initial = request({'action': 'move', 'tank': 3})
                settled, _ = follow(request)
        self.assertEqual(settled['mockStationVisit']['job']['state'], 'done')
        self.assertEqual(settled['mockStationVisit']['job']['jobId'], initial['mockStationVisit']['job']['jobId'])
        self.assertEqual(sum(path == '/v1/submit' for _, path, _ in state.calls), 1)

    def test_done_without_stopped_evidence_does_not_mark_arrival(self):
        class UnconfirmedIPC(RecordedIPC):
            def request(self, method, path, body):
                response = super().request(method, path, body)
                job = response.get('job')
                if job and job['state'] == 'done':
                    job['result'] = {'hold': {'location': 'station', 'station': 3, 'stopped': False}}
                return response

        with running_mock_ipc(UnconfirmedIPC()) as gateway, mock_console(gateway) as request:
            request({'action': 'move', 'tank': 3})
            settled, _ = follow(request)
            with self.assertRaises(HTTPError) as duplicate:
                request({'action': 'move', 'tank': 3})
            self.assertEqual(duplicate.exception.code, 400)
            duplicate.exception.close()
        self.assertEqual(settled['mockStationVisit']['job']['state'], 'unknown')
        self.assertFalse(settled['agv']['stationConfirmed'])

    def test_supervised_visit_waits_for_on_site_arm_and_uses_confirmed_tank_mapping(self):
        state = SupervisedIPC()
        with running_mock_ipc(state) as gateway, mock_console(gateway, supervised=True) as request:
            initial = request({'action': 'station-visit', 'tank': 2, 'confirmed': True})
            job_id = initial['stationVisit']['job']['jobId']
            deadline = monotonic() + 3
            pending = request()['stationVisit']['job']
            while pending['state'] != 'waiting_for_arm':
                self.assertLess(monotonic(), deadline)
                sleep(.02)
                pending = request()['stationVisit']['job']
            self.assertTrue(pending['arm']['owner'])
            self.assertGreater(pending['arm']['remainingSeconds'], 0)
            self.assertLessEqual(pending['arm']['remainingSeconds'], 90)
            self.assertFalse(any(path == '/v1/submit' for _, path, _ in state.calls))
            state.allow_arm.set()
            finished, _ = follow(request, field='stationVisit')

        self.assertEqual(finished['stationVisit']['job']['state'], 'done')
        self.assertNotIn('arm', finished['stationVisit']['job'])
        submits = [body for method, path, body in state.calls if (method, path) == ('POST', '/v1/submit')]
        self.assertEqual([(job['job_id'], job['params']) for job in submits], [(job_id, {'station': 3})])
        self.assertEqual(state.calls[-1][1], '/v1/release')

    def test_supervised_visit_rechecks_the_travel_window_after_arm(self):
        state = SupervisedIPC()
        with running_mock_ipc(state) as gateway, mock_console(gateway, supervised=True) as request:
            request({'action': 'station-visit', 'tank': 2, 'confirmed': True})
            follow(request, field='stationVisit', until_state='waiting_for_arm')
            state.window_open = False
            state.allow_arm.set()
            finished, _ = follow(request, field='stationVisit')

        self.assertEqual(finished['stationVisit']['job']['state'], 'refused')
        self.assertIn('travel window is closed', finished['stationVisit']['job']['message'])
        self.assertFalse(any(path == '/v1/submit' for _, path, _ in state.calls))
        self.assertEqual(state.calls[-1][1], '/v1/release')

    def test_agv_stop_cancels_a_visit_waiting_for_arm(self):
        state = SupervisedIPC()
        with running_mock_ipc(state) as gateway, mock_console(gateway, supervised=True) as request:
            request({'action': 'station-visit', 'tank': 2, 'confirmed': True})
            pending, _ = follow(request, field='stationVisit', until_state='waiting_for_arm')
            self.assertEqual(pending['stationVisit']['job']['state'], 'waiting_for_arm')
            receipt = request({'action': 'stop'}, command_path='/api/agv/command')
            self.assertIs(receipt['accepted'], True)
            state.allow_arm.set()
            finished, _ = follow(request, field='stationVisit')

        self.assertEqual(finished['stationVisit']['job']['state'], 'cancelled')
        self.assertIn(('POST', '/v1/stop', {'stop_id': receipt['stopId']}), state.calls)
        self.assertFalse(any(path == '/v1/submit' for _, path, _ in state.calls))
        self.assertIsNone(state.lease)

    def test_agv_stop_tracks_a_running_visit_after_the_ipc_revokes_its_lease(self):
        pause_heartbeat = Event()
        heartbeat_pending = Event()
        resume_heartbeat = Event()

        class StopDuringHeartbeatIPC(SupervisedIPC):
            def request(self, method, path, body):
                if path == '/v1/heartbeat' and pause_heartbeat.is_set():
                    heartbeat_pending.set()
                    resume_heartbeat.wait(2)
                return super().request(method, path, body)

        state = StopDuringHeartbeatIPC()
        state.allow_arm.set()
        with patch('backend.job_gateway.mock_ipc.ARRIVAL_SECONDS', 30), \
                running_mock_ipc(state) as gateway, mock_console(gateway, supervised=True) as request:
            request({'action': 'station-visit', 'tank': 2, 'confirmed': True})
            moving, _ = follow(request, field='stationVisit', until_state='running')
            job = moving['stationVisit']['job']
            self.assertEqual(job['state'], 'running')
            pause_heartbeat.set()
            try:
                self.assertTrue(heartbeat_pending.wait(3))
                self.assertIs(request({'action': 'stop'}, command_path='/api/agv/command')['accepted'], True)
            finally:
                resume_heartbeat.set()
            finished, _ = follow(request, field='stationVisit')

        final_job = finished['stationVisit']['job']
        self.assertEqual((final_job['jobId'], final_job['state'], final_job['message']), (job['jobId'], 'stopped', None))
        self.assertIsNone(state.lease)

    def test_supervised_visit_submits_the_configured_station_for_an_additional_tank(self):
        state = SupervisedIPC()
        state.allow_arm.set()
        with running_mock_ipc(state) as gateway:
            gateway.tank_stations = {1: 2, 3: 3}
            with mock_console(gateway, supervised=True) as request:
                self.assertEqual(request()['stationVisit']['tanks'], [1, 3, 0])
                request({'action': 'station-visit', 'tank': 3, 'confirmed': True})
                finished, _ = follow(request, field='stationVisit')
        self.assertEqual(finished['stationVisit']['job']['state'], 'done')
        submits = [body for method, path, body in state.calls if (method, path) == ('POST', '/v1/submit')]
        self.assertEqual([job['params'] for job in submits], [{'station': 3}])

    def test_supervised_charger_visit_waits_for_on_site_arm_and_submits_station_one(self):
        state = SupervisedIPC(station=3)
        # The loopback mock IPC accepts only stations on its map; add the charger for this test.
        with patch.dict('backend.job_gateway.mock_ipc.MOCK_STATIONS', {0: 1}), \
                running_mock_ipc(state) as gateway, mock_console(gateway, supervised=True) as request:
            self.assertIn(0, request()['stationVisit']['tanks'])
            initial = request({'action': 'station-visit', 'tank': 0, 'confirmed': True})
            self.assertEqual((initial['stationVisit']['job']['tank'], initial['stationVisit']['job']['station']), (0, 1))
            deadline = monotonic() + 3
            while request()['stationVisit']['job']['state'] != 'waiting_for_arm':
                self.assertLess(monotonic(), deadline)
                sleep(.02)
            self.assertFalse(any(path == '/v1/submit' for _, path, _ in state.calls))
            state.allow_arm.set()
            finished, _ = follow(request, field='stationVisit')

        self.assertEqual(finished['stationVisit']['job']['state'], 'done')
        submits = [body for method, path, body in state.calls if (method, path) == ('POST', '/v1/submit')]
        self.assertEqual([job['params'] for job in submits], [{'station': 1}])
        self.assertEqual(state.calls[-1][1], '/v1/release')

    def test_supervised_charger_visit_is_refused_when_the_agv_is_already_charging(self):
        state = SupervisedIPC(station=1)
        state.allow_arm.set()
        with running_mock_ipc(state) as gateway, mock_console(gateway, supervised=True) as request:
            request({'action': 'station-visit', 'tank': 0, 'confirmed': True})
            finished, _ = follow(request, field='stationVisit')
        self.assertEqual(finished['stationVisit']['job']['state'], 'refused')
        self.assertIn('already at the requested station', finished['stationVisit']['job']['message'])
        self.assertFalse(any(method == 'POST' for method, _, _ in state.calls))

    def test_supervised_preflight_refuses_battery_at_the_isolated_track_floor(self):
        state = SupervisedIPC(battery=20)
        with running_mock_ipc(state) as gateway, mock_console(gateway, supervised=True) as request:
            request({'action': 'station-visit', 'tank': 2, 'confirmed': True})
            finished, _ = follow(request, field='stationVisit')
        self.assertEqual(finished['stationVisit']['job']['state'], 'refused')
        self.assertIn('above 20%', finished['stationVisit']['job']['message'])
        self.assertFalse(any(method == 'POST' for method, _, _ in state.calls))

    def test_status_mode_rejects_station_visit_without_contacting_live_gateway(self):
        live_gateway = Mock()
        with running_mock_ipc() as gateway, mock_console(gateway, live_gateway=live_gateway) as request:
            with self.assertRaises(HTTPError) as refused:
                request({'action': 'station-visit', 'tank': 2, 'confirmed': True})
            with refused.exception as response:
                self.assertEqual(response.code, 400)
                self.assertIn('disabled', json.load(response)['error'])
        self.assertEqual(live_gateway.mock_calls, [])
