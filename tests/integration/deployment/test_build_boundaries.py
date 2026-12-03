"""Container build-context invariants for portable container images."""

from __future__ import annotations

import hashlib
from pathlib import Path
import re
import unittest


REPO_ROOT = Path(__file__).resolve().parents[3]
SHA256_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
FULL_GIT_SHA = re.compile(r"[0-9a-f]{40}\Z")
LOCK_PROVENANCE_SCHEMA = "anki-builder-container-lock-provenance-v1"
ACTIVE_REQUIREMENT_INPUTS = (
    "requirements-container-build.txt",
    "requirements-container.txt",
    "requirements-container-runtime.txt",
    "requirements-container-test.txt",
    "requirements-indextts.txt",
)
CONTAINER_LOCKS = (
    "requirements-container-build-py311.lock",
    "requirements-container-py311.lock",
    "requirements-container-runtime.lock",
    "requirements-container-test-py311.lock",
)
LOCK_PROVENANCE_SPECS = {
    "requirements-container-build-py311.lock": (
        "build|python=3.11|platform=x86_64-manylinux_2_28|index=pypi|"
        "uv=0.11.23|exclude-newer=2026-08-16T00:00:00Z",
        (
            "scripts/update_container_locks.sh",
            "requirements-container-build.txt",
        ),
    ),
    "requirements-container-py311.lock": (
        "app|python=3.11|platform=x86_64-manylinux_2_28|"
        "index=pypi+torch-cpu-routing|uv=0.11.23|"
        "exclude-newer=2026-08-16T00:00:00Z",
        (
            "scripts/update_container_locks.sh",
            "requirements-container-build.txt",
            "requirements-container.txt",
        ),
    ),
    "requirements-container-test-py311.lock": (
        "test|python=3.11|platform=x86_64-manylinux_2_28|index=pypi|"
        "app-constraint=requirements-container-py311.lock|uv=0.11.23|"
        "exclude-newer=2026-08-16T00:00:00Z",
        (
            "scripts/update_container_locks.sh",
            "requirements-container-build.txt",
            "requirements-container.txt",
            "requirements-container-test.txt",
        ),
    ),
    "requirements-container-runtime.lock": (
        "runtime|python=3.11|platform=x86_64-manylinux_2_28|"
        "indexes=pytorch-cu128,pypi|source=indextts-full-sha|uv=0.11.23|"
        "exclude-newer=2026-08-16T00:00:00Z",
        (
            "scripts/update_container_locks.sh",
            "requirements-container-build.txt",
            "requirements-container-runtime.txt",
            "requirements-indextts.txt",
            "requirements-indextts-source.txt",
        ),
    ),
}


def _normalized_requirement_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _lock_versions(filename: str) -> dict[str, str]:
    return {
        _normalized_requirement_name(match.group(1)): match.group(2)
        for line in (REPO_ROOT / filename).read_text(encoding="utf-8").splitlines()
        if (match := re.match(r"^([A-Za-z0-9_.-]+)==([^\s;\\]+)", line))
    }


def _expected_lock_provenance(identity: str, inputs: tuple[str, ...]) -> str:
    digest = hashlib.sha256()
    digest.update(LOCK_PROVENANCE_SCHEMA.encode("utf-8"))
    digest.update(b"\0")
    digest.update(identity.encode("utf-8"))
    digest.update(b"\0")
    for relative_path in inputs:
        contents = (REPO_ROOT / relative_path).read_bytes()
        digest.update(relative_path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(len(contents)).encode("ascii"))
        digest.update(b"\0")
        digest.update(contents)
        digest.update(b"\0")
    return digest.hexdigest()


