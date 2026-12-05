"""The AgentCore Gateway's targets and AgentCore Policy's rules, for the agent stack (#138, #139):
one target per namespace the AWS sources file names, with the definitions of the tools it serves,
listed from the tool servers themselves, and the Cedar policies for those tools. `infra/package.sh`
writes them to `dist/gateway.json`.
"""

import json
import sys
from pathlib import Path

from incimesh.adapters.aws.gateway import gateway_policies
from incimesh.app.composition import gateway_targets
from incimesh.app.config import load_sources

if __name__ == "__main__":
    catalog = load_sources(Path(sys.argv[1]))
    targets = gateway_targets(catalog)
    policies = gateway_policies(targets, list(catalog.services))
    print(json.dumps({"targets": targets, "policies": policies}, indent=2))
