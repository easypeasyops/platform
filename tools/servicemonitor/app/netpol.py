"""Who may talk to whom inside the cluster (PT-132): the edges its NetworkPolicies allow, per
namespace, and the pods no policy selects.

Declared, not observed: this reads the policies (the Kubernetes API, with the read access
rbac.clusterRead gives) and says what they allow, not what traffic flows or whether the
network plugin enforces them. A pod that no policy selects may send and receive anything:
it is marked open. A namespace with a policy that selects every pod and lets nothing in is
default-deny for ingress, the platform's intent for an app's namespaces.
"""

import asyncio
import ssl
from typing import Any

import httpx

from app import monitors

transport: httpx.AsyncBaseTransport | None = None  # the tests' stand-in for the network

Selector = dict[str, Any]
Pod = dict[str, Any]  # {"namespace", "name", "labels"}


def matches(selector: Selector, labels: dict[str, str]) -> bool:
    """A label selector's verdict on a set of labels; the empty selector selects everything."""
    if any(labels.get(k) != v for k, v in (selector.get("matchLabels") or {}).items()):
        return False
    for e in selector.get("matchExpressions") or []:
        key, op, values = e["key"], e["operator"], e.get("values") or []
        if op == "In" and labels.get(key) not in values:
            return False
        if op == "NotIn" and key in labels and labels[key] in values:
            return False
        if op == "Exists" and key not in labels:
            return False
        if op == "DoesNotExist" and key in labels:
            return False
    return True


def describe(selector: Selector) -> str:
    """A selector as kubectl writes one: `app=web,tier notin (db)`; empty is `*`."""
    parts = [f"{k}={v}" for k, v in sorted((selector.get("matchLabels") or {}).items())]
    for e in selector.get("matchExpressions") or []:
        key, op, values = e["key"], e["operator"], ",".join(e.get("values") or [])
        parts.append(
            {"In": f"{key} in ({values})", "NotIn": f"{key} notin ({values})", "Exists": key}.get(
                op, f"!{key}"
            )
        )
    return ",".join(parts) or "*"


def _ports(rule: dict[str, Any]) -> list[str]:
    found = []
    for p in rule.get("ports") or []:
        port = p.get("port")
        end = f"-{p['endPort']}" if p.get("endPort") else ""
        found.append(
            f"{p.get('protocol', 'TCP')} {port}{end}" if port else p.get("protocol", "TCP")
        )
    return found or ["any port"]


def _peer(peer: dict[str, Any], here: str, namespaces: dict[str, dict[str, str]]) -> str:
    if "ipBlock" in peer:
        block = peer["ipBlock"]
        except_ = block.get("except") or []
        return str(block["cidr"]) + (f" except {', '.join(except_)}" if except_ else "")
    pods = peer.get("podSelector")
    if "namespaceSelector" in peer:
        selector = peer["namespaceSelector"]
        names = sorted(n for n, labels in namespaces.items() if matches(selector, labels))
        if describe(selector) == "*":
            where = "every namespace"
        else:
            where = ", ".join(names) or f"no namespace ({describe(selector)})"
    else:
        where = here
    return where if not pods or describe(pods) == "*" else f"{where}: pods {describe(pods)}"


def _rules(
    policy: dict[str, Any], direction: str, namespaces: dict[str, dict[str, str]]
) -> list[dict[str, Any]]:
    """The policy's rules one way ("ingress", peers under "from"; "egress", under "to"), each
    as the peers and ports it allows. A rule with no peers allows any peer."""
    here = policy["metadata"]["namespace"]
    peers_key = "from" if direction == "ingress" else "to"
    return [
        {
            "peers": [_peer(p, here, namespaces) for p in rule.get(peers_key) or []]
            or ["anywhere"],
            "ports": _ports(rule),
        }
        for rule in policy["spec"].get(direction) or []
    ]


def _types(spec: dict[str, Any]) -> list[str]:
    """policyTypes, or the API server's default when it is unset: Ingress, and Egress if the
    policy has egress rules."""
    return spec.get("policyTypes") or ["Ingress", *(["Egress"] if spec.get("egress") else [])]


def shape(
    policies: list[dict[str, Any]],
    namespaces: dict[str, dict[str, str]],
    pods: list[Pod] | None,
) -> list[dict[str, Any]]:
    """Per namespace with a policy or a pod: each policy's selected pods and its edges, whether
    it is default-deny for ingress, and the pods no policy selects (None: pods unknown)."""
    by_namespace: dict[str, list[dict[str, Any]]] = {}
    for p in policies:
        by_namespace.setdefault(p["metadata"]["namespace"], []).append(p)
    pods_in: dict[str, list[Pod]] = {}
    for pod in pods or []:
        pods_in.setdefault(pod["namespace"], []).append(pod)
    view = []
    for ns in sorted(set(by_namespace) | set(pods_in)):
        here = pods_in.get(ns, [])
        selected: set[str] = set()
        shown = []
        for p in sorted(by_namespace.get(ns, []), key=lambda p: p["metadata"]["name"]):
            spec = p["spec"]
            types = _types(spec)
            picks = [
                pod["name"] for pod in here if matches(spec.get("podSelector") or {}, pod["labels"])
            ]
            selected.update(picks)
            shown.append(
                {
                    "name": p["metadata"]["name"],
                    "selects": describe(spec.get("podSelector") or {}),
                    "pods": picks,
                    "ingress": _rules(p, "ingress", namespaces) if "Ingress" in types else None,
                    "egress": _rules(p, "egress", namespaces) if "Egress" in types else None,
                }
            )
        deny = any(s["selects"] == "*" and s["ingress"] == [] for s in shown)
        open_ = (
            None if pods is None else sorted(p["name"] for p in here if p["name"] not in selected)
        )
        view.append(
            {
                "namespace": ns,
                "policies": shown,
                "default_deny": deny,
                "open": open_,
                "tone": "warn" if open_ else "ok",
            }
        )
    return view


async def read() -> tuple[list[dict[str, Any]], dict[str, dict[str, str]]]:
    """Every NetworkPolicy, and each namespace's labels (what a namespaceSelector matches)."""
    headers = {}
    verify: ssl.SSLContext | bool = True
    if monitors.SERVICE_ACCOUNT.exists():
        token = (monitors.SERVICE_ACCOUNT / "token").read_text().strip()
        headers["Authorization"] = f"Bearer {token}"
        verify = ssl.create_default_context(cafile=monitors.SERVICE_ACCOUNT / "ca.crt")
    async with httpx.AsyncClient(
        base_url=monitors.KUBERNETES_URL, headers=headers, verify=verify, transport=transport
    ) as client:
        policies, namespaces = await asyncio.gather(
            client.get("/apis/networking.k8s.io/v1/networkpolicies"),
            client.get("/api/v1/namespaces"),
        )
    return policies.raise_for_status().json()["items"], {
        ns["metadata"]["name"]: ns["metadata"].get("labels", {})
        for ns in namespaces.raise_for_status().json()["items"]
    }
