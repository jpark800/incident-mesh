"""The AWS demo environment's own code: the `checkout` service and its traffic generator.

They stand in for a system outside IncidentMesh, so they import nothing from it, only the standard
library and boto3. `infra/package.sh` zips this folder on its own as `dist/demo.zip`, which keeps
each published version of `checkout` small.
"""
