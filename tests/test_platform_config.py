"""platform.yaml (PT-274, PT-279): the Atlassian values and the GitHub org live there and
nowhere else. A copy elsewhere goes stale, and an adopter would have to hunt it down."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG = yaml.safe_load((ROOT / "platform.yaml").read_text())
ATLASSIAN, GITHUB = CONFIG["atlassian"], CONFIG["github"]
# History, not configuration: what was true when it was written. Holds no copy today;
# a radar entry may quote the site later.
HISTORY = ("docs/radar/",)
# Page links built from one prefix: still links to pages, in an image of its own.
PAGE_PREFIX = ("tools/servicemonitor/app/templates/learn.html",)
INJECTION = '!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`'


def tracked() -> dict[str, str]:
    names = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True, text=True
    ).stdout.split("\0")
    files = {}
    for name in names:
        path = ROOT / name
        if not name or name == "platform.yaml" or name.startswith(HISTORY) or not path.is_file():
            continue
        try:
            files[name] = path.read_text()
        except UnicodeDecodeError:
            continue
    return files


def test_platform_yaml_names_the_atlassian_site() -> None:
    assert set(ATLASSIAN) == {"site", "cloudId", "project", "board", "space", "spaceId"}
    assert ATLASSIAN["site"].endswith(".atlassian.net")
    assert re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", ATLASSIAN["cloudId"])


def test_no_other_file_copies_the_cloud_id() -> None:
    copies = [name for name, text in tracked().items() if ATLASSIAN["cloudId"] in text]
    assert copies == [], "read the cloudId from platform.yaml instead"


def test_no_other_file_copies_the_space_id() -> None:
    """The space's ID, unlike its key, means nothing to an adopter's site (PT-280: the wiki
    skill wrote ours into every new page's parent)."""
    space_id = re.compile(rf"(?<![\w/.-]){ATLASSIAN['spaceId']}(?![\w/])")
    copies = [name for name, text in tracked().items() if space_id.search(text)]
    assert copies == [], "read atlassian.spaceId from platform.yaml instead"


def test_the_confluence_skills_find_pages_by_title() -> None:
    """Page IDs are one site's: the skills that search the space name its pages by title and
    look them up there (PT-283). A link to one page stays, as above."""
    for skill in ("platform-wiki", "platform-howto"):
        text = (ROOT / f".claude/skills/{skill}/SKILL.md").read_text()
        text = re.sub(r"/pages/\d+", "", text)
        ids = re.findall(r"(?<![\w#-])\d{6,}(?![\w-])", text)
        assert ids == [], f"{skill}: name the page by its title"


def test_the_site_appears_elsewhere_only_in_links_to_a_page() -> None:
    """A link to one PLAT page stays a full URL (the ticket's "not in scope"); any other
    mention of the site is a copy."""
    site = re.escape(ATLASSIAN["site"])
    page = re.compile(rf"https://{site}/wiki/spaces/\w+/pages/\d+")
    copies = [
        name
        for name, text in tracked().items()
        if name not in PAGE_PREFIX and re.search(site, page.sub("", text))
    ]
    assert copies == [], "read the site from platform.yaml instead"


def test_a_skill_that_names_the_values_loads_them() -> None:
    """The values reach a skill as it loads, through a command Claude Code runs without
    asking (a pipe or sed would be left for the model to run)."""
    skills = sorted((ROOT / ".claude/skills").glob("*/SKILL.md"))
    users = [s for s in skills if "`atlassian." in s.read_text()]
    assert users, "no skill names atlassian.*: the test lost its subject"
    for skill in users:
        assert INJECTION in skill.read_text(), skill.parent.name


# PT-279: the org as a GitHub owner: github.com/<org>, ghcr.io/<org>, repos/<org>/, a
# ${X:-<org>} default, <org>/<repo>, or the bare word. Not the label domain <org>.github.io
# (the cluster side, PT-275), nor local names such as <org>-slack-bot-token, com.<org>.<job>
# or ~/.local/state/<org>/ (PT-278).
ORG_USE = re.compile(
    rf"(?:(?:github\\?\.com|ghcr\\?\.io|repos)/|:-|(?<![\w./@-])){re.escape(GITHUB['org'])}"
    r"(?![\w-]|\.\w)"
)
# What reads the org from platform.yaml: scripts, workflows (which may use GitHub's own
# github.repository_owner), and skills and agents (the skill's injection, or by role).
GUARDED = re.compile(r"(scripts|tools/[^/]+/scripts|\.github/workflows|\.claude)/")
PENDING: set[str] = set()


def test_platform_yaml_names_the_github_org() -> None:
    assert set(GITHUB) == {"org", "repo", "adminTeam"}
    assert re.fullmatch(r"[a-z0-9-]+", GITHUB["org"]), "lowercase: it names ghcr.io images too"
    assert re.fullmatch(r"[A-Za-z0-9._-]+", GITHUB["repo"])  # cluster.sh builds a URL from it
    # A slug: cluster.sh puts it in JSON, Argo CD's policy and Grafana's role expression.
    assert re.fullmatch(r"[a-z0-9-]+", GITHUB["adminTeam"])


def test_the_cluster_takes_the_org_and_repo_from_platform_yaml() -> None:
    """cluster.sh passes platform.yaml's org and this repo's URL to the platform root, which
    hands them to the chart and to the root Application itself (PT-275)."""
    script = (ROOT / "scripts/cluster.sh").read_text()
    assert "GITHUB_ORG=$(platform_config github.org)" in script
    url = 'PLATFORM_REPO_URL="https://github.com/$GITHUB_ORG/$(platform_config github.repo).git"'
    assert url in script
    params = '{name: "org", value: $org, forceString: true}, '
    params += '{name: "repoURL", value: $url, forceString: true}'
    assert params in script
    assert '"--set-string"' in script  # precreate_crds renders them as strings too
    assert 'app["spec"]["source"]["repoURL"] = os.environ["REPO_URL"]' in script
    assert '"repoURL": os.environ["REPO_URL"]' in script


def test_bootstrap_copies_of_the_repo_name_platform_yaml_s() -> None:
    """What Argo CD needs before the root renders anything is a copy: it must be
    platform.yaml's (PT-275)."""
    repo = f"https://github.com/{GITHUB['org']}/{GITHUB['repo']}.git"
    argocd = ROOT / "deploy/argocd"
    for name in ("platform-bootstrap.yaml", "apps-root.yaml"):
        assert yaml.safe_load((argocd / name).read_text())["spec"]["source"]["repoURL"] == repo
    for name in ("platform-project.yaml", "apps-project.yaml"):
        assert repo in yaml.safe_load((argocd / name).read_text())["spec"]["sourceRepos"], name
    # The charts have no default of their own: a render without cluster.sh's values fails
    # (PT-281).
    assert yaml.safe_load((argocd / "root/values.yaml").read_text())["repoURL"] == ""
    platform = yaml.safe_load((argocd / "platform/values.yaml").read_text())
    assert (platform["repoURL"], platform["org"]) == ("", "")


def test_the_pattern_finds_the_org_as_a_github_owner_only() -> None:
    org = GITHUB["org"]
    owners = [f"{org}/platform", f'"{org}"', f"https://github.com/{org}", f"ghcr.io/{org}/x",
              f"repos/{org}/x", f"${{OWNER:-{org}}}", f"^{org}\\/platform@",
              f"the {org} org."]  # fmt: skip
    local = [f"{org}.github.io/app", f"{org}-slack-bot-token", f"com.{org}.oncall-check",
             f".local/state/{org}/watchdog.json", f"@{org}-alerts"]  # fmt: skip
    assert [o for o in owners if not ORG_USE.search(o)] == []
    assert [x for x in local if ORG_USE.search(x)] == []


def test_no_script_workflow_skill_or_agent_hard_codes_the_github_org() -> None:
    copies = {
        name for name, text in tracked().items() if GUARDED.match(name) and ORG_USE.search(text)
    }
    assert copies - PENDING == set(), "read github.org from platform.yaml instead"
    assert PENDING - copies == set(), "converted: take it off PENDING"


OWNER = yaml.safe_load((ROOT / "platform.yaml").read_text())["owner"]
# What the model or a script reads as instructions: these name the owner by role (PT-277).
NAMES_THE_OWNER = (".claude/skills/", ".claude/agents/", ".claude/hooks/", "scripts/")


def test_platform_yaml_names_the_owner() -> None:
    assert set(OWNER) == {"name", "github", "jiraAccountId", "timezone"}
    assert re.fullmatch(r"\d+:[0-9a-f-]{36}", OWNER["jiraAccountId"])


def test_no_skill_agent_hook_or_script_names_the_owner_literally() -> None:
    # Who the owner is. Their time zone is checked in skills and agents only, below: the
    # on-call scripts still name it themselves.
    who = (OWNER[k] for k in ("name", "github", "jiraAccountId"))
    literal = re.compile("|".join(rf"\b{re.escape(str(v))}\b" for v in who), re.IGNORECASE)
    copies = [
        name
        for name, text in tracked().items()
        if name.startswith(NAMES_THE_OWNER) and literal.search(text)
    ]
    assert copies == [], 'say "the owner" and read owner.* from platform.yaml instead'


def test_a_skill_that_names_the_owner_loads_platform_yaml() -> None:
    skills = sorted((ROOT / ".claude/skills").glob("*/SKILL.md"))
    users = [s for s in skills if re.search(r"\bthe owner\b", s.read_text(), re.IGNORECASE)]
    assert users, "no skill names the owner: the test lost its subject"
    for skill in users:
        assert INJECTION in skill.read_text(), skill.parent.name


def test_a_skill_renders_a_fake_owner(tmp_path: Path) -> None:
    """The injection reads the platform.yaml of the checkout the skill runs in, so an adopter's
    file names their owner."""
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "platform.yaml").write_text("owner:\n  name: Ada\n")
    command = INJECTION.removeprefix("!`").removesuffix("`")
    out = subprocess.run(
        ["sh", "-c", command], cwd=tmp_path, capture_output=True, check=True, text=True
    ).stdout
    assert "name: Ada" in out


