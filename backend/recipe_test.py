"""Test the selected recipe on a private simulator before running it on the live line.

The test never reaches the PLC, the IPC gateway or the AGV. It copies the selected recipe
into an in-memory simulated line, sets each recipe tank to its targets, places the simulated
AGV where the real one is, and runs the sequence with the simulator's timers and travel.
"""

from copy import deepcopy
from threading import Lock
from time import monotonic

from .line import CHARGER, OperatorLine


class RecipeTest:
    def __init__(self, clock=monotonic):
        self.line = OperatorLine(clock=clock)
        self.lock = Lock()
        self.recipe = None
        self.start_position = None
        self.estimate = None

    def start(self, recipe, body):
        if (body.get('recipeId'), body.get('revision')) != (recipe['id'], recipe['revision']):
            raise ValueError('The selected recipe changed. Review it before testing.')
        if recipe.get('kind') == 'dry-run':
            raise ValueError('Start this dry run from a supervised AGV console.')
        start = body.get('agvStart')
        if start is None:
            start = CHARGER
        if type(start) is not int or not (start == CHARGER or start in self.line.settings):
            raise ValueError('Choose where the simulated AGV starts.')
        with self.lock:
            line = self.line
            if line.snapshot()['run']['state'] == 'running':
                raise ValueError('Stop the current test run first.')
            line.reset()
            line.low_water = False
            line.station = start
            for step in recipe['steps']:
                settings = line.settings[step['tank']]
                settings['time'] = step['plcTime']
                if step['temperature'] is not None and 'temperature' in settings:
                    settings['temperature'] = step['temperature']
            test_recipe = deepcopy(recipe)
            line.library.update({test_recipe['id']: test_recipe}, test_recipe['id'])
            self.recipe = {key: recipe[key] for key in ('id', 'revision', 'name')}
            self.start_position = start
            self.estimate = self._estimate(recipe, start)
            line.command({'action': 'start', 'recipeId': recipe['id'], 'revision': recipe['revision']})

    def stop(self):
        with self.lock:
            self.line.command({'action': 'stop'})

    def running(self):
        with self.lock:
            return self.line.snapshot()['run']['state'] == 'running'

    def snapshot(self):
        with self.lock:
            if self.recipe is None:
                return {'recipe': None, 'run': None}
            status = self.line.snapshot()
            return {
                'recipe': self.recipe,
                'startPosition': self.start_position,
                'estimate': self.estimate,
                'run': status['run'],
                'agv': status['agv'],
                'simulatedTravel': status['simulatedTravel'],
                'timers': {tank['id']: {'timer': tank['timer'], 'timerDone': tank['timerDone']}
                           for tank in status['tanks']},
            }

    def _estimate(self, recipe, start):
        """Real-time estimate: each PLC timer at full length plus the AGV travel between steps."""
        line = self.line
        travel = 0.0
        position = start
        for step in recipe['steps']:
            if step['tank'] != position:
                line.station = position
                travel += line.travel_duration(step['tank'])
                position = step['tank']
        line.station = start
        process = sum(step['plcTime'] for step in recipe['steps'])
        return {'processSeconds': process, 'travelSeconds': round(travel, 1)}
