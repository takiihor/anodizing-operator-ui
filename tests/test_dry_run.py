from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from backend.job_gateway import running_mock_ipc
from backend.line import OperatorLine
from backend.recipe_test import RecipeTest
from backend.server import Server
from test_mock_station_visit import SupervisedIPC, mock_console


def dry_run_body(stops, repeats=1):
    return {
        'action': 'save-recipe', 'kind': 'dry-run', 'name': 'AGV track check',
        'repeatCount': repeats, 'steps': [
            {'tank': tank, 'waitSeconds': wait_seconds} for tank, wait_seconds in stops
        ],
    }


def start_body(recipe):
    return {'action': 'dry-run', 'recipeId': recipe['id'], 'revision': recipe['revision'], 'confirmed': True}


class DryRunIPC(SupervisedIPC):
    stations = (2, 3)

    def __init__(self, *, station=1):
        super().__init__(station=station)
        self.arrivals = {}
        self.invalid_hold = False

    def _advance(self, now):
        job_id = self.active_job_id
        super()._advance(now)
        if job_id is not None and self.jobs[job_id].get('outcome') == 'succeeded':
            self.station = self.jobs[job_id]['station']
            self.arrivals[job_id] = now
            if self.invalid_hold:
                self.jobs[job_id]['result']['hold']['stopped'] = False


def follow_route(request, match, timeout=10):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        status = request()
        route = status['dryRun']
        if route is not None and match(route, status):
            return route
        sleep(.04)
    raise AssertionError(f'Dry run did not reach the expected state: {status["dryRun"]}')


class DryRunRecipeTest(unittest.TestCase):
    def test_dry_run_saves_waits_and_passes_in_the_existing_recipe_library(self):
        with TemporaryDirectory() as directory:
            file = Path(directory) / 'recipes.json'
            line = OperatorLine(recipe_path=file)
            body = dry_run_body([(1, 5), (2, 0), (1, 2)], 3)
            recipe = line.command(body)['recipe']
            line = OperatorLine(recipe_path=file)
            self.assertEqual(recipe, line.recipe_library_selected())
            self.assertEqual(recipe['steps'], body['steps'])
            self.assertEqual(recipe['repeatCount'], 3)
            updated = line.command({**body, 'id': recipe['id'], 'revision': recipe['revision'], 'repeatCount': 4})
            self.assertEqual(updated['recipe']['revision'], recipe['revision'] + 1)
            self.assertEqual(updated['recipe']['repeatCount'], 4)
            with self.assertRaisesRegex(ValueError, 'supervised AGV console'):
                line.command({'action': 'start'})
            with self.assertRaisesRegex(ValueError, 'supervised AGV console'):
                RecipeTest().start(recipe, {'recipeId': recipe['id'], 'revision': recipe['revision']})
            self.assertNotIn('kind', line.command({'action': 'select-recipe', 'id': 'line-test'})['recipe'])

    def test_dry_run_validates_waits_tanks_and_passes(self):
        line = OperatorLine()
        for stops, repeats in (
            ([(1, -1)], 1), ([(1, 2.5)], 1), ([(1, True)], 1),
            ([(17, 1)], 1), ([(0, 1)], 1), ([(1, 1)], 0), ([(1, 1)], True),
        ):
            with self.subTest(stops=stops, repeats=repeats), self.assertRaises(ValueError):
                line.command(dry_run_body(stops, repeats))
        with self.assertRaisesRegex(ValueError, 'whole-second wait'):
            line.command({**dry_run_body([(1, 1)]), 'steps': [{'tank': 1, 'waitSeconds': 1, 'plcTime': 1}]})
        self.assertEqual(line.recipe_library()['selected'], 'line-test')

    def test_dry_run_cannot_start_on_a_simulation_console(self):
        with Server(0) as server:
            recipe = server.line_command(dry_run_body([(1, 1)]))['recipe']
            with self.assertRaisesRegex(ValueError, 'supervised AGV console'):
                server.line_command(start_body(recipe))