def test_the_shell_reader_reads_every_value_as_yaml_does() -> None:
    """scripts/lib/platform-config.sh, the yq-free reader the shell scripts use (PT-279)."""
    keys = [
        f"{s}.{k}"
        for s, values in CONFIG.items()
        if isinstance(values, dict)
        for k, v in values.items()
        if not isinstance(v, (dict, list))
    ]
    script = '. scripts/lib/platform-config.sh; for k; do platform_config "$k"; done'
    read = subprocess.run(
        ["bash", "-c", script, "bash", *keys], cwd=ROOT, capture_output=True, check=True, text=True
    ).stdout.splitlines()
    assert read == [str(CONFIG[k.split(".")[0]][k.split(".")[1]]) for k in keys]
    missing = subprocess.run(
        ["bash", "-c", ". scripts/lib/platform-config.sh; platform_config github.nope"], cwd=ROOT
    )
    assert missing.returncode != 0


# PT-278: the Mac's local names, built from platform.yaml's prefix in scripts/lib/platform.sh
# and in each Python script; never written out in a script, workflow or manifest.
PREFIX = yaml.safe_load((ROOT / "platform.yaml").read_text())["prefix"]
LOCAL_NAME = re.compile(
    rf"\b{re.escape(PREFIX)}-|\bcom\.{re.escape(PREFIX)}\."
    rf"|(\.local/(state|share)|Library/Logs)/{re.escape(PREFIX)}\b"
)
LOCAL_NAMES_FROM_PREFIX = re.compile(r"(scripts|\.github|deploy)/")


