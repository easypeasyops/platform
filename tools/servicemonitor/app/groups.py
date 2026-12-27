"""Problems that began together, folded under one likely cause (PT-363): the Overview's
lines that one of CAUSES explains, so the ones it doesn't stand out. The rules come from
three peaks of December 2026 (the comment on PT-363), all of them the laptop waking.

CAUSES are checked in order. A problem is a cause's when it is of a kind that cause explains
and began with it: from BEFORE its start to WITHIN after (a wake's start is Prometheus's
first scrape after it, and alerts begin a few seconds before that). A line folds only when
every reason it is there is such a problem, so a failed Job, a spent budget or a monitor
without targets keeps it apart; and only with another line, since one alone is no group.

A wake is the end of a hole in Prometheus's scrapes of itself of SLEPT, the wake watcher's
own threshold (scripts/wake-watch.py): a sleep freezes the cluster's VM. A Prometheus down
that long looks the same. The laptop naps, so a group can be of several wakes. What still
fails after WOKE awake, counted from the wake it began with, isn't the wake's any more: the
next causes are tried, then it is on its own. The other causes are alerts, a group for each
time one began.

A target's and a pod's `since` is when this process first saw them, so one seen within
FIRST_LOOK of its start may be old, and isn't grouped.

This is the page's only: `/api/problems` has every problem, grouped or not.
"""

import time
from datetime import UTC, datetime, timedelta
from fnmatch import fnmatchcase
from typing import Any, NamedTuple

import httpx

from app import monitors, refresh, upstream

BEFORE = timedelta(minutes=1)
WITHIN = timedelta(minutes=5)
SLEPT = 300  # seconds
WOKE = timedelta(minutes=30)
FIRST_LOOK = timedelta(minutes=10)  # the on-call check reads the problems every 5
LOOK_BACK = timedelta(hours=3)
SCRAPES = 'up{job="kps-prometheus",container="prometheus"}[3h]'

# What a cause explains (`*` as in app/components.toml): alerts by name, and `/api/problems`'
# other kinds as `target down:<monitor>` and `replicas:<namespace>`.
CONTROLLERS = (
    "ArgoCDDown",
    "ArgoCDRepoServerDown",
    "ArgoCDApplicationSetDown",
    "ArgoRolloutsControllerDown",
    "BarmanCloudPluginDown",
    "CertManagerDown",
    "CloudNativePGOperatorDown",
    "ExternalSecretsDown",
    "FrontDoorControllerDown",
    "Kyverno*ControllerDown",
    "KyvernoWebhookCallsFailing",
)
EVERYTHING = (
    *CONTROLLERS,
    "FrontDoorDown",
    "KubeAPIDown",
    "KyvernoProvenanceCheckErrors",
    "LogsNotArriving",
    "target down:*",
    "replicas:*",
)


class Cause(NamedTuple):
    key: str
    name: str
    alerts: tuple[str, ...]  # it has begun when one of these did; none: the wakes
    explains: tuple[str, ...]


CAUSES = (
    Cause("wake", "The laptop woke", (), EVERYTHING),
    Cause(
        "node",
        "The node is down",
        ("KubeNodeNotReady", "KubeNodeUnreachable", "KubeletDown", "KubeletInstanceUnreachable"),
        EVERYTHING,
    ),
    Cause(
        "api",
        "The API server is down",
        ("KubeAPIDown", "KubeAPIInstanceUnreachable"),
        CONTROLLERS,
    ),
    Cause(
        "front-door",
        "The front door is down",
        ("FrontDoorDown", "FrontDoorControllerDown"),
        # Prometheus's scrapes go around it: of the targets, only its own.
        (
            "FrontDoorGatewayNotProgrammed",
            "FrontDoorListenerNotAccepted",
            "FrontDoorProbeFailing",
            "target down:envoy-*",
            "target down:front-door-*",
            "replicas:envoy-gateway-system",
        ),
    ),
)

STARTED = datetime.now(UTC)

transport: httpx.AsyncBaseTransport | None = None  # the tests' stand-in for Prometheus
type Sleep = tuple[datetime, datetime]  # its start, and the wake that ended it
_cache: tuple[float, list[Sleep]] | None = None