class BuildBoundaryTests(unittest.TestCase):
    def test_active_dockerfile_pins_external_images_and_apt_snapshot(
        self,
    ) -> None:
        dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
        arg_defaults = dict(
            re.findall(r"^ARG ([A-Z][A-Z0-9_]*)=([^\s]+)$", dockerfile, re.M)
        )
        stages: set[str] = set()

        for match in re.finditer(
            r"^FROM\s+(\S+)(?:\s+AS\s+(\S+))?", dockerfile, re.M | re.I
        ):
            image, stage = match.groups()
            if image not in stages and image != "scratch":
                digest_variable = re.search(r"@\$\{([A-Z][A-Z0-9_]*)\}$", image)
                if digest_variable is None:
                    self.assertRegex(image, r"@sha256:[0-9a-f]{64}$")
                else:
                    self.assertRegex(
                        arg_defaults.get(digest_variable.group(1), ""),
                        SHA256_DIGEST,
                    )
            if stage is not None:
                stages.add(stage)

        for image in re.findall(r"^COPY\s+--from=(\S+)", dockerfile, re.M):
            if image not in stages:
                self.assertRegex(image, r"@sha256:[0-9a-f]{64}$")

        self.assertRegex(
            arg_defaults.get("DEBIAN_SNAPSHOT", ""),
            r"20[0-9]{6}T[0-9]{6}Z",
        )
        self.assertIn("snapshot.debian.org/archive/debian/", dockerfile)
        self.assertIn("snapshot.debian.org/archive/debian-security/", dockerfile)
        self.assertIn('Acquire::Check-Valid-Until "false";', dockerfile)

    def test_test_dependencies_are_independent_of_source_and_workflow_copies(self) -> None:
        dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
        stages = {
            name: (parent, body)
            for parent, name, body in re.findall(
                r"^FROM (\S+) AS (\S+)\n(.*?)(?=^FROM |\Z)",
                dockerfile, re.M | re.S,
            )
        }
        self.assertEqual(stages["app-deps"][0], "base")
        self.assertEqual(stages["test-deps"][0], "app-deps")
        self.assertEqual(stages["test-browser-deps"][0], "test-deps")
        for name in ("base", "app-deps", "test-deps", "test-browser-deps"):
            with self.subTest(stage=name):
                body = stages[name][1]
                for source in ("anki_builder_app", "scripts", "tests", "Dockerfile"):
                    self.assertNotRegex(body, rf"(?m)^COPY .*\b{re.escape(source)}\b")
        self.assertIn("--torch-backend cpu", stages["app-deps"][1])
        self.assertIn("-r requirements-container-test.lock", stages["test-deps"][1])
        self.assertIn("playwright install --with-deps chromium", stages["test-browser-deps"][1])
        self.assertEqual(stages["test-source"][0], "scratch")
        self.assertIn("COPY tests ./tests", stages["test-source"][1])
        for target, parent in (("app", "app-deps"), ("test-core", "test-deps"), ("test", "test-browser-deps")):
            with self.subTest(target=target):
                self.assertEqual(stages[target][0], parent)
                self.assertIn("USER 10001:10001", stages[target][1])
                if target != "app":
                    self.assertIn("COPY --from=test-source /app/ /app/", stages[target][1])
                    self.assertNotRegex(stages[target][1], r"(?m)^RUN ")
        self.assertEqual(stages["final"][0], "runtime")

    def test_container_installs_use_strict_hash_locks(self) -> None:
        dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
        lock_script = (REPO_ROOT / "scripts/update_container_locks.sh").read_text(
            encoding="utf-8"
        )

        self.assertEqual(dockerfile.count("--require-hashes"), 6)
        self.assertEqual(dockerfile.count("--only-binary :all:"), 3)
        self.assertEqual(
            dockerfile.count("--no-build-isolation --require-hashes"),
            3,
        )
        self.assertEqual(dockerfile.count("uv pip install --no-config"), 6)
        self.assertIn("--torch-backend cu128", dockerfile)
        self.assertIn("--torch-backend cpu", dockerfile)
        self.assertEqual(lock_script.count("--torch-backend cu128"), 1)
        self.assertNotIn("unsafe-best-match", dockerfile)
        self.assertEqual(lock_script.count("--build-constraints"), 3)
        self.assertIn(
            '--constraints "$generated_dir/$app_lock"',
            lock_script,
        )
        self.assertIn("--only-binary :all:", lock_script)
        self.assertIn(
            "COPY ${CONTAINER_BUILD_LOCK} ./requirements-container-build.lock",
            dockerfile,
        )
        self.assertIn(
            "COPY requirements-container*.txt requirements-container*.lock "
            "requirements-indextts*.txt ./",
            dockerfile,
        )
        self.assertIn("COPY Dockerfile .dockerignore .python-version ./", dockerfile)
        for lock_name in CONTAINER_LOCKS:
            with self.subTest(lock_name=lock_name):
                self.assertTrue((REPO_ROOT / lock_name).is_file())

    def test_active_requirement_inputs_are_exactly_pinned(self) -> None:
        requirement = re.compile(r"^([A-Za-z0-9_.-]+)(?:\[[^]]+\])?==([^\s]+)$")
        direct_versions: dict[str, dict[str, str]] = {}
        for filename in ACTIVE_REQUIREMENT_INPUTS:
            direct_versions[filename] = {}
            for line_number, raw_line in enumerate(
                (REPO_ROOT / filename).read_text(encoding="utf-8").splitlines(),
                start=1,
            ):
                line = raw_line.strip()
                if not line or line.startswith(("#", "--")):
                    continue
                with self.subTest(filename=filename, line=line_number):
                    match = requirement.fullmatch(line)
                    self.assertIsNotNone(match)
                    assert match is not None
                    name, version = match.groups()
                    direct_versions[filename][_normalized_requirement_name(name)] = (
                        version
                    )

        lock_targets = {
            "requirements-container-build.txt": (
                "requirements-container-build-py311.lock",
            ),
            "requirements-container.txt": (
                "requirements-container-py311.lock",
            ),
            "requirements-container-runtime.txt": (
                "requirements-container-runtime.lock",
            ),
            "requirements-indextts.txt": ("requirements-container-runtime.lock",),
            "requirements-container-test.txt": (
                "requirements-container-test-py311.lock",
            ),
        }
        for input_name, lock_names in lock_targets.items():
            for lock_name in lock_names:
                lock_versions = _lock_versions(lock_name)
                with self.subTest(input_name=input_name, lock_name=lock_name):
                    self.assertLessEqual(
                        direct_versions[input_name].items(), lock_versions.items()
                    )

        source_lines = [
            line.strip()
            for line in (REPO_ROOT / "requirements-indextts-source.txt")
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(len(source_lines), 1)
        source_url, revision_and_fragment = source_lines[0].rsplit("@", 1)
        revision = revision_and_fragment.partition("#")[0]
        self.assertEqual(
            source_url,
            "git+https://github.com/index-tts/index-tts.git",
        )
        self.assertRegex(revision, FULL_GIT_SHA)
        self.assertEqual(
            revision_and_fragment[len(revision) :],
            "#egg=indextts",
        )

    def test_container_locks_match_exact_local_input_provenance(self) -> None:
        self.assertEqual(set(CONTAINER_LOCKS), set(LOCK_PROVENANCE_SPECS))
        for filename, (identity, inputs) in LOCK_PROVENANCE_SPECS.items():
            contents = (REPO_ROOT / filename).read_text(encoding="utf-8")
            targets = re.findall(
                r"^# anki-builder-lock-target: (.+)$",
                contents,
                re.M,
            )
            provenances = re.findall(
                r"^# anki-builder-lock-provenance: sha256:([0-9a-f]{64})$",
                contents,
                re.M,
            )
            with self.subTest(filename=filename):
                self.assertEqual(targets, [identity])
                self.assertNotIn("/tmp/", contents)
                self.assertEqual(
                    provenances,
                    [_expected_lock_provenance(identity, inputs)],
                )

    def test_test_lock_shared_packages_match_the_app_lock(self) -> None:
        app_versions = _lock_versions("requirements-container-py311.lock")
        test_versions = _lock_versions("requirements-container-test-py311.lock")
        shared = app_versions.keys() & test_versions.keys()
        self.assertTrue(shared)
        self.assertEqual(
            {name: app_versions[name] for name in shared},
            {name: test_versions[name] for name in shared},
        )

    def test_container_locks_pin_and_hash_every_registry_requirement(
        self,
    ) -> None:
        for filename in CONTAINER_LOCKS:
            lines = (REPO_ROOT / filename).read_text(encoding="utf-8").splitlines()
            starts = [
                index
                for index, line in enumerate(lines)
                if line and not line[0].isspace() and not line.startswith(("#", "--"))
            ]
            self.assertTrue(starts, filename)
            starts.append(len(lines))
            for start, end in zip(starts[:-1], starts[1:], strict=True):
                with self.subTest(filename=filename, line=start + 1):
                    self.assertIn("==", lines[start])
                    self.assertTrue(
                        any(
                            re.fullmatch(
                                r"\s+--hash=sha256:[0-9a-f]{64}(?: \\)?",
                                line,
                            )
                            for line in lines[start:end]
                        )
                    )

    def test_runtime_image_carries_immutable_source_revision(self) -> None:
        dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")

        self.assertIn(
            "ARG ANKI_BUILDER_RELEASE_REVISION=development",
            dockerfile,
        )
        self.assertIn(
            'ANKI_BUILDER_RELEASE_REVISION="${ANKI_BUILDER_RELEASE_REVISION}"',
            dockerfile,
        )
        self.assertGreater(
            dockerfile.index("ARG ANKI_BUILDER_RELEASE_REVISION=development"),
            dockerfile.index("COPY scripts ./scripts"),
        )

    def test_environment_examples_are_available_to_the_test_image(self) -> None:
        dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
        dockerignore = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")

        self.assertIn(
            "COPY .env.example ./",
            dockerfile,
        )
        self.assertIn("!.env.example", dockerignore)
        self.assertTrue((REPO_ROOT / ".env.example").is_file())

    def test_single_source_top_level_copy_paths_exist(self) -> None:
        dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
        sources = re.findall(
            r"^COPY ([A-Za-z0-9_.-]+) \./[^ \n]+$",
            dockerfile,
            re.M,
        )

        self.assertGreater(len(sources), 0)
        for source in sources:
            with self.subTest(source=source):
                self.assertTrue((REPO_ROOT / source).exists())


if __name__ == "__main__":
    unittest.main()
