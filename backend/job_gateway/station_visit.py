"""Follow supervised station visits under the IPC's control lease."""

from contextlib import contextmanager
import logging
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


class _VisitLease:
    def __init__(self, gateway, boot, stop_requested):
        self.gateway = gateway
        self.boot = boot
        self.stop_requested = stop_requested
        self.id = None
        self.pending = False
        self.last_arrival = None
        self.sequence = 0
        self.next_heartbeat = 0

    def claim(self):
        claim = self.gateway.request('POST', 'claim', {})
        self.owner, self.id, self.generation = (claim.get(key) for key in ('owner', 'lease_id', 'stop_generation'))
        if (not isinstance(self.owner, str) or not self.owner or not isinstance(self.id, str) or not self.id
                or not isinstance(self.boot, str) or not self.boot or claim.get('boot') != self.boot
                or type(self.generation) is not int):
            raise JobGatewayUnavailable('The IPC did not grant a usable lease.')

    def keepalive(self):
        now = monotonic()
        if now < self.next_heartbeat or self.stop_requested.is_set():
            return
        self.sequence += 1
        try:
            heartbeat = self.gateway.request('POST', 'heartbeat', {'lease_id': self.id, 'sequence': self.sequence})
            if heartbeat.get('lease_valid') is not True or heartbeat.get('boot') != self.boot:
                raise JobGatewayUnavailable('The IPC lease changed.')
        except (JobGatewayUnavailable, JobGatewayRefused):
            if not self.stop_requested.is_set():
                raise
        self.next_heartbeat = now + HEARTBEAT_SECONDS

    def status(self, job_id=None):
        self.keepalive()
        query = '?' + urlencode({'job_id': job_id}) if job_id is not None else ''
        status = self.gateway.request('GET', 'status' + query)
        if status.get('boot') != self.boot:
            raise JobGatewayUnavailable('The IPC restarted.')
        # Priority Stop can revoke ownership. The job result stays readable by ID.
        if self.stop_requested.is_set() and status.get('lease_valid') is False:
            self.id = None
        return status

    def armed(self, status):
        active_job = status.get('active_job_id')
        if (status.get('owner') != self.owner or status.get('lease_valid') is not True
                or status.get('stop_generation') != self.generation or status.get('recovery_required') is not False
                or active_job not in (None, self.last_arrival) or status.get('module_attestation_expired') is not False):
            raise JobGatewayRefused('The IPC control state changed.')
        return active_job is None and status.get('armed') is True and status.get('armed_for') == self.owner

    def release(self):
        if isinstance(self.id, str) and self.id and not self.pending:
            self.gateway.request('POST', 'release', {'lease_id': self.id})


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
        self._route = None
        self._wait_deadline = None
        self._arm_deadline = None
        self._arm_owner = None
        self._arm_binding = None
        self._arm_inflight = None

    def start(self, tank):
        if type(tank) is not int or tank not in self.tanks:
            raise ValueError('Choose a tank or the charging station with a confirmed IPC station mapping.')
        self._start([(tank, self.tanks[tank], 0)], 1, None)

    def start_route(self, recipe):
        if not self.supervised or recipe.get('kind') != 'dry-run':
            raise ValueError('Select a dry run on the supervised AGV console.')
        unmapped = sorted({step['tank'] for step in recipe['steps']} - self.tanks.keys())
        if unmapped:
            tanks = ', '.join(f'#{tank}' for tank in unmapped)
            raise ValueError(f'Confirm IPC station mappings for tanks {tanks} before starting this dry run.')
        steps = [(step['tank'], self.tanks[step['tank']], step['waitSeconds']) for step in recipe['steps']]
        self._start(steps, recipe['repeatCount'], recipe)

    def _start(self, steps, repeats, recipe):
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
            self._route = None if recipe is None else {
                'recipeId': recipe['id'], 'revision': recipe['revision'],
                'state': 'running', 'passNumber': 1, 'step': 0,
            }
            tank, station, _ = steps[0]
            self._prepare_stop(tank, station)
            self._stop_requested = Event()
            self._worker = Thread(target=self._run, args=(steps, repeats, recipe is not None, self._stop_requested), daemon=True)
            self._worker.start()

    def _prepare_stop(self, tank, station):
        self._job = {'jobId': f'visit-{uuid4().hex}', 'tank': tank, 'station': station, 'state': 'claiming', 'message': None}
        self._wait_deadline = self._arm_deadline = self._arm_owner = None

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
            route = None
            if self._route is not None:
                remaining = None if self._wait_deadline is None else max(0, ceil(self._wait_deadline - monotonic()))
                route = {**self._route, 'job': job, 'waitRemainingSeconds': remaining}
            snapshot = {'tanks': list(self.tanks), 'job': job,
                        'busy': self._worker is not None and self._worker.is_alive()}
            if self.supervised:
                snapshot['dryRun'] = route
            return snapshot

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

    def dry_run_active(self):
        with self._lock:
            return self._route is not None and self._worker.is_alive()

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

    def _check_feedback(self, health, status, station, *, allow_current=False):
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
        learned = signals.get('max_stations')
        if signals.get('mode') != 2 or type(learned) is not int or station > station_limit(learned):
            raise JobGatewayRefused('The target must be in the AGV learned station range in station-call mode.')
        if not allow_current and feedback['station'] == station:
            raise JobGatewayRefused('The AGV is already at the requested station.')
        battery = signals.get('battery_percent')
        floor = health.get('manual_travel_min_battery')
        if type(floor) not in (int, float) or not 0 <= floor <= 100:
            raise JobGatewayUnavailable('The IPC did not provide a valid battery threshold.')
        isolated = health.get('manual_travel_isolated_track') is True
        if type(battery) is not int or battery < floor or (isolated and battery == floor):
            minimum = 'above' if isolated else 'at least'
            raise JobGatewayRefused(f'The AGV battery must be {minimum} {floor:g}% for this visit.')
        return feedback['station']

    def _check_capabilities(self, health):
        job_types = health.get('job_types')
        if (health.get('protocol') != 2 or not isinstance(job_types, dict)
                or type(job_types.get('station_visit')) is not int or job_types['station_visit'] != 1
                or health.get('gateway_enabled') is not True or health.get('simulated') is not (not self.supervised)):
            raise JobGatewayRefused('The IPC does not advertise station visits for this console mode.')
        if not self.supervised and health.get('motion_enabled') is not True:
            raise JobGatewayRefused('Use the loopback mock IPC with station visits enabled.')

    def _cancelled(self, stop_requested):
        return stop_requested.is_set() or self._closed.is_set()

    def _run(self, steps, repeats, route, stop_requested):
        lease = None
        cancelled_message = 'AGV Stop ended the dry run.' if route else 'AGV Stop cancelled this visit before submission.'
        state, message = 'cancelled', cancelled_message
        try:
            health = self.gateway.health()
            self._check_capabilities(health)
            if self.supervised:
                status = self.gateway.status()
                if (status.get('boot') != health.get('boot') or status.get('owner') is not None
                        or status.get('recovery_required') is not False or status.get('active_job_id') is not None):
                    raise JobGatewayRefused('The IPC must be idle and available for supervised control.')
                self._check_feedback(health, status, max(station for _, station, _ in steps), allow_current=route)
            if not self._cancelled(stop_requested):
                lease = _VisitLease(self.gateway, health.get('boot'), stop_requested)
                lease.claim()
                state, message = self._visit_stops(lease, steps, repeats, route, stop_requested)
                if state == 'cancelled':
                    message = cancelled_message
        except (JobGatewayUnavailable, JobGatewayRefused) as error:
            if lease is not None and lease.pending:
                state, message = 'unknown', str(error)
            elif not self._cancelled(stop_requested):
                state = 'refused' if isinstance(error, JobGatewayRefused) else 'failed'
                message = str(error)
        except Exception:
            logging.exception('Unexpected IPC station visit failure')
            state = 'unknown' if lease is not None and lease.pending else 'failed'
            message = 'The operator service could not finish the station visit.'
        finally:
            if lease is not None:
                try:
                    lease.release()
                except (JobGatewayUnavailable, JobGatewayRefused):
                    message = message or 'The IPC did not confirm release of the lease.'
            with self._lock:
                self._job.update(state=state, message=message)
                self._wait_deadline = self._arm_deadline = self._arm_owner = None
                if self._route is not None:
                    terminal = {'done': 'complete', 'cancelled': 'stopped'}
                    self._route['state'] = terminal.get(state, state)

    def _visit_stops(self, lease, steps, repeats, route, stop_requested):
        previous_station = None
        for pass_number in range(1, repeats + 1):
            for index, (tank, station, wait_seconds) in enumerate(steps):
                if self._cancelled(stop_requested):
                    return 'cancelled', None
                if pass_number > 1 or index > 0:
                    with self._lock:
                        self._route.update(passNumber=pass_number, step=index)
                        self._prepare_stop(tank, station)
                approval = self._await_arm(lease, station, allow_current=route)
                if approval is None or self._cancelled(stop_requested):
                    return 'cancelled', None
                health, origin, deadline = approval
                if previous_station is not None and origin != previous_station:
                    raise JobGatewayRefused('The AGV left its last confirmed station during the dry run.')
                if origin != station:
                    state, message = self._travel(lease, station, deadline)
                    if state != 'done':
                        return state, message
                if route and self._cancelled(stop_requested):
                    return 'cancelled', None
                if wait_seconds and not self._wait_at_station(lease, health, station, wait_seconds):
                    return 'cancelled', None
                previous_station = station
        return 'done', None

    def _await_arm(self, lease, station, *, allow_current):
        deadline = monotonic() + (SUPERVISED_ARM_TIMEOUT_SECONDS if self.supervised else ARM_TIMEOUT_SECONDS)
        binding = ArmLease(lease.owner, lease.boot, lease.generation) if self.supervised else None
        self._update('waiting_for_arm', arm_deadline=deadline, arm_owner=lease.owner, arm_binding=binding)
        while not self._cancelled(lease.stop_requested) and monotonic() < deadline:
            if lease.armed(lease.status()):
                if not self.supervised:
                    return None, None, deadline
                lease.keepalive()
                health = self.gateway.health()
                self._check_capabilities(health)
                if health.get('boot') != lease.boot:
                    raise JobGatewayRefused('The IPC availability changed during approval.')
                status = lease.status()
                attestation = status.get('module_attestation')
                if not lease.armed(status) or not isinstance(attestation, dict) or attestation.get('owner') != lease.owner:
                    raise JobGatewayRefused('The IPC did not confirm the on-site Arm for this module.')
                origin = self._check_feedback(health, status, station, allow_current=allow_current)
                if monotonic() >= deadline:
                    raise JobGatewayRefused('The approval wait expired before the visit could be submitted.')
                return health, origin, deadline
            lease.stop_requested.wait(.2)
        if not self._cancelled(lease.stop_requested):
            raise JobGatewayRefused('The IPC did not report Arm before the wait expired.')
        return None

    def _travel(self, lease, station, deadline):
        with self._lock:
            if self._cancelled(lease.stop_requested):
                return 'cancelled', None
            if monotonic() >= deadline:
                raise JobGatewayRefused('The approval wait expired before the visit could be submitted.')
            job_id = self._job['jobId']
            lease.pending = True
            self._job.update(state='submitting', message=None)
            self._arm_deadline = self._arm_owner = None
        try:
            self.gateway.request('POST', 'submit', {
                'lease_id': lease.id, 'stop_generation': lease.generation, 'job_id': job_id,
                'type': 'station_visit', 'version': 1, 'params': {'station': station},
            })
        except JobGatewayRefused:
            lease.pending = False
            raise
        except JobGatewayUnavailable:
            self._update('checking', 'Submit receipt missing. Checking the same job ID.')

        deadline = monotonic() + (SUPERVISED_JOB_TIMEOUT_SECONDS if self.supervised else JOB_TIMEOUT_SECONDS)
        while not self._closed.is_set() and monotonic() < deadline:
            job = lease.status(job_id).get('job')
            if job is not None:
                if not isinstance(job, dict) or job.get('job_id') != job_id:
                    raise JobGatewayUnavailable('The IPC did not return the requested job.')
                state, outcome = job.get('state'), job.get('outcome')
                if state == 'interrupted' or outcome in ('unknown', 'held'):
                    return 'unknown', 'The IPC could not confirm the job outcome. Review the AGV on site.'
                if state in ('refused', 'failed', 'stopped') or (state == 'done' and outcome in ('failed', 'stopped')):
                    lease.pending = False
                    error = job.get('error')
                    return (outcome if state == 'done' else state), error[:320] if isinstance(error, str) else None
                if state == 'done':
                    lease.pending = False
                    result = job.get('result')
                    hold = result.get('hold') if isinstance(result, dict) else None
                    if (outcome != 'succeeded' or not isinstance(hold, dict) or hold.get('location') != 'station'
                            or type(hold.get('station')) is not int or hold['station'] != station
                            or hold.get('stopped') is not True):
                        return 'unknown', 'The IPC did not confirm arrival and stopped feedback.'
                    lease.last_arrival = job_id
                    return 'done', None
                if state in ('accepted', 'running'):
                    self._update(state)
            self._closed.wait(.25)
        return 'unknown', 'No final job status received from the IPC.'

    def _wait_at_station(self, lease, health, station, seconds):
        deadline = monotonic() + seconds
        with self._lock:
            self._wait_deadline = deadline
            self._job.update(state='done', message=None)
            self._arm_deadline = self._arm_owner = None
        while not self._cancelled(lease.stop_requested):
            status = lease.status()
            lease.armed(status)
            if self._check_feedback(health, status, station, allow_current=True) != station:
                raise JobGatewayRefused('The IPC no longer confirms the AGV is stopped at the dry run stop.')
            remaining = deadline - monotonic()
            if remaining <= 0:
                return True
            lease.stop_requested.wait(min(.25, remaining))
        return False


class MockStationVisit(StationVisit):
    def __init__(self, gateway: MockIPCClient, *, repeatable=False):
        super().__init__(gateway, tanks=MOCK_STATIONS, supervised=False, repeatable=repeatable)


class SupervisedStationVisit(StationVisit):
    """Supervised visits to the mapped tanks and to Charging station 1 (IPC Station 1).

    A charger visit runs the same preflight, on-site Arm and arrival checks as a tank visit.
    """

    def __init__(self, gateway):
        super().__init__(gateway, tanks={**gateway.tank_stations, CHARGER: CHARGING_STATION}, supervised=True)