def test_platform_yaml_names_the_prefix_and_the_invite_list() -> None:
    config = yaml.safe_load((ROOT / "platform.yaml").read_text())
    assert re.fullmatch(r"[a-z0-9][a-z0-9-]*", PREFIX)
    assert all(re.fullmatch(r"U[A-Z0-9]+", m) for m in config["slack"]["invite"])


def test_the_pattern_finds_local_names_only() -> None:
    local = [f"{PREFIX}-slack-bot-token", f"com.{PREFIX}.oncall-check",
             f".local/state/{PREFIX}/watchdog.json", f".local/state/{PREFIX}-oncall",
             f"Library/Logs/{PREFIX}/x.log", f"@{PREFIX}-alerts"]  # fmt: skip
    other = [f"github.com/{PREFIX}/platform", f"ghcr.io/{PREFIX}/x", f"{PREFIX}.github.io/app"]
    assert [x for x in local if not LOCAL_NAME.search(x)] == []
    assert [x for x in other if LOCAL_NAME.search(x)] == []


def test_no_script_workflow_or_manifest_writes_out_a_local_name() -> None:
    copies = [
        name
        for name, text in tracked().items()
        if LOCAL_NAMES_FROM_PREFIX.match(name) and LOCAL_NAME.search(text)
    ]
    assert copies == [], "build it from platform.yaml's prefix (scripts/lib/platform.sh)"