class SupervisedDryRunTest(unittest.TestCase):
    def test_dry_run_arms_waits_at_each_tank_and_repeats_with_one_lease(self):
        state = DryRunIPC()
        with (patch.multiple('backend.job_gateway.mock_ipc', LEASE_SECONDS=3, ARRIVAL_SECONDS=.2, ARM_DELAY=.05),
              running_mock_ipc(state) as gateway, mock_console(gateway, supervised=True) as request):
            recipe = request(dry_run_body([(1, 2), (2, 0)], 2))['recipe']
            request(start_body(recipe))
            pending = follow_route(request, lambda route, _: route['job']['state'] == 'waiting_for_arm')
            self.assertEqual(pending['job']['arm']['owner'], 'operator-ui')
            self.assertEqual(state.jobs, {})
            with self.assertRaises(HTTPError) as edits:
                request({'action': 'select-recipe', 'id': 'line-test'})
            with edits.exception as response:
                self.assertIn('Stop the dry run', json.load(response)['error'])
            with self.assertRaises(HTTPError) as manual:
                request({'action': 'station-visit', 'tank': 2, 'confirmed': True})
            manual.exception.close()
            state.allow_arm.set()
            dwell = follow_route(request, lambda route, _: route['waitRemainingSeconds'] == 2)
            self.assertEqual((dwell['passNumber'], dwell['step']), (1, 0))
            self.assertEqual([job['station'] for job in state.jobs.values()], [2])
            final = follow_route(request, lambda route, status: not status['stationVisit']['busy'])
            self.assertEqual((final['state'], final['passNumber'], final['step']), ('complete', 2, 1))
            self.assertEqual(request({'action': 'select-recipe', 'id': 'line-test'})['recipe']['id'], 'line-test')

        submits = [body for method, path, body in state.calls if method == 'POST' and path == '/v1/submit']
        self.assertEqual([job['params'] for job in submits], [{'station': 2}, {'station': 3}] * 2)
        self.assertEqual(len({job['lease_id'] for job in submits}), 1)
        self.assertEqual(len({job['job_id'] for job in submits}), 4)
        self.assertEqual(sum(path == '/v1/claim' for _, path, _ in state.calls), 1)
        self.assertEqual(sum(path == '/v1/release' for _, path, _ in state.calls), 1)
        for waited, next_job in zip(submits[::2], submits[1::2]):
            self.assertGreaterEqual(state.jobs[next_job['job_id']]['accepted_at'] - state.arrivals[waited['job_id']], 2)
        heartbeats = [body['sequence'] for method, path, body in state.calls if method == 'POST' and path == '/v1/heartbeat']
        self.assertEqual(heartbeats, list(range(1, len(heartbeats) + 1)))
        self.assertGreaterEqual(len(heartbeats), 4)

    def test_stop_during_dwell_cancels_remaining_passes(self):
        state = DryRunIPC(station=2)
        state.allow_arm.set()
        with running_mock_ipc(state) as gateway, mock_console(gateway, supervised=True) as request:
            recipe = request(dry_run_body([(1, 4), (2, 0)], 2))['recipe']
            request(start_body(recipe))
            follow_route(request, lambda route, _: route['waitRemainingSeconds'] is not None)
            self.assertEqual(state.jobs, {})
            self.assertTrue(request({'action': 'stop'}, command_path='/api/agv/command')['accepted'])
            final = follow_route(request, lambda route, status: not status['stationVisit']['busy'])
            self.assertEqual(final['state'], 'stopped')
        self.assertEqual(state.jobs, {})

    def test_next_leg_rechecks_the_supervised_window(self):
        state = DryRunIPC(station=2)
        state.allow_arm.set()
        with running_mock_ipc(state) as gateway, mock_console(gateway, supervised=True) as request:
            recipe = request(dry_run_body([(1, 1), (2, 0)]))['recipe']
            request(start_body(recipe))
            follow_route(request, lambda route, _: route['waitRemainingSeconds'] is not None)
            state.window_open = False
            final = follow_route(request, lambda route, status: not status['stationVisit']['busy'])
            self.assertEqual(final['state'], 'refused')
            self.assertIn('travel window is closed', final['job']['message'])
        self.assertEqual(state.jobs, {})

    def test_stop_during_travel_prevents_the_next_move(self):
        state = DryRunIPC()
        state.allow_arm.set()
        with (patch.multiple('backend.job_gateway.mock_ipc', ARM_DELAY=.05, ARRIVAL_SECONDS=2),
              running_mock_ipc(state) as gateway, mock_console(gateway, supervised=True) as request):
            recipe = request(dry_run_body([(1, 0), (2, 0)], 2))['recipe']
            request(start_body(recipe))
            follow_route(request, lambda route, _: route['job']['state'] in ('accepted', 'running'))
            self.assertTrue(request({'action': 'stop'}, command_path='/api/agv/command')['accepted'])
            final = follow_route(request, lambda route, status: not status['stationVisit']['busy'])
            self.assertEqual(final['state'], 'stopped')
        self.assertEqual([job['station'] for job in state.jobs.values()], [2])

    def test_unconfirmed_arrival_ends_the_dry_run_without_a_second_move(self):
        state = DryRunIPC()
        state.invalid_hold = True
        state.allow_arm.set()
        with (patch.multiple('backend.job_gateway.mock_ipc', ARRIVAL_SECONDS=.2, ARM_DELAY=.05),
              running_mock_ipc(state) as gateway, mock_console(gateway, supervised=True) as request):
            recipe = request(dry_run_body([(1, 1), (2, 1)], 3))['recipe']
            request(start_body(recipe))
            final = follow_route(request, lambda route, status: not status['stationVisit']['busy'])
            self.assertEqual(final['state'], 'unknown')
            with self.assertRaises(HTTPError) as blocked:
                request(start_body(recipe))
            blocked.exception.close()
        self.assertEqual([job['station'] for job in state.jobs.values()], [2])

    def test_unmapped_tanks_and_changed_recipes_are_rejected_before_claiming(self):
        state = DryRunIPC()
        with running_mock_ipc(state) as gateway, mock_console(gateway, supervised=True) as request:
            recipe = request(dry_run_body([(1, 2), (5, 1)]))['recipe']
            for body, error in (({**start_body(recipe), 'revision': 99}, 'selected recipe changed'),
                                (start_body(recipe), 'mappings for tanks #5')):
                with self.assertRaises(HTTPError) as rejected:
                    request(body)
                with rejected.exception as response:
                    self.assertIn(error, json.load(response)['error'])
        self.assertEqual(state.calls, [])


if __name__ == '__main__':
    unittest.main()
