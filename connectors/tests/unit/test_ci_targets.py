"""CI splits the conformance suite over machines; no database may fall between the groups."""

import re
from importlib.metadata import entry_points
from pathlib import Path

ROOT = Path(__file__).parents[3]


def test_every_database_is_in_exactly_one_ci_group() -> None:
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    compose = (ROOT / "connectors/tests/containers/compose.yml").read_text()

    services = " ".join(re.findall(r"^ +services: (.+)$", workflow, re.M)).split()
    declared = re.findall(r"^  (\w+):(?: +#.*)?$", compose.split("\nservices:\n")[1], re.M)
    assert sorted(services) == sorted(declared)

    prefixes = ",".join(re.findall(r"^ +targets: (.+)$", workflow, re.M)).split(",")
    assert sorted(prefixes) == sorted(e.name for e in entry_points(group="dbchangelab.adapters"))