def test_platform_yaml_names_each_clouds_region() -> None:
    """PT-276: Terraform, the workflows and scripts/cloud/eks.sh read the regions here."""
    assert re.fullmatch(r"[a-z]{2}-[a-z]+-\d", CONFIG["aws"]["region"])
    assert re.fullmatch(r"[a-z]+-[a-z]+\d", CONFIG["gcp"]["region"])


def test_infra_and_workflows_take_the_regions_from_platform_yaml() -> None:
    """A region literal under infra/ or .github/ is a copy; module tests' fixtures may keep
    one, as they don't reach a cloud."""
    regions = re.compile("|".join(re.escape(CONFIG[c]["region"]) for c in ("aws", "gcp")))
    copies = [
        name
        for name, text in tracked().items()
        if name.startswith(("infra/", ".github/"))
        and "/tests/" not in name
        and regions.search(text)
    ]
    assert copies == [], "read the region from platform.yaml instead"


def test_terraform_takes_the_ci_repository_from_github() -> None:
    """PT-276: the foundations trust the repository a run comes from, never a default of
    ours. Our org's and repository's numeric IDs appear nowhere under infra/ or .github/."""
    ids = re.compile(r"348970405|1436120298|easypeasyops/platform\"")
    copies = [
        name
        for name, text in tracked().items()
        if name.startswith(("infra/", ".github/")) and "/tests/" not in name and ids.search(text)
    ]
    assert copies == [], "derive the repository from GitHub instead (terraform-plan.yml)"


def test_renovates_copy_of_the_org_is_platform_yamls() -> None:
    """Renovate can't read platform.yaml, so .github/renovate.json5 keeps a copy (PT-279): each
    place it names an org names this one."""
    renovate = (ROOT / ".github/renovate.json5").read_text()
    owners = re.findall(r"(?:ghcr\.io|githubusercontent\.com)/([\w-]+)/", renovate)
    assert owners, "renovate.json5 names no org: the test lost its subject"
    assert set(owners) == {GITHUB["org"]}


def test_the_nightly_fills_in_ci_ymls_org_without_actions_expanding_it() -> None:
    """Actions expands ${{ }} in a step's run text before bash sees it: the nightly's matrix
    step must name ci.yml's literal without writing one (PT-279)."""
    nightly = yaml.safe_load((ROOT / ".github/workflows/nightly-app-e2e.yml").read_text())
    step = next(s for s in nightly["jobs"]["matrix"]["steps"] if s.get("id") == "matrix")
    assert "${{" not in step["run"]
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    literal = ci["jobs"]["app-e2e"]["with"]["app-repository"].removesuffix("/app-template")
    assert "owner='$''{{ github.repository_owner }}'" in step["run"]
    assert literal == "${{ github.repository_owner }}"


def test_the_nightly_runs_every_app_under_ci_ymls_parallel_cap() -> None:
    """The nightly's matrix is app-e2e-apps.py --all (what ci.yml's touched-apps-e2e takes on a
    manual run) plus app-template, and its e2e job holds the same max-parallel (PT-300)."""
    nightly = yaml.safe_load((ROOT / ".github/workflows/nightly-app-e2e.yml").read_text())
    step = next(s for s in nightly["jobs"]["matrix"]["steps"] if s.get("id") == "matrix")
    assert "scripts/app-e2e-apps.py --all" in step["run"]
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    cap = ci["jobs"]["touched-apps-e2e"]["strategy"]["max-parallel"]
    assert nightly["jobs"]["e2e"]["strategy"]["max-parallel"] == cap