async def sleeps(now: datetime) -> list[Sleep] | str:
    """The laptop's sleeps that ended in the LOOK_BACK before `now`, oldest first, or why
    they are unknown."""
    try:
        return await refresh.cached("sleeps", _cache, monitors.TTL, lambda: _read(now))
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        return str(exc) or type(exc).__name__


async def _read(now: datetime) -> list[Sleep]:
    global _cache
    _cache = None  # kept only once it answers: after a failure the next load asks again
    with upstream.timed("sleeps"):
        async with httpx.AsyncClient(
            base_url=monitors.PROMETHEUS_URL, verify=upstream.TLS, transport=transport
        ) as client:
            response = await client.get("/api/v1/query", params=upstream.query(SCRAPES, now))
    series = response.raise_for_status().json()["data"]["result"]
    times = sorted({t for one in series for t, _ in one["values"]})  # a restart: a new series
    # From the window's start: a night's sleep leaves no scrape before its wake.
    ends = zip([(now - LOOK_BACK).timestamp(), *times], times, strict=False)
    found = [
        (datetime.fromtimestamp(a, UTC), datetime.fromtimestamp(b, UTC))
        for a, b in ends
        if b - a >= SLEPT
    ]
    _cache = (time.monotonic(), found)
    return found


def _recent(slept: list[Sleep], now: datetime) -> list[datetime]:
    """The wakes with no more than WOKE awake since."""
    return [
        woke
        for _, woke in slept
        if now - woke - sum((b - a for a, b in slept if a >= woke), timedelta()) <= WOKE
    ]


def _began(cause: Cause, problem: dict[str, Any], starts: list[datetime]) -> datetime | None:
    """The start of the cause that the problem began with, if the cause explains its kind."""
    kind = {
        "alert": problem["name"],
        "replicas": f"replicas:{problem['namespace']}",
    }.get(problem["kind"], f"{problem['kind']}:{problem['name']}")
    if not any(fnmatchcase(kind, name) for name in cause.alerts + cause.explains):
        return None
    since = datetime.fromisoformat(problem["since"])
    if problem["kind"] != "alert" and since < STARTED + FIRST_LOOK:
        return None
    return max((s for s in starts if s - BEFORE <= since <= s + WITHIN), default=None)


def fold(
    needs: list[dict[str, Any]],
    problems: list[dict[str, Any]],
    slept: list[Sleep] | str,
    now: datetime,
) -> dict[str, Any]:
    """The Overview's items that need you, as `groups` and the ones `apart`, both in
    their order. `unknown` is why the laptop's sleeps are, if they are."""
    on_a_line = {problem_id for item in needs for problem_id in item["problem_ids"]}
    # Each cause's starts, a group at most for each list: the wakes at once, an alert's one by one.
    begun: list[tuple[Cause, list[datetime]]] = []
    for cause in CAUSES:
        if not cause.alerts:
            begun.append((cause, [] if isinstance(slept, str) else _recent(slept, now)))
        begun += [
            (cause, [datetime.fromisoformat(p["since"])])
            for p in problems
            if p["kind"] == "alert" and p["name"] in cause.alerts
        ]
    groups: list[dict[str, Any]] = []
    apart, left = needs, problems
    for cause, starts in begun:
        mine = {p["id"]: start for p in left if (start := _began(cause, p, starts))}
        items = [
            item
            for item in apart
            if item["problem_ids"] and not item["other"] and mine.keys() >= item["problem_ids"]
        ]
        if len(items) < 2:
            continue
        folded = {problem_id for item in items for problem_id in item["problem_ids"]}
        also = [p for p in left if p["id"] in mine and p["id"] not in on_a_line]
        at = sorted({mine[i] for i in folded})
        groups.append(
            {
                "key": f"{cause.key}-{int(at[0].timestamp())}",
                "cause": cause.name,
                "at": [t.isoformat(timespec="seconds") for t in at],
                "down": any(item["tone"] == "down" for item in items),
                "items": items,
                "also": sorted({p["name"] for p in also}),
            }
        )
        apart = [item for item in apart if item not in items]
        left = [p for p in left if p["id"] not in folded and p not in also]
    return {"groups": groups, "apart": apart, "unknown": slept if isinstance(slept, str) else None}
