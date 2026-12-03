"""Exact registration workload ownership and disposable replacement contracts."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import unittest
from urllib.parse import parse_qs, urlsplit

from anki_builder_app.registration.kubernetes import KubernetesRegistrationPods


def _spec() -> dict:
    return {
        "automountServiceAccountToken": False,
        "securityContext": {"runAsNonRoot": True, "seccompProfile": {"type": "RuntimeDefault"}},
        "volumes": [{"name": "data", "emptyDir": {}}],
        "containers": [{"name": "anki", "securityContext": {
            "runAsUser": 1000, "readOnlyRootFilesystem": True,
            "allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]},
        }, "volumeMounts": [{"name": "data", "mountPath": "/data"}]}],
    }


def _owner(kind: str, name: str, uid: str) -> list[dict]:
    return [{"kind": kind, "name": name, "uid": uid, "controller": True}]


class ClusterApi:
    def __init__(self) -> None:
        self.deployment = {
            "kind": "Deployment",
            "metadata": {"name": "desktop", "namespace": "onboarding", "uid": "deployment-uid"},
            "spec": {"replicas": 1, "selector": {"matchLabels": {"app.kubernetes.io/name": "desktop"}},
                     "template": {"metadata": {"labels": {"app.kubernetes.io/name": "desktop"}},
                                  "spec": _spec()}},
        }
        self.replica = {
            "kind": "ReplicaSet", "metadata": {
                "name": "desktop-rs", "namespace": "onboarding", "uid": "replica-uid",
                "ownerReferences": _owner("Deployment", "desktop", "deployment-uid"),
            },
        }
        self.pod = {
            "kind": "Pod", "metadata": {
                "name": "desktop-rs-pod", "namespace": "onboarding", "uid": "pod-uid",
                "labels": {"app.kubernetes.io/name": "desktop"},
                "ownerReferences": _owner("ReplicaSet", "desktop-rs", "replica-uid"),
            }, "spec": _spec(), "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]},
        }
        self.calls: list[tuple[str, str, dict | None]] = []
        self.continuation = ""
        self.list_item_kind: str | None = "Pod"

    def request(self, method: str, path: str, body: dict | None = None) -> dict | None:
        self.calls.append((method, path, body))
        parsed = urlsplit(path)
        if method == "DELETE":
            return {"kind": "Status"}
        if parsed.path == "/apis/apps/v1/namespaces/onboarding/deployments/desktop":
            return deepcopy(self.deployment)
        if parsed.path == "/apis/apps/v1/namespaces/onboarding/replicasets/desktop-rs":
            return deepcopy(self.replica)
        if parsed.path == "/api/v1/namespaces/onboarding/pods/desktop-rs-pod":
            return deepcopy(self.pod)
        if parsed.path == "/api/v1/namespaces/onboarding/pods":
            assert parse_qs(parsed.query) == {
                "labelSelector": ["app.kubernetes.io/name=desktop"], "limit": ["10"],
            }
            listed_pod = deepcopy(self.pod)
            if self.list_item_kind is None:
                listed_pod.pop("kind")
            else:
                listed_pod["kind"] = self.list_item_kind
            return {"kind": "PodList", "items": [listed_pod],
                    "metadata": {"continue": self.continuation}}
        raise AssertionError(f"unexpected cluster request {method} {path}")


class KubernetesRegistrationPodsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.api = ClusterApi()
        self.pods = KubernetesRegistrationPods(self.api, namespace="onboarding",
                                               deployments={"registration-1": "desktop"})

    def test_observes_readiness_and_deletes_exact_uid_without_forcing(self) -> None:
        workload = self.pods.inspect("registration-1")
        self.assertTrue(workload.active and workload.disposable)
        self.assertTrue(workload.pods[0].ready and workload.pods[0].disposable)
        self.assertEqual(workload.pods[0].deployment_uid, workload.deployment_uid)
        self.pods.delete("registration-1", workload.pods[0])
        deletes = [call for call in self.api.calls if call[0] == "DELETE"]
        self.assertEqual(deletes, [("DELETE", "/api/v1/namespaces/onboarding/pods/desktop-rs-pod", {
            "apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": "pod-uid"},
        })])

    def test_name_reuse_cannot_delete_replacement(self) -> None:
        old = self.pods.inspect("registration-1").pods[0]
        self.api.pod["metadata"]["uid"] = "new-pod-uid"
        self.pods.delete("registration-1", old)
        self.assertFalse(any(call[0] == "DELETE" for call in self.api.calls))

    def test_environment_labels_preserve_exact_desktop_selector(self) -> None:
        spec = self.api.deployment["spec"]
        for labels in (spec["selector"]["matchLabels"], spec["template"]["metadata"]["labels"]):
            labels.update({"app.kubernetes.io/environment": "staging",
                           "app.kubernetes.io/part-of": "anki-builder-final"})
        self.assertTrue(self.pods.inspect("registration-1").active)
        spec["selector"]["matchLabels"]["app.kubernetes.io/name"] = "other-desktop"
        with self.assertRaisesRegex(ValueError, "selector is not exclusive"):
            self.pods.inspect("registration-1")

    def test_pod_list_item_without_kind_keeps_uid_bound_direct_read(self) -> None:
        self.api.list_item_kind = None
        workload = self.pods.inspect("registration-1")
        self.assertEqual(workload.pods[0].uid, "pod-uid")
        self.pods.delete("registration-1", workload.pods[0])
        self.assertTrue(any(call[0] == "DELETE" for call in self.api.calls))
        self.api.pod.pop("kind")
        with self.assertRaisesRegex(ValueError, "missing or invalid"):
            self.pods.pod("registration-1", "desktop-rs-pod")

    def test_pod_list_item_with_wrong_kind_is_rejected(self) -> None:
        self.api.list_item_kind = "Service"
        with self.assertRaisesRegex(ValueError, "missing or invalid"):
            self.pods.inspect("registration-1")

    def test_stopped_or_recreated_deployment_cannot_be_mutated(self) -> None:
        old = self.pods.inspect("registration-1").pods[0]
        self.api.deployment["spec"]["replicas"] = 0
        with self.assertRaisesRegex(ValueError, "changed before deletion"):
            self.pods.delete("registration-1", old)
        self.api.deployment["spec"]["replicas"] = 1
        self.api.deployment["metadata"]["uid"] = "recreated"
        with self.assertRaisesRegex(ValueError, "changed before deletion"):
            self.pods.delete("registration-1", old)
        self.assertFalse(any(call[0] == "DELETE" for call in self.api.calls))

    def test_label_is_insufficient_without_the_complete_owner_chain(self) -> None:
        for owners in (
            [], _owner("ReplicaSet", "desktop-rs", "other-uid"),
            _owner("Deployment", "desktop", "deployment-uid"),
        ):
            with self.subTest(owners=owners):
                self.api.pod["metadata"]["ownerReferences"] = owners
                with self.assertRaises(ValueError):
                    self.pods.inspect("registration-1")
        self.api.pod["metadata"]["ownerReferences"] = _owner("ReplicaSet", "desktop-rs", "replica-uid")
        self.api.replica["metadata"]["ownerReferences"] = _owner("Deployment", "production-anki", "prod")
        with self.assertRaisesRegex(ValueError, "another deployment"):
            self.pods.inspect("registration-1")
        self.assertFalse(any(call[0] == "DELETE" for call in self.api.calls))

    def test_incomplete_inventory_and_unknown_instances_fail_closed(self) -> None:
        self.api.continuation = "next-page"
        with self.assertRaisesRegex(ValueError, "inventory is incomplete"):
            self.pods.inspect("registration-1")
        self.api.calls.clear()
        for instance in ("production", "../production", ""):
            with self.subTest(instance=instance), self.assertRaisesRegex(ValueError, "not configured"):
                self.pods.inspect(instance)
        self.assertEqual(self.api.calls, [])

    def test_old_pod_may_be_legacy_but_replacement_must_be_disposable(self) -> None:
        self.api.pod["spec"]["volumes"] = [
            {"name": "data", "persistentVolumeClaim": {"claimName": "retained-registration"}},
        ]
        workload = self.pods.inspect("registration-1")
        self.assertTrue(workload.disposable)
        self.assertFalse(workload.pods[0].disposable)
        self.pods.delete("registration-1", workload.pods[0])
        self.assertTrue(any(call[0] == "DELETE" for call in self.api.calls))

    def test_persistent_state_or_privileges_make_desktop_ineligible_for_reuse(self) -> None:
        specifications = []
        for field, value in (
            ("automountServiceAccountToken", True), ("hostNetwork", True),
            ("volumes", [{"name": "data", "hostPath": {"path": "/data"}}]),
            ("volumes", [{"name": "token", "projected": {"sources": []}}]),
        ):
            specifications.append(dict(_spec(), **{field: value}))
        for field, value in (
            ("readOnlyRootFilesystem", False), ("allowPrivilegeEscalation", True),
            ("runAsUser", 0), ("capabilities", {"drop": ["ALL"], "add": ["SYS_ADMIN"]}),
            ("seccompProfile", {"type": "Unconfined"}),
        ):
            spec = _spec()
            spec["containers"][0]["securityContext"][field] = value
            specifications.append(spec)
        for spec in specifications:
            with self.subTest(spec=spec):
                self.api.deployment["spec"]["template"]["spec"] = spec
                self.assertFalse(self.pods.inspect("registration-1").disposable)
        self.api.deployment["spec"]["template"]["spec"] = _spec()
        self.api.pod["status"]["conditions"] = []
        self.assertFalse(self.pods.inspect("registration-1").pods[0].ready)

    def test_direct_read_must_match_requested_name(self) -> None:
        old = self.pods.inspect("registration-1").pods[0]
        self.api.pod["metadata"]["name"] = "other-pod"
        with self.assertRaisesRegex(ValueError, "name mismatch"):
            self.pods.delete("registration-1", replace(old, uid="other-uid"))
        self.assertFalse(any(call[0] == "DELETE" for call in self.api.calls))


if __name__ == "__main__":
    unittest.main()
