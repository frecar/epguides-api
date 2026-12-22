from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONDITION = "${{ steps.osv-scope.outputs.changed == 'true' }}"


def test_the_pull_request_dependency_scan_runs_only_for_a_lockfile_change() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["audit"]["steps"]
    checkout = steps[0]
    assert checkout["with"]["fetch-depth"] == 2
    ids = [step.get("id") for step in steps]
    scope = ids.index("osv-scope")
    assert all(step["if"] == CONDITION for step in steps[scope + 1 :])
