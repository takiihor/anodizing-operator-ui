"""Serve the Operator UI with simulation or PLC monitoring on loopback."""

import argparse
from contextlib import ExitStack
from fcntl import LOCK_EX, LOCK_NB, flock
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
from threading import Lock
from urllib.parse import urlsplit
from zoneinfo import ZoneInfoNotFoundError

from .agv_client import AgvClient, ControllerUnavailable
from .agv_module import AgvController
from .job_gateway import (GatewayAgvMonitor, IPCJobGateway, IPCStationVisitGateway, JobGatewayUnavailable,
                          MockStationVisit, SupervisedStationVisit, running_mock_ipc)
from .job_gateway.operator_arm import OperatorArm
from .job_gateway.production import ProductionGateway
from .line import OperatorLine
from .plc_module import DoorPilot, PLCMonitor, monitoring_status
from .recipe_test import RecipeTest

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / 'frontend' / 'dist'
ASSET = re.compile(r'/assets/[A-Za-z0-9_-]+\.(js|css)')
PAGES = ('/', '/manual', '/recipes', '/settings', '/agv')
MIME = {'js': 'text/javascript; charset=utf-8', 'css': 'text/css; charset=utf-8'}
RECIPE_ACTIONS = ('select-recipe', 'save-recipe', 'delete-recipe')
MONITOR_ACTIONS = (*RECIPE_ACTIONS, 'tank-setup', 'tank-setup-default')
ONSITE_ARM_PATH = '/api/agv/operator-arm'


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, dist=DIST, recipe_path=None, agv_controller_port=None, tank_path=None, plc_monitor=None,
                 door_pilot=None, agv_controller=None, agv_api_only=False, job_gateway=None, mock_station_visit=None,
                 station_visit_test=None, supervised_station_visit=None, mode_peer_port=None, onsite_arm=None,
                 production=None):
        self.dist = dist
        self.mode_peer_port = mode_peer_port
        self.agv_api_only = agv_api_only
        self.line = None if agv_api_only else OperatorLine(recipe_path=recipe_path, tank_path=tank_path)
        self.agv = agv_controller if agv_controller is not None else (
            AgvClient(agv_controller_port) if agv_controller_port is not None else AgvController())
        self.plc_monitor = plc_monitor
        self.production = production
        # A live console can test the selected recipe on a private simulator before running it.
        self.recipe_test = RecipeTest() if (plc_monitor is not None or production is not None) and not agv_api_only else None
        self.recipe_commands = Lock()
        self.door_pilot = door_pilot
        self.job_gateway = job_gateway
        self.mock_station_visit = mock_station_visit
        self.station_visit_test = station_visit_test
        self.supervised_station_visit = supervised_station_visit
        self.onsite_arm = onsite_arm if supervised_station_visit is not None else None
        if mock_station_visit is not None:
            self.line.mode = 'manual'
            self.mock_commands = Lock()
        self.token = secrets.token_urlsafe(32)
        super().__init__(('127.0.0.1', port), Handler)
        actual_port = self.server_address[1]
        self.hosts = {f'127.0.0.1:{actual_port}', f'localhost:{actual_port}'}

    def confirm_onsite_arm(self, body):
        job_id, operator, key = (body.get(field) for field in ('jobId', 'operator', 'key'))
        if not isinstance(job_id, str) or not job_id or body.get('confirmed') is not True:
            raise ValueError('Confirm the on-site safety checks for the pending move.')
        if not isinstance(operator, str) or not 1 <= len(operator.strip()) <= 80:
            raise ValueError('Enter your name, up to 80 characters.')
        if not isinstance(key, str) or not 1 <= len(key.strip()) <= 512:
            raise ValueError('Enter the on-site operator key.')
        self.supervised_station_visit.confirm_arm(job_id, operator.strip(), key.strip(), self.onsite_arm)
        return {'requested': True}

    def server_close(self):
        for visit in (self.mock_station_visit, self.station_visit_test, self.supervised_station_visit):
            if visit is not None:
                visit.close()
        if isinstance(self.agv, AgvController):
            self.agv.close()
        super().server_close()

    def line_status(self, status, *, revalidate_plc=False):
        if self.job_gateway is not None:
            status['jobGatewayMode'] = 'read'
        if isinstance(self.agv, GatewayAgvMonitor):
            status['agvSource'] = 'ipc-gateway'
            status['agvTankStations'] = self.agv.tank_stations
        if self.station_visit_test is not None:
            status['stationVisitTest'] = self.station_visit_test.snapshot()
        if self.supervised_station_visit is not None:
            status['jobGatewayMode'] = 'supervised'
            visit = self.supervised_station_visit.snapshot()
            status['dryRun'] = visit.pop('dryRun')
            status['stationVisit'] = visit
        if self.mock_station_visit is not None:
            status['jobGatewayMode'] = 'mock'
            visit = self.mock_station_visit.snapshot()
            job = visit['job'] or {}
            state, tank = job.get('state'), job.get('tank')
            arrived = state == 'done'
            status['mockStationVisit'] = visit
            status['agv'] = {'station': tank if arrived else None, 'stationConfirmed': arrived,
                             'destination': tank if state in ('accepted', 'running') else None,
                             'moving': state == 'running'}
            status['run']['blockers'] = ['The mock gateway demo runs Manual station visits.']
        if self.plc_monitor is None and self.production is None:
            return status
        if self.recipe_test is not None:
            status['recipeTest'] = self.recipe_test.snapshot()
        if self.production is not None:
            sample, status['production'] = self.production.sample()
            return monitoring_status(status, sample)
        sample = self.plc_monitor.snapshot(revalidate=revalidate_plc)
        result = monitoring_status(status, sample)
        if self.door_pilot is not None:
            result['doorPilot'] = self.door_pilot.status(sample)
        return result

    def agv_command(self, body):
        if isinstance(self.agv, GatewayAgvMonitor) and body == {'action': 'stop'}:
            with ExitStack() as stack:
                if self.production is not None:
                    stack.enter_context(self.production.stopping())
                if self.supervised_station_visit is not None:
                    stack.enter_context(self.supervised_station_visit.stopping())
                return self.agv.command(body)
        return self.agv.command(body)

    def line_command(self, body):
        action = body.get('action')
        if action == 'production':
            if self.production is None:
                raise ValueError('The IPC production integration is disabled on this console.')
            with self.recipe_commands:
                if self.recipe_test.running():
                    raise ValueError('Stop the recipe test before requesting a production operation.')
                if self.supervised_station_visit is not None:
                    visit = self.supervised_station_visit.snapshot()
                    if visit['busy'] or (visit['job'] or {}).get('state') == 'unknown':
                        raise ValueError('Wait for the station visit to finish or reconcile its status on the IPC.')
                recipe = self.line.recipe_for_production() if body.get('operation') == 'start' else None
                self.production.submit(body, recipe)
            return self.line_status(self.line.snapshot())
        if action == 'dry-run':
            return self.line_status(self.start_dry_run(body))
        if action == 'station-visit':
            if set(body) != {'action', 'tank', 'confirmed'} or body.get('confirmed') is not True:
                raise ValueError('Confirm the requested station visit.')
            if self.supervised_station_visit is not None:
                with self.recipe_commands:
                    self.check_production_idle()
                    self.supervised_station_visit.start(body.get('tank'))
                return self.line_status(self.line.snapshot())
            if self.mock_station_visit is None:
                raise ValueError('Live station visits are disabled in IPC status mode.')
        if action == 'recipe-test':
            if self.recipe_test is None:
                raise ValueError('Recipe test runs are available on the live console.')
            with self.recipe_commands:
                operation = body.get('operation')
                if operation == 'start':
                    self.check_production_idle()
                    if self.supervised_station_visit is not None and self.supervised_station_visit.dry_run_active():
                        raise ValueError('Wait for the dry run to finish before starting a recipe test.')
                    self.recipe_test.start(self.line.recipe_library_selected(), body)
                elif operation == 'stop':
                    self.recipe_test.stop()
                else:
                    raise ValueError('Choose to start or stop the recipe test run.')
            return self.line_status(self.line.snapshot())
        if action == 'test-station-visit':
            if self.station_visit_test is None:
                raise ValueError('The simulated station visit is unavailable.')
            self.station_visit_test.start(3)
            return self.line_status(self.line.snapshot())
        if self.mock_station_visit is not None:
            return self.line_status(self.mock_line_command(body))
        if action == 'plc-door':
            if self.door_pilot is None:
                raise ValueError('The PLC door pilot is disabled.')
            self.door_pilot.command(body)
            return self.line_status(self.line.snapshot())
        if (self.plc_monitor is not None or self.production is not None) and action not in MONITOR_ACTIONS:
            raise ValueError('Line controls are disabled during PLC monitoring.')
        if (action in RECIPE_ACTIONS and (self.recipe_test is not None or self.supervised_station_visit is not None)
                or self.production is not None and action in ('tank-setup', 'tank-setup-default')):
            with self.recipe_commands:
                self.check_production_idle()
                if self.recipe_test is not None and self.recipe_test.running():
                    raise ValueError('Stop the recipe test or wait for it to finish before changing recipes.')
                if self.supervised_station_visit is not None and self.supervised_station_visit.dry_run_active():
                    raise ValueError('Stop the dry run or wait for it to finish before changing recipes.')
                status = self.line.command(body)
            return self.line_status(status)
        return self.line_status(self.line.command(body))

    def check_production_idle(self):
        if self.production is not None and self.production.sample()[1]['busy']:
            raise ValueError('Wait for the IPC production operation to finish or be reconciled.')

    def start_dry_run(self, body):
        visit = self.supervised_station_visit
        if visit is None or not isinstance(self.agv, GatewayAgvMonitor):
            raise ValueError('Start this dry run from a supervised AGV console.')
        if (set(body) != {'action', 'recipeId', 'revision', 'confirmed'} or body.get('confirmed') is not True
                or not isinstance(body.get('recipeId'), str) or type(body.get('revision')) is not int):
            raise ValueError('Confirm the selected dry run before requesting AGV movement.')
        with self.recipe_commands:
            self.check_production_idle()
            recipe = self.line.recipe_library_selected()
            if (body['recipeId'], body['revision']) != (recipe['id'], recipe['revision']):
                raise ValueError('The selected recipe changed. Review it before starting.')
            if self.recipe_test is not None and self.recipe_test.running():
                raise ValueError('Stop the recipe test before starting a dry run.')
            status = self.line.snapshot()
            if status['run']['state'] == 'running' or status['agv']['moving']:
                raise ValueError('Wait for the current run or AGV move to finish.')
            visit.start_route(recipe)
            return status

    def mock_line_command(self, body):
        with self.mock_commands:
            action = body.get('action')
            if action == 'start':
                raise ValueError('Use Manual to request the mock station visit.')
            if self.mock_station_visit.snapshot()['busy']:
                raise ValueError('Wait for the mock station visit to finish.')
            if action not in ('move', 'station-visit'):
                return self.line.command(body)
            status = self.line.snapshot()
            if status['mode'] != 'manual':
                raise ValueError('Switch to Manual to request the mock station visit.')
            self.mock_station_visit.start(body.get('tank'))
            return status


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def reply(self, status, body, mime='application/json; charset=utf-8', cache='no-store'):
        if not isinstance(body, bytes):
            body = json.dumps(body, allow_nan=False).encode()
        self.send_response(status)
        for name, value in (
            ('Content-Type', mime),
            ('Content-Length', str(len(body))),
            ('Cache-Control', cache),
            ('X-Content-Type-Options', 'nosniff'),
            ('Content-Security-Policy', "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"),
        ):
            self.send_header(name, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def authorized(self, api=False):
        host = self.headers.get('Host')
        origin = self.headers.get('Origin')
        token = self.headers.get('X-Operator-Token', '')
        return (host in self.server.hosts and origin in (None, f'http://{host}')
                and (not api or secrets.compare_digest(token.encode(), self.server.token.encode())))

    def do_GET(self):
        path = urlsplit(self.path).path
        token_request = path == '/api/line/token'
        if not self.authorized(api=path.startswith('/api/') and not token_request):
            return self.reply(HTTPStatus.FORBIDDEN, {'error': 'Request is not authorized.'})
        if token_request:
            return self.reply(HTTPStatus.OK, {'token': self.server.token})
        if self.server.agv_api_only and path != '/api/agv/status':
            return self.reply(HTTPStatus.NOT_FOUND, {'error': 'This service hosts the AGV API.'})
        if path == '/api/line/status':
            return self.reply(HTTPStatus.OK, self.server.line_status(self.server.line.snapshot()))
        if path == '/api/plc/check':
            if self.server.plc_monitor is None and self.server.production is None:
                return self.reply(HTTPStatus.BAD_REQUEST, {'error': 'Live PLC monitoring is disabled.'})
            plc = self.server.line_status(self.server.line.snapshot(), revalidate_plc=True)['plc']
            if plc['quality'] != 'live':
                return self.reply(HTTPStatus.SERVICE_UNAVAILABLE, {'error': 'No fresh reading received from the PLC.'})
            return self.reply(HTTPStatus.OK, plc)
        if path == '/api/line/recipes':
            return self.reply(HTTPStatus.OK, self.server.line.recipe_library())
        if path == '/api/agv/status':
            try:
                return self.reply(HTTPStatus.OK, self.server.agv.status())
            except (ControllerUnavailable, JobGatewayUnavailable, ValueError) as error:
                return self.reply(HTTPStatus.SERVICE_UNAVAILABLE, {
                    'error': str(error), 'setupUrl': self.server.agv.setup_url,
                })
        if path == '/api/job-gateway/status':
            gateway = self.server.job_gateway
            if gateway is None:
                return self.reply(HTTPStatus.OK, {'configured': False})
            try:
                return self.reply(HTTPStatus.OK, gateway.snapshot())
            except JobGatewayUnavailable as error:
                return self.reply(HTTPStatus.SERVICE_UNAVAILABLE, {'error': str(error)})
        if path in PAGES:
            page = (self.server.dist / 'index.html').read_bytes()
            page = page.replace(b'__TOKEN__', self.server.token.encode())
            if isinstance(self.server.agv, GatewayAgvMonitor):
                page = page.replace(b'</head>', b'<meta name="operator-ipc-stop" content="enabled">\n</head>', 1)
            if self.server.onsite_arm is not None:
                tag = f'<meta name="operator-onsite-arm-port" content="{self.server.server_port}">'
                page = page.replace(b'</head>', tag.encode() + b'\n</head>', 1)
            if self.server.mode_peer_port is not None:
                tag = f'<meta name="operator-mode-peer-port" content="{self.server.mode_peer_port}">'
                page = page.replace(b'</head>', tag.encode() + b'\n</head>', 1)
            return self.reply(HTTPStatus.OK, page, 'text/html; charset=utf-8')
        if match := ASSET.fullmatch(path):
            asset = self.server.dist / path.lstrip('/')
            if asset.is_file():
                return self.reply(HTTPStatus.OK, asset.read_bytes(), MIME[match[1]],
                                  cache='public, max-age=31536000, immutable')
        return self.reply(HTTPStatus.NOT_FOUND, {'error': 'Not found.'})

    def do_POST(self):
        if not self.authorized(api=True):
            return self.reply(HTTPStatus.FORBIDDEN, {'error': 'Request is not authorized.'})
        path = urlsplit(self.path).path
        if path not in ('/api/line/command', '/api/agv/command', ONSITE_ARM_PATH) or (
                self.server.agv_api_only and path != '/api/agv/command'):
            return self.reply(HTTPStatus.NOT_FOUND, {'error': 'Not found.'})
        if path == ONSITE_ARM_PATH:
            if self.server.onsite_arm is None:
                return self.reply(HTTPStatus.NOT_FOUND, {'error': 'Not found.'})
            if self.headers.get('Origin') != f"http://{self.headers.get('Host')}":
                return self.reply(HTTPStatus.FORBIDDEN, {'error': 'Confirm Arm from the on-site Operator UI.'})
        try:
            lengths = self.headers.get_all('Content-Length', [])
            if (self.headers.get('Transfer-Encoding') or len(lengths) != 1
                    or self.headers.get_content_type() != 'application/json'
                    or not 0 < (length := int(lengths[0])) <= 8192):
                raise ValueError('Send a bounded JSON request.')
            try:
                body = json.loads(self.rfile.read(length))
            except (UnicodeError, json.JSONDecodeError) as error:
                raise ValueError('Send a valid JSON request.') from error
            if not isinstance(body, dict):
                raise ValueError('Send a JSON object.')
            if path == ONSITE_ARM_PATH:
                result = self.server.confirm_onsite_arm(body)
            elif path == '/api/agv/command':
                result = self.server.agv_command(body)
            else:
                result = self.server.line_command(body)
        except ValueError as error:
            return self.reply(HTTPStatus.BAD_REQUEST, {'error': str(error)})
        except (ControllerUnavailable, JobGatewayUnavailable) as error:
            return self.reply(HTTPStatus.SERVICE_UNAVAILABLE, {'error': str(error)})
        except OSError as error:
            self.log_error('Could not save line data: %s', error)
            return self.reply(HTTPStatus.INTERNAL_SERVER_ERROR, {'error': 'Could not save the change to disk.'})
        return self.reply(HTTPStatus.OK, result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8871)
    parser.add_argument('--mode-peer-port', type=int, default=os.environ.get('ANODIZING_OPERATOR_MODE_PEER_PORT'),
                        help='Loopback port of the other console shown in the mode switch.')
    parser.add_argument('--agv-controller-port', type=int, default=os.environ.get('ANODIZING_AGV_CONTROLLER_PORT'),
                        help='Loopback or forwarded port for the ipc or legacy AGV backend.')
    parser.add_argument('--agv-mode', choices=('simulator', 'serial', 'wired', 'ipc', 'legacy', 'ipc-gateway'),
                        default=os.environ.get('ANODIZING_AGV_MODE'))
    parser.add_argument('--agv-api-only', action='store_true', help='Run the AGV API on the robot IPC.')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('Port must be 1 to 65535.')
    if args.mode_peer_port is not None and (not 1 <= args.mode_peer_port <= 65535 or args.mode_peer_port == args.port):
        parser.error('The mode switch needs a different port from 1 to 65535.')
    controller_port = 8870 if args.agv_controller_port is None else args.agv_controller_port
    agv_mode = args.agv_mode or ('simulator' if args.agv_controller_port is None else 'legacy')
    if not 1 <= controller_port <= 65535:
        parser.error('AGV controller port must be 1 to 65535.')
    if args.agv_api_only and agv_mode in ('ipc', 'legacy', 'ipc-gateway'):
        parser.error('The AGV-only API must own a local AGV link.')
    if agv_mode in ('ipc', 'legacy'):
        if controller_port == args.port:
            parser.error('Use a different port for the AGV controller.')
        agv = AgvClient(controller_port, native=agv_mode == 'ipc')
    elif agv_mode != 'ipc-gateway':
        try:
            agv = AgvController(agv_mode, port=os.environ.get('ANODIZING_AGV_DEVICE'),
                                address=os.environ.get('ANODIZING_AGV_ADDRESS'),
                                channel=os.environ.get('ANODIZING_AGV_CHANNEL'))
        except ValueError as error:
            parser.error(str(error))
    if not args.agv_api_only and not (DIST / 'index.html').is_file():
        parser.error('Build the frontend first with npm ci and npm run build in frontend/.')
    plc_mode = 'simulation' if args.agv_api_only else os.environ.get('ANODIZING_PLC_MODE', 'simulation')
    if plc_mode not in ('simulation', 'monitor', 'door-pilot', 'ipc-gateway'):
        parser.error('ANODIZING_PLC_MODE must be simulation, monitor, door-pilot or ipc-gateway.')
    if plc_mode == 'ipc-gateway' and agv_mode != 'ipc-gateway':
        parser.error('IPC PLC monitoring requires the IPC gateway AGV mode.')
    try:
        plc = PLCMonitor.from_environment(os.environ) if plc_mode in ('monitor', 'door-pilot') else None
    except (ValueError, OverflowError, ZoneInfoNotFoundError):
        parser.error('Check the supplier URL, API key and PLC timestamp settings.')
    gateway_mode = os.environ.get('ANODIZING_JOB_GATEWAY_MODE', 'read')
    onsite_arm = os.environ.get('ANODIZING_ONSITE_ARM') == '1'
    if gateway_mode not in ('read', 'mock', 'supervised'):
        parser.error('ANODIZING_JOB_GATEWAY_MODE must be read, mock or supervised.')
    if gateway_mode == 'mock' and (args.agv_api_only or plc_mode != 'simulation' or agv_mode != 'simulator'):
        parser.error('Use the operator console with simulated PLC and AGV links for the mock gateway demo.')
    if gateway_mode == 'supervised' and (args.agv_api_only or agv_mode != 'ipc-gateway'):
        parser.error('Supervised station visits require the IPC gateway AGV mode.')
    if onsite_arm and gateway_mode != 'supervised':
        parser.error('On-site Arm requires supervised station visits.')
    try:
        gateway_client = IPCStationVisitGateway if gateway_mode == 'supervised' else IPCJobGateway
        job_gateway = (gateway_client.from_environment(os.environ)
                       if gateway_mode != 'mock' and not args.agv_api_only else None)
    except ValueError as error:
        parser.error(str(error))
    if agv_mode == 'ipc-gateway':
        if job_gateway is None:
            parser.error('Configure the IPC job gateway to monitor AGV feedback.')
        agv = GatewayAgvMonitor(job_gateway)
    state = ROOT / '.runtime'
    with ExitStack() as stack:
        pilot = None
        mock_visit = None
        station_visit_test = None
        supervised_visit = None
        if gateway_mode == 'mock':
            job_gateway = stack.enter_context(running_mock_ipc())
            mock_visit = MockStationVisit(job_gateway)
        elif job_gateway is not None:
            station_visit_test = MockStationVisit(stack.enter_context(running_mock_ipc()), repeatable=True)
        if gateway_mode == 'supervised':
            try:
                state.mkdir(parents=True, exist_ok=True)
                owner = stack.enter_context((state / 'ipc-station-visit.lock').open('a'))
                flock(owner, LOCK_EX | LOCK_NB)
            except OSError:
                parser.error('Could not obtain exclusive access for supervised station visits.')
            supervised_visit = SupervisedStationVisit(job_gateway)
        if plc_mode == 'door-pilot':
            try:
                state.mkdir(parents=True, exist_ok=True)
                owner = stack.enter_context((state / 'plc-door-pilot.lock').open('a'))
                flock(owner, LOCK_EX | LOCK_NB)
                pilot = DoorPilot(plc, state / 'plc-door-pilot.json')
            except BlockingIOError:
                parser.error('A door pilot is already running from this checkout.')
            except (OSError, ValueError, KeyError, TypeError):
                parser.error('The door pilot record could not be loaded. Verify its PLC endpoint and physical door state.')
        server = stack.enter_context(Server(args.port, recipe_path=state / f'recipes-{args.port}.json',
                                           tank_path=state / f'tanks-{args.port}.json',
                                           agv_controller=agv, plc_monitor=plc, door_pilot=pilot,
                                           agv_api_only=args.agv_api_only, job_gateway=job_gateway,
                                           mock_station_visit=mock_visit, station_visit_test=station_visit_test,
                                           supervised_station_visit=supervised_visit, mode_peer_port=args.mode_peer_port,
                                           onsite_arm=OperatorArm() if onsite_arm else None,
                                           production=ProductionGateway(job_gateway) if plc_mode == 'ipc-gateway' else None))
        service = 'AGV API' if args.agv_api_only else f'Operator {plc_mode}'
        print(f'{service}: http://127.0.0.1:{args.port}/', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
