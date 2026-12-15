"""The Kyverno admission policies in deploy/policies/, evaluated by the Kyverno CLI.

The folder is a chart: each policy is rendered with the GitHub org it admits (PT-275).

The same engine version the cluster runs (deploy/argocd/platform/values.yaml pins the
chart), so a policy that passes here behaves the same at admission. The provenance cases go
to the real registry and Sigstore, using a real release. links' scripts/admission-check.sh
(kind e2e, step 8) proves the same verdicts through the live API server.
"""

import functools
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests import test_verify_image

ROOT = Path(__file__).resolve().parent.parent
POLICIES = ROOT / "deploy/policies"
ORG: str = yaml.safe_load((ROOT / "platform.yaml").read_text())["github"]["org"]
# kyverno-cli v1.20.0: the engine of Kyverno chart 3.10.0 (deploy/argocd/platform/values.yaml).
# test_the_cli_is_the_engine_the_chart_ships fails when a chart bump leaves it behind.
KYVERNO_CLI = (
    "ghcr.io/kyverno/kyverno-cli:v1.20.0"
    "@sha256:bd2b8b7c9d550ecf04e0bacaf351adce2f82ce67fd3f291075edcee7f8ab4ab4"
)
# v0.7.2's per-platform (linux/amd64) manifest: a real image from the release, but the
# attestation names the index digest only.
UNATTESTED_CHILD = "ghcr.io/easypeasyops/links/shortly@sha256:" + (
    "d4a610fb8ad3fa48a8df0089935b5d465e54001cf82daad4a47abaf06a4e95f9"
)
# A real release with valid provenance (tests/test_verify_image.py verifies the same one).
RELEASE = test_verify_image.RELEASE


def _docker() -> None:
    if (
        shutil.which("docker")
        and subprocess.run(["docker", "info"], capture_output=True).returncode == 0
    ):
        return
    if os.environ.get("CI"):
        pytest.fail("Docker is required for the admission policy tests in CI")
    pytest.skip("Docker not available")


def _pod(
    name: str, *images: str, init: tuple[str, ...] = (), ns: str = "shortly-prod"
) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "containers": [{"name": f"c{i}", "image": im} for i, im in enumerate(images)]
    }
    if init:
        spec["initContainers"] = [{"name": f"i{i}", "image": im} for i, im in enumerate(init)]
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": name, "namespace": ns},
        "spec": spec,
    }


APP_LABEL = "easypeasyops.github.io/app"


def _namespace_labels(ns: str) -> dict[str, str]:
    """The labels the apps ApplicationSet gives an app namespace, <app>-<env>; none for others."""
    app, _, env = ns.rpartition("-")
    if env not in ("staging", "prod"):
        return {}
    return {APP_LABEL: app, "easypeasyops.github.io/env": env}


