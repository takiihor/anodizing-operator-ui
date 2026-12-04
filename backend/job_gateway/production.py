"""Read production state and send operator requests to the IPC over the Job Gateway."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from math import isfinite
import re
from threading import Lock

from .ipc_client import JobGatewayRefused, JobGatewayUnavailable
from ..plc_module.client import PLCUnavailable
from ..plc_module.monitor import PLCSnapshot, read_catalog


STATION_ACTIONS = {
    'locate-pick': ('station_localize', 'pick'),
    'locate-place': ('station_localize', 'place'),
    'pick': ('station_pick', None),
    'place': ('station_place', None),
}
OPERATION_STATES = {'awaiting_approval', 'accepted', 'running', 'held', 'complete', 'stopped', 'failed', 'refused'}
BUSY_STATES = {'awaiting_approval', 'accepted', 'running', 'held'}
MAX_SAMPLE_AGE = timedelta(seconds=3)


def _timestamp(value):
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if stamp.tzinfo is not None:
                return stamp.astimezone(timezone.utc)
        except (ValueError, OverflowError):
            pass
    return None


def _text(value):
    return value.strip()[:240] if isinstance(value, str) and value.strip() else None


def _bool(value):
    return value if type(value) is bool else None


def _count(value):
    return value if type(value) is int and 0 <= value <= 2**31 - 1 else None


class ProductionGateway:
    def __init__(self, gateway, *, now=lambda: datetime.now(timezone.utc)):
        self.gateway = gateway
        self.now = now
        self._lock = Lock()
        self._last_plc = PLCSnapshot()
        self._attempted_revision = None
        self._stops_in_progress = 0

    @contextmanager
    def stopping(self):
        with self._lock:
            self._stops_in_progress += 1
        try:
            yield
        finally:
            with self._lock:
                self._stops_in_progress -= 1

    def sample(self):
        try:
            status = self.gateway.status()
        except JobGatewayUnavailable:
            status = {}
        report = status.get('production')
        supported = isinstance(report, dict) and type(report.get('version')) is int and report['version'] == 1
        report = report if supported else {}
        stamp = _timestamp(report.get('sampled_at'))
        fresh = stamp is not None and abs(self.now() - stamp) <= MAX_SAMPLE_AGE
        plc = self._plc_sample(report.get('plc') if fresh else None)

        operation = report.get('operation')
        operation = operation if isinstance(operation, dict) else {}
        state = _text(operation.get('state'))
        if state in OPERATION_STATES:
            operation = {
                **{key: _text(operation.get(key)) for key in
                   ('request_id', 'job_id', 'type', 'state', 'phase', 'cycle', 'reason', 'recipe_id', 'recipe_name')},
                **{key: _count(operation.get(key)) for key in ('station', 'step', 'total_steps', 'recipe_revision')},
            }
        else:
            operation = None

        robot = report.get('robot') if fresh else None
        if isinstance(robot, dict):
            robot = {
                'connected': _bool(robot.get('connected')), 'state': _text(robot.get('state')),
                'fault': _text(robot.get('fault')), 'gripper': _text(robot.get('gripper')),
                'bar': _text(robot.get('bar')), 'travelPose': _bool(robot.get('travel_pose')),
            }
        else:
            robot = None

        revision = report.get('revision')
        revision = revision if isinstance(revision, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', revision) else None
        station = _count(report.get('station')) if fresh else None
        actions = report.get('actions')
        feedback = self.gateway.agv_feedback(status)
        parked = (station is not None and feedback is not None and feedback['fresh'] and feedback['arrived']
                  and feedback['motion'] == 'stopped' and feedback['station'] == station and feedback['fault'] == 0)
        with self._lock:
            admission_pending = self._attempted_revision is not None and (not fresh or revision == self._attempted_revision)
            stopping = self._stops_in_progress > 0
        busy = stopping or status.get('active_job_id') is not None or bool(operation and operation['state'] in BUSY_STATES)
        reason = ('This IPC version has no production interface.' if status and not supported else
                  'Production feedback is unavailable or stale.' if not fresh else
                  'A Stop request is in progress.' if stopping else
                  'An IPC operation is active or held.' if busy else
                  'Waiting for the IPC to reconcile the last operator request.' if admission_pending else
                  'The IPC requires recovery.' if status.get('recovery_required') is not False else
                  'PLC feedback is stale or unavailable.' if plc.quality != 'live' else
                  'The IPC has not published operator permissions.' if revision is None or not isinstance(actions, dict) else
                  None)
        permissions = {}
        for action in (*STATION_ACTIONS, 'start'):
            action_reason = actions.get(action, 'This action is unavailable on the IPC.') if isinstance(actions, dict) else None
            if action_reason is not None:
                action_reason = _text(action_reason) or 'The IPC did not permit this action.'
            if action != 'start' and not parked:
                action_reason = 'The AGV must be confirmed stopped at the selected station.'
            permissions[action] = reason or action_reason
        return plc, {'supported': supported, 'fresh': fresh, 'revision': revision, 'station': station,
                     'robot': robot, 'operation': operation,
                     'actions': permissions, 'busy': admission_pending or busy}

    def _plc_sample(self, report):
        with self._lock:
            previous = self._last_plc
            if isinstance(report, dict) and isinstance(report.get('catalog'), dict) and isinstance(report.get('sample'), dict):
                sample = report['sample']
                stamp = _timestamp(sample.get('timestamp'))
                if (stamp is not None and abs(self.now() - stamp) <= MAX_SAMPLE_AGE
                        and type(sample.get('tags_failed')) is int and sample['tags_failed'] == 0):
                    try:
                        catalog = read_catalog(report['catalog'])
                    except PLCUnavailable:
                        catalog = {}
                    values = {name: sample[name] for name in catalog
                              if type(sample.get(name)) in (bool, int)
                              or (type(sample.get(name)) is float and isfinite(sample[name]))}
                    if values and (previous.timestamp is None or stamp > previous.timestamp
                                   or (stamp == previous.timestamp and catalog == previous.catalog and values == previous.values)):
                        self._last_plc = PLCSnapshot('live', stamp, values, catalog)
                        return self._last_plc
            return replace(previous, quality='stale') if previous.timestamp is not None else previous

    def submit(self, body, recipe):
        action, request_id = (body.get(key) for key in ('operation', 'requestId'))
        if (not isinstance(action, str) or action not in (*STATION_ACTIONS, 'start')
                or not isinstance(request_id, str) or not re.fullmatch(r'op-[a-f0-9]{32}', request_id)):
            raise ValueError('Choose an operation and a valid request ID.')
        _, production = self.sample()
        if body.get('revision') != production['revision'] or production['revision'] is None:
            raise ValueError('The IPC control state changed. Review the current feedback.')
        if reason := production['actions'][action]:
            raise ValueError(reason)

        params = {}
        stations = self.gateway.tank_stations
        if action == 'start':
            if (set(body) != {'action', 'operation', 'revision', 'requestId', 'recipeId', 'recipeRevision'}
                    or recipe.get('kind', 'process') != 'process' or type(body.get('recipeRevision')) is not int
                    or (body.get('recipeId'), body['recipeRevision']) != (recipe['id'], recipe['revision'])):
                raise ValueError('The selected process recipe changed. Review it before starting.')
            if any(step['tank'] not in stations for step in recipe['steps']):
                raise ValueError('Every recipe tank needs an approved IPC station mapping.')
            job_type = 'recipe_run'
            params = {'recipe_id': recipe['id'], 'recipe_revision': recipe['revision'],
                      'steps': [{**step, 'station': stations[step['tank']]} for step in recipe['steps']]}
        else:
            tank = body.get('tank')
            if (set(body) != {'action', 'operation', 'revision', 'requestId', 'tank'} or type(tank) is not int
                    or tank not in stations or stations[tank] != production['station']):
                raise ValueError('Select the tank where the IPC confirms the AGV is stopped.')
            job_type, target = STATION_ACTIONS[action]
            params = {'station': stations[tank]}
            if target is not None:
                params['target'] = target

        with self._lock:
            if self._stops_in_progress:
                raise ValueError('A Stop request is in progress.')
            self._attempted_revision = production['revision']
        try:
            receipt = self.gateway.operator_request({'request_id': request_id, 'revision': production['revision'],
                                                     'type': job_type, 'version': 1, 'params': params})
        except JobGatewayRefused:
            with self._lock:
                self._attempted_revision = None
            raise
        except JobGatewayUnavailable:
            raise JobGatewayUnavailable('Operator request outcome is unknown. Check the IPC operation status.') from None
        if receipt.get('request_id') != request_id or receipt.get('accepted') is not True:
            raise JobGatewayUnavailable('Operator request outcome is unknown. Check the IPC operation status.')
