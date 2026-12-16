"""A fake GitHub for tests/test_new_app.py: stands in for `gh`, `uv` and `kubectl` on
new-app.py's PATH.

    python tests/fake_github.py gh <args>
    python tests/fake_github.py uv <args>
    python tests/fake_github.py kubectl <args>

Everything lives in $FAKE_GH_DIR. A repo is a bare git repo, remotes/<owner>/<repo>.git, so
new-app.py's own git clones and pushes run unchanged. A release is a pushed tag, and its
notes hold the digest digest(<tag>). Merging a PR moves the repo's main to the PR's branch.
Every call is appended to calls.jsonl, the PRs are in prs.json.

$FAKE_GH_RUN_LATE=<n>: the first n `gh run list` answer []. $FAKE_GH_CHECK_FAILS=<check>:
`gh pr merge --auto` only records the auto-merge request, and the PR branch's pull_request
`gh run list` has a run named <check>, conclusion failure, with a url and a failed log (`gh run
view --log-failed`), so the PR never merges. Without it that run is `ci`, success.

uv: `uv lock` is only recorded (it would reach PyPI); `uv run --script <script>` runs the
script with this Python, except scripts/check-apps.py (helm and the network): the tests run
that one themselves.

kubectl: what scripts/load-app-env.sh runs. `create secret generic` prints the env file's key
names, never its values; `apply` keeps them as the Secret, in secrets.json; `get secret`
lists them.
"""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

DIR = Path(os.environ.get("FAKE_GH_DIR", "."))


def digest(tag: str) -> str:
    """The image or chart digest the release <tag> was published with."""
    return "sha256:" + hashlib.sha256(tag.encode()).hexdigest()


def bare(repo: str) -> Path:
    return DIR / "remotes" / f"{repo}.git"


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, text=True, capture_output=True
    ).stdout


def opt(args: list[str], name: str) -> str:
    return args[args.index(name) + 1]


def releases(repo: str) -> list[dict[str, str]]:
    """Newest first, as `gh release list` lists them."""
    tags = git("tag", "--sort=-v:refname", cwd=bare(repo)).split()
    return [{"tagName": t, "body": f"Released {t}: `{digest(t)}`"} for t in tags]


def calls() -> list[dict[str, Any]]:
    return [json.loads(line) for line in (DIR / "calls.jsonl").read_text().splitlines()]


def failing() -> str:
    """The check $FAKE_GH_CHECK_FAILS names, or ''."""
    return os.environ.get("FAKE_GH_CHECK_FAILS", "")