def test_a_skill_renders_only_a_fake_org(tmp_path: Path) -> None:
    """With an adopter's github.org, a rendered skill (its body, the injection run) shows
    only theirs (PT-279)."""
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "platform.yaml").write_text("github:\n  org: fake-org\n  repo: platform\n")
    command = INJECTION.removeprefix("!`").removesuffix("`")
    out = subprocess.run(
        ["sh", "-c", command], cwd=tmp_path, capture_output=True, check=True, text=True
    ).stdout
    users = 0
    for skill in sorted((ROOT / ".claude/skills").glob("*/SKILL.md")):
        text = skill.read_text()
        if not re.search(r"<org>|<platform>", text):
            continue
        users += 1
        assert INJECTION in text, f"{skill.parent.name} writes <org> but doesn't load platform.yaml"
        rendered = text.replace(INJECTION, out)
        assert "org: fake-org" in rendered, skill.parent.name
        assert not ORG_USE.search(rendered), skill.parent.name
    assert users, "no skill writes <org>: the test lost its subject"


# Under deploy/, what still names the org (PT-275), each a copy for a reason: what Argo CD
# applies before the root renders anything (test_bootstrap_copies_of_the_repo_name_platform_yaml_s
# checks them; the charts have had no default since PT-281); the ApplicationSet's file, byte
# for byte the apps root's, which the chart swaps
# (test_another_org_s_repo_and_chart_registry_replace_ours); and the provenance canary's image,
# a release of one of the apps, which an adopter replaces with one of theirs
# (test_the_canary_s_image_is_one_the_policies_check); and the bootstrap check's expected.json,
# generated from platform.yaml (tests/test_bootstrap_check.py fails on a stale one; PT-286).
# How many times each names it, so a new one in a listed file is caught too.
DEPLOY_COPIES = {
    "deploy/argocd/apps-project.yaml": 1,
    "deploy/argocd/apps-root.yaml": 1,
    "deploy/argocd/platform-bootstrap.yaml": 1,
    "deploy/argocd/platform-project.yaml": 1,
    "deploy/argocd/platform/files/applicationset.yaml": 3,
    "deploy/argocd/root/files/platform-bootstrap.yaml": 1,  # a link to platform-bootstrap.yaml
    "deploy/kind/provenance-canary.yaml": 1,
    "deploy/platform/bootstrap-check/expected.json": 1,
}


def test_nothing_under_deploy_names_the_org_but_its_copies() -> None:
    """The cluster takes the org from platform.yaml through cluster.sh (PT-275): a file under
    deploy/ that names it as a GitHub owner is a copy an adopter would have to find."""
    found = {
        name: len(ORG_USE.findall(text))
        for name, text in tracked().items()
        if name.startswith("deploy/") and ORG_USE.search(text)
    }
    assert found == DEPLOY_COPIES, "take the org from the chart's org or repoURL"


def test_the_canary_s_image_is_one_the_policies_check() -> None:
    """The provenance canary asks admission for a released image of platform.yaml's org: one
    of another org's would fall outside require-release-provenance's glob and be admitted
    unchecked, so the canary would pass while testing nothing (PT-275). An adopter replaces it
    with a release of theirs."""
    docs = yaml.safe_load_all((ROOT / "deploy/kind/provenance-canary.yaml").read_text())
    pods = [yaml.safe_load(d["data"]["pod.yaml"]) for d in docs if d and d["kind"] == "ConfigMap"]
    images = [c["image"] for pod in pods for c in pod["spec"]["containers"]]
    assert images
    assert all(i.startswith(f"ghcr.io/{GITHUB['org']}/") and "@sha256:" in i for i in images)


