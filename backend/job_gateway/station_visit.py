"""Submit and follow one supervised station visit while keeping its IPC lease alive."""

from contextlib import contextmanager
from math import ceil, isfinite
from threading import Event, Lock, Thread
from time import monotonic, time
from urllib.parse import urlencode
from uuid import uuid4

from ..agv_module.driver import station_limit
from ..line import CHARGER
from .ipc_client import JobGatewayRefused, JobGatewayUnavailable
from .mock_ipc import MOCK_STATIONS, MockIPCClient
from .operator_arm import ArmLease

HEARTBEAT_SECONDS = 1
ARM_TIMEOUT_SECONDS = 8
JOB_TIMEOUT_SECONDS = 20
SUPERVISED_ARM_TIMEOUT_SECONDS = 90
SUPERVISED_JOB_TIMEOUT_SECONDS = 45
# The IPC station of Charging station 1. Tank mappings never use it.
CHARGING_STATION = 1


class StationVisit:
    """Keep the job alive on the backend while the browser polls local status."""

    def __init__(self, gateway, *, tanks, supervised, repeatable=True):
        self.gateway = gateway
        self.tanks = dict(tanks)
        self.supervised = supervised
        self.repeatable = repeatable
        self._lock = Lock()
        self._closed = Event()
        self._worker = None
        self._stop_requested = None
        self._stops_in_progress = 0
        self._job = None
        self._arm_deadline = None
        self._arm_owner = None
        self._arm_binding = None
        self._arm_inflight = None

    def start(self, tank):
        if type(tank) is not int or tank not in self.tanks:
            raise ValueError('Choose a tank or the charging station with a confirmed IPC station mapping.')
        with self._lock:
            if self._stops_in_progress:
                raise ValueError('Wait for the AGV Stop request to finish.')
            if self._closed.is_set() or (self._worker and self._worker.is_alive()):
                raise ValueError('Wait for the current station visit to finish.')
            if self._job:
                state = self._job['state']
                if state == 'unknown':
                    raise ValueError('The previous outcome is unconfirmed. Review the IPC job and the AGV on site.')
                if state == 'done' and not self.repeatable:
                    raise ValueError('Restart the console to run another simulated visit.')
            job_id = f'visit-{uuid4().hex}'
            self._job = {'jobId': job_id, 'tank': tank, 'station': self.tanks[tank],
                         'state': 'claiming', 'message': None}
            self._stop_requested = Event()
            self._worker = Thread(target=self._visit, args=(job_id, self.tanks[tank], self._stop_requested), daemon=True)
            self._worker.start()

    @contextmanager
    def stopping(self):
        """Cancel pending work and prevent new visits while the priority Stop is sent."""
        with self._lock:
            self._stops_in_progress += 1
            if self._stop_requested is not None:
                self._stop_requested.set()
        try:
            yield
        finally:
            with self._lock:
                self._stops_in_progress -= 1

    def snapshot(self):
        with self._lock:
            job = dict(self._job) if self._job else None
            if job is not None and job['state'] == 'waiting_for_arm' and self._arm_deadline is not None:
                job['arm'] = {'owner': self._arm_owner, 'remainingSeconds': max(0, ceil(self._arm_deadline - monotonic()))}
            return {'tanks': list(self.tanks), 'job': job,
                    'busy': self._worker is not None and self._worker.is_alive()}

    def confirm_arm(self, job_id, operator, key, arm):
        def check_pending():
            if (not self._job or self._job['jobId'] != job_id or self._job['state'] != 'waiting_for_arm'
                    or self._arm_binding is None or self._arm_deadline is None or monotonic() >= self._arm_deadline
                    or self._closed.is_set() or self._stop_requested.is_set()):
                raise JobGatewayRefused('This move is no longer waiting for Arm.')

        with self._lock:
            check_pending()
            binding = self._arm_binding
            if self._arm_inflight is binding:
                raise JobGatewayRefused('Arm was already requested for this move. Check the visit status.')
            self._arm_inflight = binding

        def still_pending():
            with self._lock:
                check_pending()
                if self._arm_binding is not binding:
                    raise JobGatewayRefused('The IPC control session changed. Check the pending move.')

        received = False
        try:
            arm.confirm(binding, operator, key, still_pending)
            received = True
        finally:
            with self._lock:
                if not received and self._arm_inflight is binding:
                    self._arm_inflight = None

    def close(self):
        self._closed.set()
        with self._lock:
            worker = self._worker
        if worker is not None:
            worker.join(timeout=3)

    def _update(self, state, message=None, *, arm_deadline=None, arm_owner=None, arm_binding=None):
        with self._lock:
            self._job.update(state=state, message=message)
            self._arm_deadline = arm_deadline
            self._arm_owner = arm_owner
            self._arm_binding = arm_binding
            self._arm_inflight = None

    def _check_feedback(self, health, status, station):
        window = health.get('manual_travel_until')
        if type(window) not in (int, float) or not isfinite(window) or time() >= window:
            raise JobGatewayRefused('The IPC supervised travel window is closed.')
        if health.get('manual_travel_missing_evidence') is not False:
            raise JobGatewayRefused('The IPC lacks supervised travel evidence.')

        feedback = self.gateway.agv_feedback(status) or {}
        signals = feedback.get('signals', {})
        if not feedback.get('fresh') or not feedback.get('arrived') or feedback.get('motion') != 'stopped':
            raise JobGatewayRefused('The IPC must confirm the AGV is stopped at a station.')
        if feedback.get('fault') != 0 or signals.get('obstacle_stop') is not False:
            raise JobGatewayRefused('The IPC reports a fault or obstacle stop.')
        if signals.get('mode') != 2 or station > station_limit(signals.get('max_stations', 0)):
            raise JobGatewayRefused('The target must be in the AGV learned station range in station-call mode.')
        if feedback.get('station') == station:
            raise JobGatewayRefused('The AGV is already at the requested station.')
        battery = signals.get('battery_percent')
        floor = health.get('manual_travel_min_battery')
        if type(floor) not in (int, float) or not 0 <= floor <= 100:
            raise JobGatewayUnavailable('The IPC did not provide a valid battery threshold.')
        isolated = health.get('manual_travel_isolated_track') is True
        if type(battery) is not int or battery < floor or (isolated and battery == floor):
            minimum = 'above' if isolated else 'at least'
            raise JobGatewayRefused(f'The AGV battery must be {minimum} {floor:g}% for this visit.')

    def _visit(self, job_id, station, stop_requested):
        lease = None
        submitted = settled = False
        next_heartbeat = 0
        heartbeat_sequence = 0

        def read_status(query=''):
            nonlocal lease, next_heartbeat, heartbeat_sequence
            now = monotonic()
            # Stop can revoke the lease. The job result remains readable by ID.
            if now >= next_heartbeat and not stop_requested.is_set():
                heartbeat_sequence += 1
                try:
                    heartbeat = self.gateway.request('POST', 'heartbeat', {
                        'lease_id': lease, 'sequence': heartbeat_sequence,
                    })
                    if heartbeat.get('lease_valid') is not True or heartbeat.get('boot') != boot:
                        raise JobGatewayUnavailable('The IPC lease changed.')
                except (JobGatewayUnavailable, JobGatewayRefused):
                    if not stop_requested.is_set():
                        raise
                next_heartbeat = now + HEARTBEAT_SECONDS
            status = self.gateway.request('GET', 'status' + query)
            if status.get('boot') != boot:
                raise JobGatewayUnavailable('The IPC restarted.')
            if stop_requested.is_set() and status.get('lease_valid') is False:
                lease = None
            return status

        try:
            health = self.gateway.health()
            job_types = health.get('job_types')
            if (health.get('protocol') != 2 or not isinstance(job_types, dict)
                    or type(job_types.get('station_visit')) is not int or job_types['station_visit'] != 1
                    or health.get('gateway_enabled') is not True or health.get('simulated') is not (not self.supervised)):
                raise JobGatewayRefused('The IPC does not advertise station visits for this console mode.')
            if self.supervised:
                status = self.gateway.status()
                if (status.get('boot') != health.get('boot') or status.get('owner') is not None
                        or status.get('recovery_required') is not False or status.get('active_job_id') is not None):
                    raise JobGatewayRefused('The IPC must be idle and available for supervised control.')
                self._check_feedback(health, status, station)
            elif health.get('motion_enabled') is not True:
                raise JobGatewayRefused('Use the loopback mock IPC with station visits enabled.')

            if self._closed.is_set() or stop_requested.is_set():
                return
            claim = self.gateway.request('POST', 'claim', {})
            owner, lease, boot, generation = (claim.get(key) for key in ('owner', 'lease_id', 'boot', 'stop_generation'))
            if (not isinstance(owner, str) or not owner or not isinstance(lease, str) or not lease
                    or not isinstance(boot, str) or not boot or boot != health.get('boot') or type(generation) is not int):
                raise JobGatewayUnavailable('The IPC did not grant a usable lease.')

            deadline = monotonic() + (SUPERVISED_ARM_TIMEOUT_SECONDS if self.supervised else ARM_TIMEOUT_SECONDS)
            binding = ArmLease(owner, boot, generation) if self.supervised else None
            self._update('waiting_for_arm', arm_deadline=deadline, arm_owner=owner, arm_binding=binding)
            while not self._closed.is_set() and not stop_requested.is_set() and monotonic() < deadline:
                status = read_status()
                if (status.get('owner') != owner or status.get('lease_valid') is not True
                        or status.get('stop_generation') != generation or status.get('recovery_required') is not False
                        or status.get('active_job_id') is not None or status.get('module_attestation_expired') is not False):
                    raise JobGatewayRefused('The IPC control state changed before submission.')
                if status.get('armed') is True and status.get('armed_for') == owner:
                    if self.supervised:
                        attestation = status.get('module_attestation')
                        if not isinstance(attestation, dict) or attestation.get('owner') != owner:
                            raise JobGatewayRefused('The IPC did not confirm the on-site Arm for this module.')
                        self._check_feedback(health, status, station)
                    break
                self._closed.wait(.2)
            else:
                if stop_requested.is_set():
                    return
                raise JobGatewayRefused('The IPC did not report Arm before the wait expired.')

            with self._lock:
                if self._closed.is_set() or stop_requested.is_set():
                    return
                submitted = True
                self._job.update(state='submitting', message=None)
                self._arm_deadline = self._arm_owner = None
            try:
                self.gateway.request('POST', 'submit', {
                    'lease_id': lease, 'stop_generation': generation, 'job_id': job_id,
                    'type': 'station_visit', 'version': 1, 'params': {'station': station},
                })
            except JobGatewayRefused:
                settled = True
                raise
            except JobGatewayUnavailable:
                self._update('checking', 'Submit receipt missing. Checking the same job ID.')

            query = '?' + urlencode({'job_id': job_id})
            deadline = monotonic() + (SUPERVISED_JOB_TIMEOUT_SECONDS if self.supervised else JOB_TIMEOUT_SECONDS)
            while not self._closed.is_set() and monotonic() < deadline:
                status = read_status(query)
                job = status.get('job')
                if job is not None:
                    if not isinstance(job, dict) or job.get('job_id') != job_id:
                        raise JobGatewayUnavailable('The IPC did not return the requested job.')
                    state = job.get('state')
                    outcome = job.get('outcome')
                    if state == 'interrupted' or outcome in ('unknown', 'held'):
                        self._update('unknown', 'The IPC could not confirm the job outcome. Review the AGV on site.')
                        return
                    if state in ('refused', 'failed', 'stopped') or (state == 'done' and outcome in ('failed', 'stopped')):
                        settled = True
                        message = job.get('error')
                        self._update(outcome if state == 'done' else state, message[:320] if isinstance(message, str) else None)
                        return
                    if state == 'done':
                        settled = True
                        result = job.get('result')
                        hold = result.get('hold') if isinstance(result, dict) else None
                        if (outcome != 'succeeded' or not isinstance(hold, dict) or hold.get('location') != 'station'
                                or type(hold.get('station')) is not int or hold['station'] != station
                                or hold.get('stopped') is not True):
                            raise JobGatewayUnavailable('The IPC did not confirm arrival and stopped feedback.')
                        self._update('done')
                        return
                    if state in ('accepted', 'running'):
                        self._update(state)
                self._closed.wait(.25)
            self._update('unknown', 'No final job status received from the IPC.')
        except (JobGatewayUnavailable, JobGatewayRefused) as error:
            state = 'refused' if isinstance(error, JobGatewayRefused) else 'failed'
            if submitted and (not settled or state == 'failed'):
                state = 'unknown'
            self._update(state, str(error))
        finally:
            if stop_requested.is_set() and not submitted:
                self._update('cancelled', 'AGV Stop cancelled this visit before submission.')
            if isinstance(lease, str) and lease and (not submitted or settled):
                try:
                    self.gateway.request('POST', 'release', {'lease_id': lease})
                except (JobGatewayUnavailable, JobGatewayRefused):
                    with self._lock:
                        self._job['message'] = self._job['message'] or 'The IPC did not confirm release of the lease.'


class MockStationVisit(StationVisit):
    def __init__(self, gateway: MockIPCClient, *, repeatable=False):
        super().__init__(gateway, tanks=MOCK_STATIONS, supervised=False, repeatable=repeatable)


class SupervisedStationVisit(StationVisit):
    """Supervised visits to the mapped tanks and to Charging station 1 (IPC Station 1).

    A charger visit runs the same preflight, on-site Arm and arrival checks as a tank visit.
    """

    def __init__(self, gateway):
        super().__init__(gateway, tanks={**gateway.tank_stations, CHARGER: CHARGING_STATION}, supervised=True)
