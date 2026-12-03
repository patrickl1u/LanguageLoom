"""Start a tiny standalone local collection without loading application services."""

import argparse
import json
from contextlib import ExitStack
from pathlib import Path

import httpx
import uvicorn

from anki_builder_app.configuration.local_ui import activity_client_secret

from .app import create_app
from .collection import ActivityCollections, LocalCollection
from .activity import ActivityConfig, ActivityService, DiscordOAuthClient
from .connected_decks import ConnectedDecksClient


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path(".local-ui"))
    parser.add_argument("--settings-demo", action="store_true", help="Enable isolated canonical profile settings for UX rehearsal")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--no-access-log", action="store_true", help="Disable HTTP request logging")
    parser.add_argument("--allow-host", action="append", default=[], help="Additional HTTP Host name or IP (repeatable)")
    parser.add_argument("--activity-origin", help="Enable the signed Discord Activity at this HTTPS origin")
    parser.add_argument("--activity-collections-dir", type=Path, help="Enable personal native Anki storage in the Discord Activity")
    parser.add_argument("--connected-decks-origin", help="Private service origin for existing linked Anki decks")
    parser.add_argument("--application-config", type=Path, default=Path(".local-ui-activity/application.json"))
    parser.add_argument("--env-file", type=Path, default=Path(".env.tmp"))
    parser.add_argument("--tts-env-file", type=Path, help="Enable remote Activity speech using a tts-service developer env file")
    parser.add_argument("--shanghainese-speech-env-file", type=Path, help="Enable the Shanghainese recording catalog")
    args = parser.parse_args()
    if (args.tts_env_file or args.shanghainese_speech_env_file) and not args.activity_origin:
        parser.error("Remote Activity speech requires --activity-origin.")
    if args.settings_demo and args.activity_origin:
        parser.error("The settings demo is local-only; Activity identity must use its authenticated account binding.")
    hosts = ("127.0.0.1", "localhost", *args.allow_host)
    activity = None
    if args.activity_origin:
        if args.data_dir.resolve() == Path(".local-ui").resolve():
            parser.error("Activity mode requires a separate --data-dir with synthetic data.")
        application = json.loads(args.application_config.read_text())
        config = ActivityConfig(client_id=application["id"], public_key=application["verify_key"],
                                public_origin=args.activity_origin,
                                client_secret=activity_client_secret(args.env_file))
        activity = ActivityService(config, DiscordOAuthClient(config, httpx.AsyncClient(timeout=15))
                                   if config.client_secret else None)
    activity_collections = None
    if args.activity_collections_dir:
        if activity is None or activity.oauth is None:
            parser.error("Personal Activity collections require Discord OAuth sign-in.")
        directory = args.activity_collections_dir.resolve()
        if directory == args.data_dir.resolve():
            parser.error("Use a dedicated directory for personal Activity collections.")
        activity_collections = ActivityCollections(directory)
    connected_decks = None
    if args.connected_decks_origin:
        if activity is None or activity.oauth is None:
            parser.error("Connected decks require Discord OAuth sign-in.")
        try:
            connected_decks = ConnectedDecksClient(
                args.connected_decks_origin, httpx.AsyncClient(timeout=30, trust_env=False),
            )
        except ValueError as exc:
            parser.error(str(exc))
    settings = None
    if args.settings_demo:
        from anki_builder_app.composition.local_ui import demo_settings

        settings = demo_settings(args.data_dir.resolve())
    with ExitStack() as resources:
        speech = shanghainese_speech = None
        if args.tts_env_file or args.shanghainese_speech_env_file:
            if activity is None or activity.oauth is None:
                parser.error("Remote Activity speech requires Discord OAuth sign-in.")
            from anki_builder_app.composition.local_ui import activity_speech

            try:
                if args.tts_env_file:
                    speech = resources.enter_context(activity_speech(args.tts_env_file))
                if args.shanghainese_speech_env_file:
                    shanghainese_speech = resources.enter_context(activity_speech(args.shanghainese_speech_env_file))
            except ValueError as exc:
                parser.error(str(exc))
        uvicorn.run(create_app(LocalCollection(args.data_dir.resolve()), allowed_hosts=hosts,
                               activity=activity, profile_settings=settings, speech=speech,
                               shanghainese_speech=shanghainese_speech, activity_collections=activity_collections,
                               connected_decks=connected_decks),
                    host=args.host, port=args.port, access_log=not args.no_access_log)


if __name__ == "__main__":
    main()
