"""Play the documented lottery scenario end to end through the scenario runner."""
from pathlib import Path
from tempfile import TemporaryDirectory

from service.application import Application
from service.domain.workflow import ACTIONS, REPLAY_ACTIONS, configure
from service.scenario import load_steps, play
from tests.test_domain_workflow import Workbench


class LotteryScenarioTests(Workbench):
    def test_lottery_demo_fixture_passes_every_step(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        app = Application(Path(directory.name) / "lottery.sqlite3", configure, ACTIONS, REPLAY_ACTIONS)
        path = Path(__file__).resolve().parents[1] / "fixtures" / "lottery-demo.json"
        report = play(app, load_steps(path))
        self.assertEqual(report["passed"], len(report["steps"]))
        redeem = [step for step in report["steps"] if step["action"] == "redeem-lottery-lot"]
        self.assertEqual(len(redeem), 2)
        self.assertTrue(all(step["result"]["printed"] for step in redeem))
        self.assertEqual([step["result"]["already_redeemed"] for step in redeem], [False, True])
