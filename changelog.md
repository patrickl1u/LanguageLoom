# Changelog

## 0.15.1

- Keep local environment files, private keys, and Anki collections out of the
  Docker build context, including when they are stored under the source tree.
- Wait for the study workspace to become healthy in the Compose quickstart.

## 0.15.0

- Add a Docker Compose setup for the standalone study workspace with
  a loopback port and persistent Anki storage.

## 0.14.2

- Remove private deployment references and personal identifiers from
  the public snapshot. Registration endpoints and the dedicated recovery
  runtime are configured by the operator.

## 0.14.1

- Prepare the public Anki Builder source snapshot with portable setup
  and tests. Operators supply credentials, Discord identities, the optional
  Chinese learning corpus, and any IndexTTS reference recording locally.
