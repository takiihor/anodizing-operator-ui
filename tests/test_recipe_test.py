import unittest

from backend.line import CHARGER, OperatorLine
from backend.recipe_test import RecipeTest
from backend.server import Server


class RecipeTestRunTest(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.test = RecipeTest(clock=lambda: self.now)
        self.recipe = OperatorLine(clock=lambda: self.now).recipe

    def start(self, **body):
        self.test.start(self.recipe, {'recipeId': self.recipe['id'], 'revision': self.recipe['revision'], **body})

    def test_runs_the_whole_recipe_from_the_agv_position_and_estimates_real_time(self):
        self.start(agvStart=CHARGER)
        snapshot = self.test.snapshot()
        self.assertEqual(snapshot['startPosition'], CHARGER)
        self.assertEqual(snapshot['estimate']['processSeconds'], sum(step['plcTime'] for step in self.recipe['steps']))
        self.assertGreater(snapshot['estimate']['travelSeconds'], 0)
        # Recipe targets are applied to the private simulator, so the test is not blocked by live setpoints.
        self.assertEqual(snapshot['run']['blockers'], [])
        self.assertEqual((snapshot['agv']['station'], snapshot['agv']['destination']), (CHARGER, 1))

        self.now = 10_000
        finished = self.test.snapshot()
        self.assertEqual(finished['run']['state'], 'complete')
        self.assertEqual(finished['agv']['station'], self.recipe['steps'][-1]['tank'])

    def test_restarting_needs_a_stopped_run_and_a_valid_start(self):
        self.start(agvStart=7)
        with self.assertRaisesRegex(ValueError, 'Stop the current test'):
            self.start(agvStart=7)
        self.test.stop()
        with self.assertRaisesRegex(ValueError, 'where the simulated AGV starts'):
            self.start(agvStart=99)
        self.start(agvStart=None)
        self.assertEqual(self.test.snapshot()['startPosition'], CHARGER)

    def test_simulation_console_has_no_separate_test_run(self):
        with Server(0) as server:
            self.assertIsNone(server.recipe_test)
            with self.assertRaisesRegex(ValueError, 'live console'):
                server.line_command({'action': 'recipe-test', 'operation': 'stop'})


if __name__ == '__main__':
    unittest.main()
