"""Pod replacement restricted to explicitly configured registration Deployments."""

from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any, Protocol
from urllib.parse import urlencode

from .reset import RegistrationPod, RegistrationWorkload


class RegistrationClusterApi(Protocol):
    def request(
        self, method: str, path: str, body: dict[str, object] | None = None,
    ) -> dict[str, Any] | None: ...


class KubernetesRegistrationPods:
    """Never accept a namespace, selector or deletion target from the browser."""

    def __init__(
        self, api: RegistrationClusterApi, *, namespace: str, deployments: Mapping[str, str],
    ) -> None:
        self.api = api
        self.namespace = _name(namespace)
        self.deployments = {key: _name(value) for key, value in deployments.items()}
        if len(set(self.deployments.values())) != len(self.deployments):
            raise ValueError("registration instances must have separate deployments")

    def inspect(self, instance_id: str) -> RegistrationWorkload:
        name = self._deployment(instance_id)
        deployment = self._get("apps/v1", "deployments", name)
        spec = deployment["spec"]
        template = spec["template"]
        selector = spec.get("selector", {})
        labels = selector.get("matchLabels", {})
        template_labels = template.get("metadata", {}).get("labels", {})
        if (set(selector) != {"matchLabels"} or labels.get("app.kubernetes.io/name") != name
                or any(template_labels.get(key) != value for key, value in labels.items())):
            raise ValueError("registration deployment selector is not exclusive")
        path = self._path("v1", "pods") + "?" + urlencode({
            "labelSelector": f"app.kubernetes.io/name={name}", "limit": 10,
        })
        response = self.api.request("GET", path)
        if (response is None or response.get("kind") != "PodList"
                or response.get("metadata", {}).get("continue")
                or not isinstance(response.get("items"), list) or len(response["items"]) > 10):
            raise ValueError("registration pod inventory is incomplete")
        return RegistrationWorkload(
            deployment_uid=deployment["metadata"]["uid"],
            active=spec.get("replicas") == 1 and not deployment["metadata"].get("deletionTimestamp"),
            disposable=_disposable(template["spec"]),
            pods=tuple(self._pod(instance_id, pod, listed=True) for pod in response["items"]),
        )

    def pod(self, instance_id: str, name: str) -> RegistrationPod | None:
        self._deployment(instance_id)
        response = self.api.request("GET", self._path("v1", "pods", _name(name)))
        if response is None:
            return None
        if response.get("metadata", {}).get("name") != name:
            raise ValueError("registration Kubernetes object name mismatch")
        return self._pod(instance_id, response)

    def delete(self, instance_id: str, pod: RegistrationPod) -> None:
        # Re-read the exact object and Deployment at the mutation boundary.
        # DELETE also carries the original UID so a name reuse cannot retarget it.
        current = self.pod(instance_id, pod.name)
        if current is None or current.uid != pod.uid or current.terminating:
            return
        deployment = self._get("apps/v1", "deployments", self._deployment(instance_id))
        if (deployment["metadata"]["uid"] != pod.deployment_uid
                or current.deployment_uid != pod.deployment_uid
                or deployment["spec"].get("replicas") != 1
                or deployment["metadata"].get("deletionTimestamp")
                or not _disposable(deployment["spec"]["template"]["spec"])):
            raise ValueError("registration deployment changed before deletion")
        self.api.request("DELETE", self._path("v1", "pods", _name(pod.name)), {
            "apiVersion": "v1", "kind": "DeleteOptions",
            "preconditions": {"uid": pod.uid},
        })

    def _pod(self, instance_id: str, value: dict[str, Any], *, listed: bool = False) -> RegistrationPod:
        # Kubernetes PodList entries may omit kind; a direct Pod read may not.
        _require_object(value, "Pod", self.namespace, allow_missing_kind=listed)
        meta = value["metadata"]
        name = self._deployment(instance_id)
        if meta.get("labels", {}).get("app.kubernetes.io/name") != name:
            raise ValueError("registration pod label does not match configured deployment")
        owner = _controller(meta, "ReplicaSet")
        replica = self._get("apps/v1", "replicasets", _name(owner["name"]))
        if replica["metadata"]["uid"] != owner["uid"]:
            raise ValueError("registration ReplicaSet ownership changed")
        deployment = _controller(replica["metadata"], "Deployment")
        if deployment["name"] != name:
            raise ValueError("registration pod belongs to another deployment")
        conditions = value.get("status", {}).get("conditions", [])
        return RegistrationPod(
            name=_name(meta["name"]), uid=meta["uid"], deployment_uid=deployment["uid"],
            terminating=bool(meta.get("deletionTimestamp")),
            ready=value.get("status", {}).get("phase") == "Running" and any(
                item.get("type") == "Ready" and item.get("status") == "True" for item in conditions
            ),
            disposable=_disposable(value["spec"]),
        )

    def _get(self, group: str, resource: str, name: str) -> dict[str, Any]:
        response = self.api.request("GET", self._path(group, resource, name))
        kind = {"deployments": "Deployment", "replicasets": "ReplicaSet"}[resource]
        _require_object(response, kind, self.namespace)
        assert response is not None
        if response["metadata"]["name"] != name:
            raise ValueError("registration Kubernetes object name mismatch")
        return response

    def _deployment(self, instance_id: str) -> str:
        if instance_id not in self.deployments:
            raise ValueError("registration instance is not configured for pod replacement")
        return self.deployments[instance_id]

    def _path(self, group: str, resource: str, name: str = "") -> str:
        prefix = "/api/v1" if group == "v1" else "/apis/apps/v1"
        return f"{prefix}/namespaces/{self.namespace}/{resource}" + (f"/{name}" if name else "")


