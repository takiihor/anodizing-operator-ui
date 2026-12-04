"""Submit one on-site Arm attestation through the native Dev Console."""

from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
import json
from urllib.parse import urlencode

from .ipc_client import JobGatewayRefused, JobGatewayUnavailable

NATIVE_HOST = 'dev.localhost:8880'


@dataclass(frozen=True)
class ArmLease:
    owner: str
    boot: str
    stop_generation: int


class OperatorArm:
    def confirm(self, lease, operator, key, still_pending):
        enrollment = self._request(
            'POST', '/operator-key', urlencode({'key': key}),
            {'Content-Type': 'application/x-www-form-urlencoded'},
        ).get('enrollment')
        if not isinstance(enrollment, str) or not enrollment:
            raise JobGatewayUnavailable('The Dev Console did not enroll this confirmation.')
        headers = {'X-Operator-Enrollment': enrollment}
        state = self._request('GET', '/api/agv', headers=headers)
        if state.get('module_arm_enrolled') is not True:
            raise JobGatewayRefused('The Dev Console did not authorize Arm for this operator.')

        session, connection = state.get('executor_session'), state.get('connection_id')
        # The native console exposes the current Arm review, while the module
        # lease ID is used for heartbeat and submission. The IPC advances the
        # control generation on every ownership change.
        arm_review = state.get('module_lease_id')
        if (state.get('owner') != lease.owner or not isinstance(arm_review, str) or not arm_review
                or state.get('executor_boot') != lease.boot or type(state.get('stop_generation')) is not int
                or state['stop_generation'] != lease.stop_generation
                or not isinstance(session, str) or not session or type(connection) is not int):
            raise JobGatewayRefused('The IPC control session changed. Check the pending move.')
        stop = state.get('executor_stop')
        if (state.get('connected') is not True or state.get('stale') is not False
                or state.get('executor_reachable') is not True or state.get('executor_control_compatible') is not True
                or any(state.get(field) is not False for field in (
                    'armed', 'arming', 'halt_pending', 'stop_unconfirmed', 'recovery_required',
                ))
                or (isinstance(stop, dict) and stop.get('confirmed') is False)
                or state.get('operator_check') or state.get('programme_motion_block')):
            raise JobGatewayRefused('The IPC is blocking Arm. Check the AGV status and safety conditions.')

        still_pending()
        self._request('POST', '/api/agv', json.dumps({
            'action': 'arm', 'armed': True, 'executor_owner': lease.owner,
            'executor_boot': lease.boot, 'executor_session': session,
            'stop_generation': lease.stop_generation, 'connection_id': connection,
            'module_attestation': {
                'confirmed': True, 'operator': operator, 'owner': lease.owner, 'lease_id': arm_review,
            },
        }), {**headers, 'Content-Type': 'application/json'}, arm=True)

    @staticmethod
    def _request(method, path, body=None, headers=None, *, arm=False):
        connection = HTTPConnection('127.0.0.1', 8880, timeout=8 if arm else 3)
        try:
            connection.request(method, path, body, {
                'Host': NATIVE_HOST, 'Origin': f'http://{NATIVE_HOST}', **(headers or {}),
            })
            with connection.getresponse() as response:
                if 400 <= response.status < 500:
                    message = ('The on-site operator key was rejected.' if path == '/operator-key'
                               else 'The Dev Console refused Arm. Check the AGV status and safety conditions.')
                    raise JobGatewayRefused(message)
                if response.status != 200:
                    raise OSError('Unexpected Dev Console response')
                limit = 1024 * 1024
                data = response.read(limit + 1)
                if len(data) > limit:
                    raise OSError('Dev Console response exceeded its size limit')
                result = json.loads(data)
                if not isinstance(result, dict):
                    raise OSError('Expected a Dev Console response object')
                return result
        except (OSError, HTTPException, UnicodeError, json.JSONDecodeError) as error:
            message = ('Arm receipt unavailable. Check the AGV and the visit status before trying again.'
                       if arm else 'The on-site Dev Console did not respond. Check that it is running.')
            raise JobGatewayUnavailable(message) from error
        finally:
            connection.close()
