"""Every AWS role the foundation makes carries the permissions boundary (PT-381), but the
approved apply's own: infra/aws/foundation/ci-apply.tf. A role without it is one nothing caps,
and an approved apply couldn't change it."""

import re
from pathlib import Path

FOUNDATION = Path(__file__).resolve().parent.parent / "infra/aws/foundation"
ROLE = re.compile(r'^resource "aws_iam_role" "(\w+)" \{\n(.*?)^\}', re.M | re.S)


def test_every_role_but_the_applys_has_the_boundary() -> None:
    roles = {n: b for f in FOUNDATION.glob("*.tf") for n, b in ROLE.findall(f.read_text())}
    assert "ci" in roles, "no roles found: the test lost its subject"
    boundary = "permissions_boundary = aws_iam_policy.boundary.arn"
    assert [n for n, body in roles.items() if boundary not in body] == ["ci_apply"]
