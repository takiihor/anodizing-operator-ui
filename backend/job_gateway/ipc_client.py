"""Access the IPC job API over certificate-verified HTTPS."""

from http.client import HTTPSConnection, HTTPException
import json
from pathlib import Path
import ssl
from urllib.parse import urlsplit
from uuid import uuid4

from ..agv_module.driver import ARGUMENTS, STATUS_FIELDS, arrived_station
from ..line import TANK_NAMES

MAX_REPLY_BYTES = 512 * 1024
DEVICE_FRESH_SECONDS = 5
STOP_TIMEOUT_SECONDS = 5
# Station IDs confirmed against the physical line.
TANK_STATIONS = {1: 2, 2: 3}
STATUS_TEXT = {'header', 'command', 'checksum', 'fault_description'}
VEHICLE_SIGNALS = {name for name, _ in STATUS_FIELDS.values()} | STATUS_TEXT | {
    'length', 'laser_blocked', 'roller_center_blocked', 'roller_left_blocked', 'roller_right_blocked',
}


def _configured_tank_stations(value):
    if value is None:
        return TANK_STATIONS
    message = 'Set ANODIZING_AGV_TANK_STATIONS to a JSON object of tank numbers and unique IPC station numbers. Station 1 is the charger.'
    try:
        entries = json.loads(value, object_pairs_hook=tuple)
    except (ValueError, RecursionError):
        raise ValueError(message) from None
    if not isinstance(entries, tuple) or not entries:
        raise ValueError(message)
    valid_tanks = {str(number) for number in range(1, len(TANK_NAMES) + 1)}
    stations = set()
    mapping = {}
    for tank, station in entries:
        if (tank not in valid_tanks or int(tank) in mapping or type(station) is not int
                or not 2 <= station <= ARGUMENTS['call_station']['max'] or station in stations):
            raise ValueError(message)
        mapping[int(tank)] = station
        stations.add(station)
    return mapping


class JobGatewayUnavailable(Exception):
    """An IPC endpoint could not provide a usable response."""


class JobGatewayRefused(ValueError):
    """The IPC explicitly rejected the request."""


class JobGatewayReads:
    tank_stations = TANK_STATIONS
    station_tanks = {station: tank for tank, station in TANK_STATIONS.items()}

    def health(self):
        return self._get('health')

    def status(self):
        return self._get('status')

    def jobs(self):
        return self._get('jobs')

    def agv_feedback(self, status):
        device = status.get('device')
        if not isinstance(device, dict) or type(device.get('connected')) is not bool:
            return None

        connected = device['connected']
        age = device.get('status_age_s')
        age = age if type(age) in (int, float) and 0 <= age < float('inf') else None
        report = device.get('status')
        fresh = (connected and device.get('stale') is False and isinstance(report, dict)
                 and bool(report) and age is not None and age < DEVICE_FRESH_SECONDS)
        report = report if fresh else {}
        station = report.get('current_station')
        target = report.get('target_station')
        station = station if type(station) is int and 1 <= station <= 255 else None
        target = target if type(target) is int and 1 <= target <= 255 else None
        speed = report.get('actual_speed_m_h')
        speed = speed if type(speed) in (int, float) and -float('inf') < speed < float('inf') else None
        fault = report.get('fault_code')
        stopped = report.get('stopped')
        confirmed_station = arrived_station(report) if speed == 0 and type(report.get('max_stations')) is int else None
        motion = ('moving' if stopped is False or (speed is not None and speed != 0) else
                  'stopped' if stopped is True and speed == 0 else 'unknown')
        signals = {}
        for name, value in report.items():
            if name not in VEHICLE_SIGNALS:
                continue
            if type(value) is bool or (type(value) in (int, float) and -float('inf') < value < float('inf')):
                signals[name] = value
            elif name in STATUS_TEXT and isinstance(value, str):
                signals[name] = value[:256]
        battery = signals.get('battery_percent')
        if 'battery_percent' in signals and (type(battery) is not int or not 0 <= battery <= 100):
            signals.pop('battery_percent')
        return {
            'connected': connected,
            'fresh': fresh,
            'statusAge': age,
            'station': station,
            'tank': self.station_tanks.get(confirmed_station),
            'arrived': confirmed_station is not None,
            'targetStation': target,
            'targetTank': self.station_tanks.get(target) if report.get('mode') == 2 else None,
            'motion': motion,
            'speed': speed,
            'fault': fault if type(fault) is int and fault >= 0 else None,
            'signals': signals,
        }

    def snapshot(self):
        health = self.health()
        if (not isinstance(health.get('build'), str) or not health['build']
                or type(health.get('protocol')) is not int
                or any(type(health.get(field)) is not bool for field in ('gateway_enabled', 'simulated', 'motion_enabled'))):
            raise JobGatewayUnavailable('IPC health returned incomplete capability information.')
        status = self.status()
        if (type(status.get('armed')) is not bool or type(status.get('recovery_required')) is not bool
                or any(field not in status or (status[field] is not None and not isinstance(status[field], str))
                       for field in ('owner', 'active_job_id'))):
            raise JobGatewayUnavailable('IPC status returned incomplete control information.')
        jobs = self.jobs().get('jobs')
        if not isinstance(jobs, list) or not all(isinstance(job, dict) for job in jobs):
            raise JobGatewayUnavailable('IPC jobs returned an invalid job list.')

        return {
            'configured': True,
            'health': {
                'build': health['build'],
                'protocol': health['protocol'],
                'enabled': health['gateway_enabled'],
                'simulated': health['simulated'],
                'motionEnabled': health['motion_enabled'],
            },
            'status': {
                'owner': status['owner'],
                'armed': status['armed'],
                'activeJobId': status['active_job_id'],
                'recoveryRequired': status['recovery_required'],
            },
            'agv': self.agv_feedback(status),
            'jobs': [
                {key: job[key] for key in ('job_id', 'type', 'state') if isinstance(job.get(key), str)}
                for job in jobs
            ],
        }