def _name(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?", value):
        raise ValueError("invalid registration Kubernetes name")
    return value


def _require_object(
    value: dict[str, Any] | None, kind: str, namespace: str,
    *, allow_missing_kind: bool = False,
) -> None:
    if not isinstance(value, dict) or (
        value.get("kind") != kind
        and not (allow_missing_kind and "kind" not in value)
    ):
        raise ValueError("registration Kubernetes object is missing or invalid")
    meta = value.get("metadata", {})
    if meta.get("namespace") != namespace or not isinstance(meta.get("uid"), str) or not meta["uid"]:
        raise ValueError("registration Kubernetes object identity is invalid")


def _controller(meta: dict[str, Any], kind: str) -> dict[str, Any]:
    owners = [item for item in meta.get("ownerReferences", []) if item.get("controller") is True]
    if (len(owners) != 1 or owners[0].get("kind") != kind
            or not isinstance(owners[0].get("uid"), str) or not owners[0]["uid"]):
        raise ValueError("registration Kubernetes owner is invalid")
    return owners[0]


def _disposable(spec: dict[str, Any]) -> bool:
    """Require all writable state to die with the pod, with no ambient credentials."""

    security = spec.get("securityContext", {})
    if (spec.get("automountServiceAccountToken") is not False
            or any(spec.get(key) for key in ("hostNetwork", "hostPID", "hostIPC", "ephemeralContainers"))
            or security.get("runAsNonRoot") is not True
            or security.get("seccompProfile", {}).get("type") != "RuntimeDefault"):
        return False
    volumes = spec.get("volumes", [])
    if any(set(volume) not in ({"name", "emptyDir"}, {"name", "configMap"}) for volume in volumes):
        return False
    readonly = {volume["name"] for volume in volumes if "configMap" in volume}
    containers = spec.get("containers", [])
    if not containers:
        return False
    for container in [*containers, *spec.get("initContainers", [])]:
        context = container.get("securityContext", {})
        effective_user = context.get("runAsUser", security.get("runAsUser"))
        if (context.get("readOnlyRootFilesystem") is not True
                or context.get("allowPrivilegeEscalation") is not False
                or context.get("privileged", False) is not False
                or not isinstance(effective_user, int) or effective_user <= 0
                or context.get("capabilities", {}).get("drop") != ["ALL"]
                or context.get("capabilities", {}).get("add")
                or context.get("seccompProfile", security["seccompProfile"]).get("type") != "RuntimeDefault"
                or container.get("envFrom")
                or any(port.get("hostPort") for port in container.get("ports", []))
                or any(item.get("valueFrom", {}).get("secretKeyRef") for item in container.get("env", []))):
            return False
        if any(mount["name"] in readonly and mount.get("readOnly") is not True
               for mount in container.get("volumeMounts", [])):
            return False
    return True
