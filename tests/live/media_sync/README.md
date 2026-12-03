# Disposable media-sync contract

This fixture extends the existing CI test image only. Its Anki client and local
sync server match the headless desktop's pinned Anki 25.02.7. Production images,
application dependencies, and the shared test image do not install this package.
The test requires the existing live gateway manifest and a private Docker network;
it skips during normal networkless discovery. Credentials and collections are
synthetic and are destroyed with the fixture.

Regenerate this isolated hash lock with uv 0.11.23 from the repository root:

```bash
uv pip compile tests/live/media_sync/requirements.in \
  --python-version 3.11 --python-platform x86_64-manylinux_2_35 \
  --constraints requirements-container-py311.lock \
  --constraints requirements-container-test-py311.lock \
  --generate-hashes --emit-index-url --no-annotate --only-binary :all: \
  --exclude-newer 2026-08-16T00:00:00Z --no-config --quiet \
  --output-file tests/live/media_sync/requirements.lock
```

Debian 12 supplies the wheel's required glibc. CI builds this fixture from its
exact test image, runs the real gateway/coordinator/worker write, then downloads
the note and checks the exact audio bytes from a second Anki client. It removes
the fixture container and image in the existing always-run cleanup. No real
AnkiWeb account, TTS provider or production storage is used.