def test_another_org_s_platform_names_ours_nowhere() -> None:
    """With the org and repo URL cluster.sh passes for another org, the platform chart, every
    component on, names ours only in the label domain, and its runbook links open the other
    org's RUNBOOK (PT-275)."""
    if shutil.which("helm") is None:
        if os.environ.get("CI"):
            pytest.fail("helm is required in CI")
        pytest.skip("helm not installed")
    other = "acme-co"
    repo = f"https://github.com/{other}/{GITHUB['repo']}"
    sets = ("arch=amd64", "components.argocd=true", "components.apps=true",
            "components.traces=true", f"org={other}", f"repoURL={repo}.git")  # fmt: skip
    out = subprocess.run(
        ["helm", "template", "platform", str(ROOT / "deploy/argocd/platform"),
         *(arg for s in sets for arg in ("--set", s))],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    assert [line for line in out.splitlines() if ORG_USE.search(line)] == []
    links = re.findall(r"(?:runbook_url: |\"url\": \")(\S+RUNBOOK\.md#[\w-]+)", out)
    assert len(links) > 40
    assert {link.split("#")[0] for link in links} == {f"{repo}/blob/main/docs/RUNBOOK.md"}


def test_the_ci_failure_and_lock_move_skills_find_the_same_app_repos() -> None:
    """Both find the app repos at run time, as the org's repos holding a platform.lock, with
    the same command, never from a list that drifts (PT-279: oncall-drill was missing)."""
    # ci-failure's repo-specific part holds its command (.claude/project/ci-failure.md).
    skills = [
        ROOT / ".claude/project/ci-failure.md",
        ROOT / ".claude/skills/platform-lock-move/SKILL.md",
        ROOT / ".claude/skills/platform-ci-failure/SKILL.md",
    ]
    finds = [
        re.findall(r"```bash\napps=\$\(gh repo list <org> .*?\n```", s.read_text(), re.S)
        for s in skills[:2]
    ]
    assert all(len(f) == 1 for f in finds), "each skill finds the app repos once"
    assert "contents/platform.lock" in finds[0][0]
    assert finds[0] == finds[1], "the two skills find the app repos differently"
    for skill in skills:
        assert not re.search(r"for r in [\w-]+ [\w-]+", skill.read_text()), f"{skill}: a repo list"


# The Jira key and Confluence space as a skill writes them in a query, a ref or a title: in
# their place a skill writes `<key>` and `<space>`, defined from platform.yaml as it loads.
# Ticket numbers cited as history (an example's own ticket) and the descriptions' quoted
# phrases (matched before the skill loads) stay.
KEY, SPACE = ATLASSIAN["project"], ATLASSIAN["space"]
CONTEXT, TIMEZONE = CONFIG["cluster"]["context"], OWNER["timezone"]
KEY_USE = re.compile(
    rf"project = {KEY}\b|projectKey(?:OrId)?: {KEY}\b|\b{KEY}-(?:<n>|n\b)"
    rf"|\b{KEY.lower()}-<n>|claim {KEY}-|space = \"{SPACE}\""
    rf"|\b{KEY}-\d+"
    rf"|\b{SPACE}\b|{re.escape(ATLASSIAN['site'])}"
    rf"|{re.escape(CONTEXT)}|{re.escape(TIMEZONE)}"
)


def _instructions(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.startswith("description:"))


def test_no_skill_or_agent_hard_codes_the_key_space_context_or_zone() -> None:
    copies = [
        name
        for name, text in tracked().items()
        if name.startswith((".claude/skills/", ".claude/agents/"))
        and KEY_USE.search(_instructions(text))
    ]
    assert copies == [], (
        "write <key>, <space> or <context> (or name owner.timezone) from platform.yaml"
    )


def test_a_skill_that_writes_a_placeholder_defines_it() -> None:
    skills = sorted((ROOT / ".claude/skills").glob("*/SKILL.md"))
    placeholders = (
        ("<key>", "atlassian.project"),
        ("<space>", "atlassian.space"),
        ("<context>", "cluster.context"),
    )
    for placeholder, key in placeholders:
        users = [s for s in skills if placeholder in _instructions(s.read_text())]
        assert users, f"no skill writes {placeholder}: the test lost its subject"
        for skill in users:
            text = skill.read_text()
            assert f"`{placeholder}` is `{key}`" in text, skill.parent.name
            assert INJECTION in text, skill.parent.name


def test_descriptions_do_not_name_the_jira_key_or_space() -> None:
    """A description is matched before the skill loads platform.yaml, so a generic skill's
    says "Jira" and "KEY-<n>", not this project's key or space. Platform-scoped ones too:
    the key and space are config there as well."""
    named = re.compile(rf"\b(?:{KEY}|{SPACE})\b")
    found = []
    for path in [
        *(ROOT / ".claude/skills").glob("*/SKILL.md"),
        *(ROOT / ".claude/agents").rglob("*.md"),
    ]:
        text = path.read_text()
        description = next(line for line in text.splitlines() if line.startswith("description:"))
        if named.search(description):
            found.append(path.relative_to(ROOT).as_posix())
    assert found == [], "write Jira, KEY-<n> or the wiki instead of the project's key or space"