def gh(args: list[str]) -> str:
    prs_file = DIR / "prs.json"
    prs: list[dict[str, Any]] = json.loads(prs_file.read_text()) if prs_file.exists() else []
    out = ""
    match args[:2]:
        case ["repo", "create"]:
            repo = args[2]
            template = bare(opt(args, "--template"))
            git("clone", "-q", "--bare", str(template), str(bare(repo)), cwd=DIR)
            git("clone", "-q", str(bare(repo)), repo.split("/")[1], cwd=Path.cwd())
        case ["repo", "clone"]:  # gh repo clone <repo> <dir> -- <git clone flags>
            repo, d, *flags = args[2:]
            git("clone", *flags[1:], str(bare(repo)), d, cwd=Path.cwd())
        case ["pr", "create"]:
            repo = opt(args, "-R")
            url = f"https://github.com/{repo}/pull/{len(prs) + 1}"
            prs.append(
                {"url": url, "repo": repo, "head": opt(args, "--head"), "merged": False}
                | {"title": opt(args, "--title"), "body": opt(args, "--body")}
            )
            out = url + "\n"
        case ["pr", "merge"]:
            pr = next(p for p in prs if p["url"] == args[2])
            pr["auto"] = True
            # $FAKE_GH_CHECK_FAILS=<check>: that check fails, so auto-merge never fires.
            if not failing():
                ref = f"refs/heads/{pr['head']}"
                git("update-ref", "refs/heads/main", ref, cwd=bare(pr["repo"]))
                pr["merged"] = True
        case ["pr", "view"]:  # gh pr view <url> -R <repo> --json <fields>
            pr = next(p for p in prs if p["url"] == args[2])
            view = {
                "headRefName": pr["head"],
                "state": "MERGED" if pr["merged"] else "OPEN",
                "mergeStateStatus": "BLOCKED" if failing() else "CLEAN",
                "autoMergeRequest": {"mergeMethod": "SQUASH"} if pr.get("auto") else None,
            }
            out = json.dumps({k: view[k] for k in opt(args, "--json").split(",")})
        case ["run", "list"] if "--event" in args:  # a PR branch's pull_request runs
            repo, head = opt(args, "-R"), opt(args, "--branch")
            if not any(p["repo"] == repo and p["head"] == head for p in prs):
                sys.exit(f"fake gh: no PR from {head} in {repo}")
            run = {"databaseId": 7, "workflowName": "CI", "name": failing() or "ci"}
            run["status"] = "completed"
            run |= {"url": f"https://github.com/{repo}/actions/runs/7"}
            out = json.dumps([run | {"conclusion": "failure" if failing() else "success"}])
        case ["run", "view"]:  # gh run view <id> -R <repo> --log-failed
            out = f"{failing()}\tBuild\terror: toomanyrequests: rate limit\n"
        case ["run", "list"]:
            ran = releases(opt(args, "-R"))
            # $FAKE_GH_RUN_LATE=<n>: GitHub hasn't registered the run yet for the first n lists
            # (main() has logged this call already).
            lists = [c for c in calls() if c["cmd"][:3] == ["gh", "run", "list"]]
            lists = [c for c in lists if "--event" not in c["cmd"]]
            late = len(lists) <= int(os.environ.get("FAKE_GH_RUN_LATE", "0"))
            out = json.dumps([{"databaseId": 1, "status": "completed"}] if ran and not late else [])
        case ["release", "list"]:
            out = json.dumps([{"tagName": r["tagName"]} for r in releases(opt(args, "-R"))])
        case ["release", "view"]:
            rels = releases(opt(args, "-R"))
            tag = rels[0]["tagName"] if args[2].startswith("-") else args[2]
            rel = next(r for r in rels if r["tagName"] == tag)
            out = json.dumps({k: rel[k] for k in opt(args, "--json").split(",")})
        case ["repo", "edit"] | ["api", _]:
            pass
        case _:
            sys.exit(f"fake gh: not faked: {args}")
    prs_file.write_text(json.dumps(prs))
    return out


def uv(args: list[str]) -> str:
    if args[0] == "run":
        script, *rest = (a for a in args[1:] if a not in ("--quiet", "--script"))
        if Path(script).name != "check-apps.py":
            subprocess.run([sys.executable, script, *rest], check=True)
    return ""


def kubectl(args: list[str], stdin: str | None) -> str:
    secrets_file = DIR / "secrets.json"
    secrets = json.loads(secrets_file.read_text()) if secrets_file.exists() else {}
    if "create" in args:
        env_file = next(a.split("=", 1)[1] for a in args if a.startswith("--from-env-file="))
        lines = Path(env_file).read_text().splitlines()
        keys = [k.split("=")[0] for k in lines if k.strip() and not k.startswith("#")]
        return json.dumps({"name": opt(args, "generic"), "keys": keys})
    if "apply" in args:
        secret = json.loads(stdin or "")
        secrets[secret["name"]] = secret["keys"]
        secrets_file.write_text(json.dumps(secrets))
        return ""
    if "get" in args:
        return "".join(f"{k} " for k in sorted(secrets[opt(args, "secret")]))
    sys.exit(f"fake kubectl: not faked: {args}")


def main() -> None:
    tool, *args = sys.argv[1:]
    stdin = sys.stdin.read() if "--input" in args or "apply" in args else None
    with (DIR / "calls.jsonl").open("a") as log:
        log.write(json.dumps({"cmd": [tool, *args], "cwd": os.getcwd(), "stdin": stdin}) + "\n")
    out = {"gh": lambda: gh(args), "uv": lambda: uv(args), "kubectl": lambda: kubectl(args, stdin)}
    sys.stdout.write(out[tool]())


if __name__ == "__main__":
    main()