def _apply(
    tmp_path: Path,
    policy: str,
    pods: list[dict[str, Any]],
    results: list[dict[str, Any]] | None = None,
) -> dict[str, tuple[str, str]]:
    """Run `kyverno apply`; return {pod name: (result, message)}, and add the policy
    report's raw results to `results` when given. The pods' namespaces are
    labelled as the apps ApplicationSet labels them (given to the CLI both as Namespace
    objects, for namespaceObject, and as its values file's namespaceSelector)."""
    work = tmp_path / "kyverno"
    work.mkdir()
    (work / "policy.yaml").write_text(policy)
    namespaces = sorted({p["metadata"]["namespace"] for p in pods})
    labels = {ns: {"kubernetes.io/metadata.name": ns, **_namespace_labels(ns)} for ns in namespaces}
    ns_objects = [
        {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": ns, "labels": ls}}
        for ns, ls in labels.items()
    ]
    (work / "pods.yaml").write_text(yaml.safe_dump_all([*ns_objects, *pods]))
    values = {
        "apiVersion": "cli.kyverno.io/v1alpha1",
        "kind": "Value",
        "metadata": {"name": "values"},
        "namespaceSelector": [{"name": ns, "labels": ls} for ns, ls in labels.items()],
    }
    (work / "values.yaml").write_text(yaml.safe_dump(values))
    work.chmod(0o755)
    for f in work.iterdir():
        f.chmod(0o644)
    cmd = ["docker", "run", "--rm", "--network", "host", "-v", f"{work}:/w:ro", "-w", "/w"]
    # Behind an HTTPS proxy (local sandboxes): pass it through, with its CA if given.
    for var in ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY"):
        if os.environ.get(var):
            cmd += ["-e", var]
    if ca := os.environ.get("SSL_CERT_FILE"):
        cmd += ["-v", f"{ca}:/ca.crt:ro", "-e", "SSL_CERT_FILE=/ca.crt"]
    cmd += [KYVERNO_CLI, "apply", "policy.yaml", "--resource", "pods.yaml",
            "--values-file", "values.yaml", "--policy-report"]  # fmt: skip
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    report = yaml.safe_load(result.stdout) if result.stdout.strip() else None
    assert report, result.stdout + result.stderr
    assert "results" in report, result.stdout + result.stderr
    if results is not None:
        results.extend(report["results"])
    verdicts: dict[str, tuple[str, str]] = {}
    for r in report["results"]:
        name = r["resources"][0]["name"]
        # Several results for one pod: any failure or error wins over a pass.
        if verdicts.get(name, ("pass",))[0] == "pass":
            verdicts[name] = (r["result"], r.get("message", ""))
    return verdicts


# ---------------------------------------------------------------------- static checks


@functools.cache
def rendered(org: str = ORG) -> dict[str, str]:
    """Each policy file as the policies chart renders it for `org`, by file name."""
    if shutil.which("helm") is None:
        if os.environ.get("CI"):
            pytest.fail("helm is required in CI")
        pytest.skip("helm not installed")
    out = subprocess.run(
        ["helm", "template", "policies", str(POLICIES), "--set", f"org={org}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    # The chart marks each file's start (deploy/policies/templates/policies.yaml).
    parts = re.split(r"^# From deploy/policies/(\S+)\n", out, flags=re.M)
    return {
        name: re.sub(r"^---$", "", text, flags=re.M)
        for name, text in zip(parts[1::2], parts[2::2], strict=True)
    }


def _load(name: str) -> dict[str, Any]:
    doc: dict[str, Any] = yaml.safe_load(rendered()[name])
    return doc


def test_the_chart_renders_every_policy_file() -> None:
    files = {p.name for p in POLICIES.glob("*.yaml")} - {"Chart.yaml", "values.yaml"}
    assert set(rendered()) == files


def test_another_org_s_policies_trust_its_images_and_not_ours() -> None:
    """With another org in platform.yaml's github.org, the policies check that org's
    images against its release.yml, and no longer name ours but in the label key (PT-275).
    test_another_org_s_allowlist_verdicts proves the allowlist's verdicts."""
    other = "acme-co"
    texts = rendered(other)
    for name, text in texts.items():
        assert ORG not in text.replace(f"{ORG}.github.io/", ""), name
    spec = yaml.safe_load(texts["require-release-provenance.yaml"])["spec"]
    assert spec["matchImageReferences"] == [{"glob": f"ghcr.io/{other}/*"}]
    identity = spec["attestors"][0]["cosign"]["keyless"]["identities"][0]
    signer = re.compile(identity["subjectRegExp"])
    release = "links/.github/workflows/release.yml@refs/tags/shortly/v0.7.2"
    assert signer.match(f"https://github.com/{other}/{release}")
    assert not signer.match(f"https://github.com/{ORG}/{release}")
    (own,) = [v for v in spec["variables"] if v["name"] == "ownImages"]
    assert f"image.startsWith('ghcr.io/{other}/')" in own["expression"]


def test_provenance_policy_matches_the_deploy_gate() -> None:
    """Admission and scripts/verify-image.sh must accept the same signer, or one of them lies."""
    policy = _load("require-release-provenance.yaml")["spec"]
    identity = policy["attestors"][0]["cosign"]["keyless"]["identities"][0]
    assert identity["issuer"] == "https://token.actions.githubusercontent.com"
    signer = re.compile(identity["subjectRegExp"])
    base = f"https://github.com/{ORG}/links/.github/workflows"
    old = "https://github.com/statsguy/shortly/.github/workflows"
    assert signer.match(f"{base}/release.yml@refs/tags/shortly/v0.7.2")
    # Keyed by identity: another of our repos' release workflow is a valid signer too...
    assert signer.match(
        f"https://github.com/{ORG}/oncall/.github/workflows/release.yml@refs/tags/pager/v0.1.0"
    )
    for wrong in (
        f"{base}/release.yml@refs/heads/main",  # a branch, not a release
        f"{base}/ci.yml@refs/tags/shortly/v0.7.2",  # CI, not the release workflow
        "https://github.com/evil/links/.github/workflows/release.yml@refs/tags/shortly/v0.7.2",
        f"{base}/release.yml@refs/tags/shortly/v0.7.2-evil",
        f"{base}/release.yml@refs/tags/v0.7.2",  # our repos release per app
        f"{old}/release.yml@refs/tags/v0.2.0",  # the old owner and form, refused since 3.5
        f"{old}/release.yml@refs/tags/shortly/v0.7.2",
        f"https://github.com/{ORG}/a/b/.github/workflows/release.yml@refs/tags/x/v1.0.0",
    ):
        assert not signer.match(wrong), wrong
    # ...so the provenance must also name the image's own repository, and its app's tag.
    binding = [
        v
        for v in policy["validations"]
        if "externalParameters.workflow.repository" in v["expression"]
    ]
    assert len(binding) == 1
    assert (
        "image.split('@')[0].split('/')[1] + '/' + image.split('@')[0].split('/')[2]"
        in (binding[0]["expression"])
    )
    app = [v for v in policy["validations"] if "externalParameters.workflow.ref" in v["expression"]]
    assert len(app) == 1
    assert "'refs/tags/' + image.split('@')[0].split('/')[3] + '/v'" in app[0]["expression"]
    # The gate's default owner is platform.yaml's github.org (PT-279): the policy names the same.
    assert policy["matchImageReferences"] == [{"glob": f"ghcr.io/{ORG}/*"}]
    verify = (ROOT / "scripts/verify-image.sh").read_text()
    assert "release.yml" in verify
    assert "https://slsa.dev/provenance/v1" in verify
    assert policy["attestations"][0]["intoto"]["type"] == "https://slsa.dev/provenance/v1"
    # Fail closed, refuse (not warn), and never rewrite a tag into a digest behind our back.
    assert policy["failurePolicy"] == "Fail"
    assert policy["validationActions"] == ["Deny"]
    assert policy["validationConfigurations"] == {
        "mutateDigest": False, "verifyDigest": True, "required": True
    }  # fmt: skip


def test_provenance_reports_running_pods_in_the_background_at_a_bounded_cost() -> None:
    """A running pod the provenance policy now refuses lands in its PolicyReport, which
    RunningPodFailsPolicy reads (PT-208), but the re-check can't take the node.

    Background re-verification of every running image (registry and Sigstore round trips)
    once cost about 1.1 cores on average and bursts of 9 on the kind node (DESIGN, issues
    found while building): the reports controller keeps a CPU limit, and re-checks what
    didn't change every 6 hours, not the chart's hourly.
    """
    spec = _load("require-release-provenance.yaml")["spec"]
    assert spec["evaluation"]["background"]["enabled"] is True
    values = yaml.safe_load((ROOT / "deploy/kind/kyverno-values.yaml").read_text())
    assert "cpu" in values["reportsController"]["resources"]["limits"]
    assert values["features"]["backgroundScan"]["backgroundScanInterval"] == "6h"


def test_one_admission_pod_restarting_blocks_no_app_pod() -> None:
    """The provenance webhook fails closed: with one admission pod, its restart blocks every
    new Pod in the apps' namespaces (PT-46). Two replicas, and a PDB keeps one through a drain.
    """
    admission = yaml.safe_load((ROOT / "deploy/kind/kyverno-values.yaml").read_text())[
        "admissionController"
    ]
    assert admission["replicas"] >= 2
    pdb = admission["podDisruptionBudget"]
    assert pdb["enabled"] is True
    assert pdb["minAvailable"] >= 1


def test_no_legacy_policies_so_no_legacy_check() -> None:
    """Kyverno's legacy-policy check is off only while every policy here is a CEL one."""
    groups = {_load(name)["apiVersion"].split("/")[0] for name in rendered()}
    assert groups == {"policies.kyverno.io"}
    values = yaml.safe_load((ROOT / "deploy/kind/kyverno-values.yaml").read_text())
    assert values["upgrade"]["legacyPolicyCheck"]["enabled"] is False


def test_provenance_skips_argocd_diff_dry_runs_only() -> None:
    """Argo CD's server-side diff dry-runs every app once a minute; verifying those cost
    registry and Rekor round trips each time (PT-34). Its real syncs, and every other dry
    run (the provenance canary's, PT-30), are still checked."""
    spec = _load("require-release-provenance.yaml")["spec"]
    assert spec["matchConditions"] == [
        {
            "name": "not-argocd-diff",
            "expression": "!(request.?dryRun.orValue(false) &&\n"
            "  request.userInfo.username == "
            "'system:serviceaccount:argocd:argocd-application-controller')",
        }
    ]


def test_policies_cover_the_app_namespaces_only() -> None:
    """Every app's namespaces, by the label the apps ApplicationSet gives them (5.7)."""
    for name in (
        "require-release-provenance.yaml",
        "allowed-images.yaml",
        "secret-store-identity.yaml",
    ):
        selector = _load(name)["spec"]["matchConstraints"]["namespaceSelector"]
        assert selector == {"matchExpressions": [{"key": APP_LABEL, "operator": "Exists"}]}, name


def test_local_builds_are_a_named_exception() -> None:
    """Local builds pass the allowlist by one named variable: the namespace's own app, :dev
    or :e2e, nothing in front (PT-111). The Kyverno CLI cases below prove the verdicts."""
    spec = _load("allowed-images.yaml")["spec"]
    variables = {v["name"]: v["expression"] for v in spec["variables"]}
    assert variables["localBuild"] == "'^' + variables.app + ':(dev|e2e)$'"
    assert "!i.matches(variables.localBuild)" in variables["refused"]
    # An exception, not a weaker rule: everything else is refused at admission (PT-111).
    assert spec["validationActions"] == ["Deny"]


# ------------------------------------------------------------------ Kyverno CLI cases


@pytest.mark.integration
def test_the_cli_is_the_engine_the_chart_ships() -> None:
    """The chart's appVersion is the Kyverno the cluster runs; Renovate moves the chart only."""
    if shutil.which("helm") is None:
        if os.environ.get("CI"):
            pytest.fail("helm is required in CI")
        pytest.skip("helm not installed")
    values = yaml.safe_load((ROOT / "deploy/argocd/platform/values.yaml").read_text())
    pin = values["charts"]["kyverno"]
    chart = subprocess.run(
        ["helm", "show", "chart", f"{pin['repo']}@{pin['digest']}"],
        capture_output=True,
        text=True,
        check=True,
    )
    app_version = yaml.safe_load(chart.stdout)["appVersion"]
    assert KYVERNO_CLI.split("@")[0].rsplit(":", 1)[1] == app_version


@pytest.mark.integration
def test_allowlist_verdicts(tmp_path: Path) -> None:
    _docker()
    release = RELEASE
    pods = [
        _pod("release", release),
        _pod("db", "postgres:17-alpine"),
        _pod("db-qualified", "docker.io/library/postgres:17-alpine"),
        _pod("k6", "grafana/k6:2.3.0"),
        # rclone uploaded the old pg_dump backups (removed in platform plan 4.3): refused now.
        _pod("rclone", "rclone/rclone@sha256:" + "b" * 64),
        # A CloudNativePG instance: the operator's image copies its instance manager in,
        # the Barman Cloud plugin's sidecar archives WAL.
        _pod(
            "cnpg-instance",
            "ghcr.io/cloudnative-pg/postgresql:17.11-minimal-trixie@sha256:" + "c" * 64,
            "ghcr.io/cloudnative-pg/plugin-barman-cloud-sidecar:v0.15.1",
            init=("ghcr.io/cloudnative-pg/cloudnative-pg:1.30.1",),
        ),
        _pod("cnpg-postgres-18", "ghcr.io/cloudnative-pg/postgresql:18.4-minimal-trixie"),
        _pod("cnpg-lookalike", "ghcr.io/cloudnative-pg-evil/postgresql:17.11-minimal-trixie"),
        _pod("tag", "ghcr.io/easypeasyops/links/shortly:0.7.2"),
        _pod("other-image", "docker.io/attacker/miner:latest"),
        _pod("bad-init", release, init=("busybox:1.36",)),
        _pod("old-postgres", "postgres:16-alpine"),
        _pod("lookalike", "ghcr.io/easypeasyops/links/shortly-evil@sha256:" + "a" * 64),
        # The old repository (shortly up to v0.7.1): refused since platform plan 3.5.
        _pod("old-repo", "ghcr.io/statsguy/shortly@sha256:" + "a" * 64),
        _pod("app-image", "ghcr.io/easypeasyops/links/shortly@sha256:" + "a" * 64),
        _pod("app-tag", "ghcr.io/easypeasyops/links/shortly:0.7.2"),
        _pod("other-app", "ghcr.io/easypeasyops/links/other@sha256:" + "a" * 64),
        # Another app's namespaces admit that app's image, from its own repo, and not shortly's.
        _pod("second-app", "ghcr.io/easypeasyops/hotel_social_posts/aipostit@sha256:"
             + "a" * 64, ns="aipostit-staging"),
        _pod("cross-app", "ghcr.io/easypeasyops/links/shortly@sha256:" + "a" * 64,
             ns="aipostit-staging"),
        # The service chart's Redis (redis.enabled).
        _pod("redis", "docker.io/library/redis:8.10.3-alpine@sha256:" + "d" * 64),
        _pod("old-redis", "redis:7.4-alpine"),
        _pod("elsewhere", "busybox:1.36", ns="default"),
        _pod("unknown-registry", "registry.example.com/shortly@sha256:" + "a" * 64),
        # The named exception for local builds (PT-111): the namespace's own app, :dev or :e2e.
        _pod("local-e2e", "shortly:e2e"),
        _pod("local-dev", "shortly:dev"),
        _pod("second-app-local", "aipostit:e2e", ns="aipostit-staging"),
        _pod("local-other-app", "aipostit:e2e"),
        _pod("local-other-tag", "shortly:latest"),
        _pod("local-registry", "docker.io/library/shortly:e2e"),
        _pod("local-lookalike", "shortly-evil:e2e"),
        _pod("local-and-foreign", "shortly:e2e", "busybox:1.36"),
    ]  # fmt: skip
    verdicts = _apply(tmp_path, rendered()["allowed-images.yaml"], pods)
    allowed = ("release", "db", "db-qualified", "k6", "cnpg-instance", "app-image", "second-app",
               "redis", "local-e2e", "local-dev", "second-app-local")  # fmt: skip
    for name in allowed:
        assert verdicts[name][0] == "pass", (name, verdicts[name])
    refused = ("tag", "other-image", "bad-init", "old-postgres", "lookalike", "rclone",
               "app-tag", "other-app", "old-repo", "cross-app", "old-redis", "unknown-registry",
               "local-other-app", "local-other-tag", "local-registry", "local-lookalike",
               "local-and-foreign")  # fmt: skip
    for name in (*refused, "cnpg-postgres-18", "cnpg-lookalike"):
        assert verdicts[name][0] == "fail", (name, verdicts.get(name))
    assert "docker.io/attacker/miner:latest" in verdicts["other-image"][1]
    # Per image: the local build beside it in the Pod isn't let through with it, nor named.
    mixed = verdicts["local-and-foreign"]
    assert mixed[1].endswith(": busybox:1.36"), mixed
    assert "elsewhere" not in verdicts  # not an app namespace: not evaluated


@pytest.mark.integration
def test_another_org_s_allowlist_verdicts(tmp_path: Path) -> None:
    """Rendered for another org, the allowlist admits that org's app image and refuses ours
    (PT-275)."""
    _docker()
    digest = "@sha256:" + "a" * 64
    pods = [
        _pod("theirs", f"ghcr.io/acme-co/links/shortly{digest}"),
        _pod("ours", f"ghcr.io/{ORG}/links/shortly{digest}"),
    ]
    verdicts = _apply(tmp_path, rendered("acme-co")["allowed-images.yaml"], pods)
    assert verdicts["theirs"][0] == "pass", verdicts["theirs"]
    assert verdicts["ours"][0] == "fail", verdicts["ours"]


def _store(name: str, provider: dict[str, Any], ns: str = "shortly-prod") -> dict[str, Any]:
    return {
        "apiVersion": "external-secrets.io/v1",
        "kind": "SecretStore",
        "metadata": {"name": name, "namespace": ns},
        "spec": {"provider": provider},
    }


@pytest.mark.integration
def test_app_secret_stores_may_not_act_as_external_secrets(tmp_path: Path) -> None:
    """PT-157: on EKS an AWS store with no auth acts as the controller's broker role, which
    becomes the secret-store role for whichever store a session tag names."""
    _docker()
    aws = {"service": "SecretsManager", "region": "us-east-2"}
    keys = {"secretRef": {"accessKeyIDSecretRef": {"name": "k", "key": "id"},
                          "secretAccessKeySecretRef": {"name": "k", "key": "secret"}}}  # fmt: skip
    role = "arn:aws:iam::123456789012:role/platform-eks-secret-store"
    tags = [{"key": "secret-store", "value": "app-store"}]  # another store's reader
    stores = [
        _store("chained", {"aws": {**aws, "role": role, "sessionTags": tags}}),
        _store("ambient", {"aws": aws}),
        _store("own-keys", {"aws": {**aws, "auth": keys}}),
        _store("not-aws", {"fake": {"data": [{"key": "a", "value": "b"}]}}),
        _store("platform-ns", {"aws": aws}, ns="secret-store"),
    ]  # fmt: skip
    verdicts = _apply(tmp_path, rendered()["secret-store-identity.yaml"], stores)
    for name in ("chained", "ambient"):
        assert verdicts[name][0] == "fail", (name, verdicts.get(name))
        assert "own auth" in verdicts[name][1], verdicts[name]
    for name in ("own-keys", "not-aws"):
        assert verdicts[name][0] == "pass", (name, verdicts.get(name))
    assert "platform-ns" not in verdicts  # not an app namespace: not evaluated


@pytest.mark.integration
def test_provenance_verdicts_against_the_real_registry(tmp_path: Path) -> None:
    _docker()
    release = RELEASE
    pods = [
        _pod("release", release),
        _pod("release-with-sidecar", release, "postgres:17-alpine"),
        _pod("tag", "ghcr.io/easypeasyops/links/shortly:0.7.2"),
        _pod("unattested", UNATTESTED_CHILD),
        _pod("unattested-init", release, init=(UNATTESTED_CHILD,)),
    ]
    results: list[dict[str, Any]] = []
    verdicts = _apply(tmp_path, rendered()["require-release-provenance.yaml"], pods, results)
    assert verdicts["release"][0] == "pass", verdicts["release"]
    assert verdicts["release-with-sidecar"][0] == "pass", verdicts["release-with-sidecar"]
    assert verdicts["tag"] == (
        "fail",
        "image ghcr.io/easypeasyops/links/shortly:0.7.2 does not have a digest",
    )
    assert verdicts["unattested"][0] == "fail", verdicts["unattested"]
    assert verdicts["unattested-init"][0] == "fail", verdicts["unattested-init"]
    # A running pod without release provenance is a failing result in the policy's report,
    # naming the Pod and the policy: the PolicyReport fields kube-state-metrics turns into
    # the series RunningPodFailsPolicy reads (PT-208). The background check that writes it
    # on the cluster is test_provenance_reports_running_pods_in_the_background_at_a_bounded_cost.
    (unattested,) = [
        r for r in results if r["resources"][0]["name"] == "unattested" and r["result"] == "fail"
    ]
    assert unattested["policy"] == "require-release-provenance", unattested
    assert unattested["resources"][0]["kind"] == "Pod", unattested
    assert unattested["resources"][0]["namespace"] == "shortly-prod", unattested


@pytest.mark.integration
@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (r"release\.yml@refs", r"ci\.yml@refs", "release digest with provenance"),
        ("https://actions.github.io/buildtypes/workflow/v1", "https://example.com/other",
         "not from a GitHub Actions workflow build"),
        # The release's provenance must name the image's own repository.
        ("'https://github.com/' + image", "'https://github.com/elsewhere-' + image",
         "different repository than the image's"),
    ],
)  # fmt: skip
def test_provenance_policy_actually_checks(
    tmp_path: Path, old: str, new: str, message: str
) -> None:
    """A policy expecting a different signer or build type must refuse the real release:
    proof that the checks run, rather than passing everything."""
    _docker()
    text = rendered()["require-release-provenance.yaml"]
    assert old in text
    verdicts = _apply(tmp_path, text.replace(old, new), [_pod("release", RELEASE)])
    assert verdicts["release"][0] == "fail"
    assert message in verdicts["release"][1]