class IPCJobGateway(JobGatewayReads):
    @classmethod
    def from_environment(cls, env):
        url = env.get('ANODIZING_JOB_GATEWAY_URL')
        cert_file = env.get('ANODIZING_JOB_GATEWAY_CERT_FILE')
        key_file = env.get('ANODIZING_JOB_GATEWAY_KEY_FILE')
        if not any((url, cert_file, key_file)):
            return None
        if not all((url, cert_file, key_file)):
            raise ValueError('Set the IPC job gateway URL, certificate file and module key file together.')
        return cls(url, cert_file, key_file, tank_stations=_configured_tank_stations(env.get('ANODIZING_AGV_TANK_STATIONS')))

    def __init__(self, url, cert_file, key_file, *, timeout=2, tank_stations=TANK_STATIONS):
        try:
            endpoint = urlsplit(url)
            port = endpoint.port
        except ValueError:
            raise ValueError('Enter a valid HTTPS origin for the IPC job gateway.') from None
        if (endpoint.scheme != 'https' or not endpoint.hostname or port == 0 or endpoint.username is not None
                or endpoint.path not in ('', '/') or endpoint.query or endpoint.fragment):
            raise ValueError('Use the IPC job gateway HTTPS origin without a path or credentials.')
        self.host, self.port = endpoint.hostname, port or 443
        self.timeout = timeout
        self.tank_stations = dict(tank_stations)
        self.station_tanks = {station: tank for tank, station in self.tank_stations.items()}
        try:
            self.context = ssl.create_default_context(cafile=cert_file)
        except OSError:
            raise ValueError('Could not load the IPC job gateway certificate file.') from None
        try:
            key = Path(key_file).read_text(encoding='utf-8').strip()
        except (OSError, UnicodeError):
            raise ValueError('Could not read the IPC job gateway module key file.') from None
        if not key or not key.isascii() or not key.isprintable() or any(char.isspace() for char in key):
            raise ValueError('The IPC module key file must contain one bearer token.')
        self.headers = {'Accept': 'application/json', 'Authorization': f'Bearer {key}'}

    def _get(self, resource):
        return self._request('GET', resource)

    def operator_request(self, body):
        return self._request('POST', 'operator-requests', body)

    def stop(self):
        stop_id = f'stop-{uuid4().hex}'
        self._request('POST', 'stop', {'stop_id': stop_id}, timeout=STOP_TIMEOUT_SECONDS)
        return stop_id

    def _request(self, method, resource, body=None, *, timeout=None):
        connection = HTTPSConnection(self.host, self.port, timeout=self.timeout if timeout is None else timeout,
                                     context=self.context)
        try:
            headers = self.headers if body is None else {**self.headers, 'Content-Type': 'application/json'}
            data = None if body is None else json.dumps(body, allow_nan=False).encode()
            if data is None:
                connection.request(method, f'/v1/{resource}', headers=headers)
            else:
                connection.request(method, f'/v1/{resource}', body=data, headers=headers)
            with connection.getresponse() as response:
                code = response.status
                if code != 200 and not (method == 'POST' and code in (400, 401, 403, 409, 422)):
                    raise JobGatewayUnavailable(f'IPC {resource} returned HTTP {response.status}.')
                data = response.read(MAX_REPLY_BYTES + 1)
            if len(data) > MAX_REPLY_BYTES:
                raise JobGatewayUnavailable(f'IPC {resource} returned too much data.')
            payload = json.loads(data)
            if not isinstance(payload, dict):
                raise JobGatewayUnavailable(f'IPC {resource} returned an invalid response.')
            if code != 200:
                reason = payload.get('error')
                if not isinstance(reason, str) or not reason.strip():
                    raise JobGatewayUnavailable(f'IPC {resource} returned an invalid refusal.')
                raise JobGatewayRefused(reason[:320])
            return payload
        except JobGatewayRefused:
            raise
        except ssl.SSLCertVerificationError:
            raise JobGatewayUnavailable('The IPC certificate could not be verified.') from None
        except (OSError, HTTPException, ValueError, RecursionError):
            raise JobGatewayUnavailable(f'Could not complete IPC {resource}.') from None
        finally:
            connection.close()


class IPCStationVisitGateway(IPCJobGateway):
    """Allow the supervised station-visit operations for an opted-in console."""

    def request(self, method, resource, body=None):
        path, _, query = resource.partition('?')
        if method == 'GET' and path == 'status' and body is None and (not query or query.startswith('job_id=visit-')):
            return self._get(resource)
        if method == 'POST' and resource in ('claim', 'heartbeat', 'submit', 'release') and isinstance(body, dict):
            return self._request(method, resource, body)
        raise ValueError('This operation is outside the supervised station-visit API.')


class GatewayAgvMonitor:
    setup_url = None

    def __init__(self, gateway: IPCJobGateway):
        self.gateway = gateway
        self.tank_stations = gateway.tank_stations

    def status(self):
        status = self.gateway.status()
        result = {'linkMode': 'ipc-gateway', 'device': self.gateway.agv_feedback(status)}
        stop = status.get('stop')
        if isinstance(stop, dict) and stop.get('received') is True and isinstance(stop.get('stop_id'), str):
            result['stop'] = {'id': stop['stop_id'], 'confirmed': stop.get('confirmed') is True}
        return result

    def command(self, body):
        if body != {'action': 'stop'}:
            raise ValueError('Use this AGV link to read status or stop the AGV.')
        return {'accepted': True, 'stopId': self.gateway.stop()}
