import base64
import hashlib
import http.client
import http.server
import json
import os
import secrets
import shutil
import sqlite3
import ssl
import threading
import time
from urllib.parse import quote, urljoin, urlsplit

import aqt
from anki.media import media_paths_from_col_path
from AnkiConnectDev import AnkiConnect, util
from aqt import gui_hooks

_MEDIA_SYNC_ABORT_TIMEOUT_SECONDS = 30
_MEDIA_SYNC_POLL_SECONDS = 0.25
_MEDIA_SYNC_TIMEOUT_SECONDS = 9 * 60
_SERVER_DOWNLOAD_MEDIA_SYNC_TIMEOUT_SECONDS = 45 * 60


class _MediaAbortUnconfirmed(Exception):
    """Keep the job fenced until the gateway quarantines unresolved media work."""


_DOWNLOAD_ONLY_MEDIA_DEFAULT_ENDPOINT = "https://sync.ankiweb.net/"
_DOWNLOAD_ONLY_MEDIA_METHODS = frozenset(
    {"begin", "mediaChanges", "downloadFiles", "mediaSanity"}
)
_DOWNLOAD_ONLY_MEDIA_UPLOAD_METHOD = "uploadChanges"
_DOWNLOAD_ONLY_MEDIA_MAX_REQUEST_BYTES = 8 * 1024 * 1024
_DOWNLOAD_ONLY_MEDIA_MAX_REDIRECT_BODY_BYTES = 64 * 1024
_DOWNLOAD_ONLY_MEDIA_MAX_REDIRECTS = 3
_DOWNLOAD_ONLY_MEDIA_RESPONSE_CHUNK_BYTES = 64 * 1024
_DOWNLOAD_ONLY_MEDIA_HOP_HEADERS = frozenset(
    {
        "connection",
        "content-length",
        "host",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)


def _is_ankiweb_sync_hostname(hostname):
    return hostname == "ankiweb.net" or hostname.endswith(".ankiweb.net")


def _validated_media_sync_endpoint(auth):
    endpoint = _field_value(auth, "endpoint")
    if endpoint in (None, ""):
        endpoint = _DOWNLOAD_ONLY_MEDIA_DEFAULT_ENDPOINT
    if not isinstance(endpoint, str) or any(
        ord(character) <= 0x20 or ord(character) == 0x7F for character in endpoint
    ):
        raise Exception("media sync endpoint must be a string")
    parsed = urlsplit(endpoint)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or not _is_ankiweb_sync_hostname(parsed.hostname)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise Exception("media sync endpoint is not a trusted AnkiWeb HTTPS base URL")
    try:
        port = parsed.port
    except ValueError as error:
        raise Exception("media sync endpoint has an invalid port") from error
    if port not in (None, 443):
        raise Exception("media sync endpoint must use the AnkiWeb HTTPS port")
    return endpoint


def _media_sync_io_timeout(auth):
    value = _field_value(auth, "io_timeout_secs", "ioTimeoutSecs")
    if value is None:
        return 30
    if type(value) is not int or value <= 0 or value > 60 * 60:
        raise Exception("media sync I/O timeout is invalid")
    return value


def _auth_with_endpoint(auth, endpoint):
    if isinstance(auth, dict):
        copied = dict(auth)
        copied["endpoint"] = endpoint
        return copied
    try:
        copied = type(auth)()
        copied.CopyFrom(auth)
        copied.endpoint = endpoint
    except Exception as error:
        raise Exception("media sync auth cannot be safely copied") from error
    return copied


def _read_exact(stream, length):
    data = stream.read(length)
    if len(data) != length:
        raise Exception("download-only media proxy received a truncated request")
    return data


def _read_chunked_request(stream):
    body = bytearray()
    while True:
        line = stream.readline(128)
        if not line or len(line) >= 128 or not line.endswith(b"\r\n"):
            raise Exception("download-only media proxy received invalid chunk framing")
        try:
            size = int(line[:-2].split(b";", 1)[0], 16)
        except ValueError as error:
            raise Exception(
                "download-only media proxy received an invalid chunk size"
            ) from error
        if size < 0:
            raise Exception("download-only media proxy received an invalid chunk size")
        if size == 0:
            while True:
                trailer = stream.readline(8192)
                if not trailer or len(trailer) >= 8192:
                    raise Exception(
                        "download-only media proxy received invalid chunk trailers"
                    )
                if trailer == b"\r\n":
                    return bytes(body)
        if len(body) + size > _DOWNLOAD_ONLY_MEDIA_MAX_REQUEST_BYTES:
            raise Exception("download-only media proxy request is too large")
        body.extend(_read_exact(stream, size))
        if _read_exact(stream, 2) != b"\r\n":
            raise Exception("download-only media proxy received invalid chunk framing")


def _read_proxy_request(handler):
    transfer_encodings = handler.headers.get_all("Transfer-Encoding", [])
    content_lengths = handler.headers.get_all("Content-Length", [])
    if transfer_encodings:
        if content_lengths or ",".join(transfer_encodings).strip().lower() != "chunked":
            raise Exception("download-only media proxy request framing is ambiguous")
        return _read_chunked_request(handler.rfile)
    if not content_lengths:
        return b""
    if len(content_lengths) != 1:
        raise Exception("download-only media proxy request framing is ambiguous")
    try:
        length = int(content_lengths[0], 10)
    except ValueError as error:
        raise Exception(
            "download-only media proxy received an invalid content length"
        ) from error
    if length < 0 or length > _DOWNLOAD_ONLY_MEDIA_MAX_REQUEST_BYTES:
        raise Exception("download-only media proxy request is too large")
    return _read_exact(handler.rfile, length)


class _DownloadOnlyMediaProxy:
    """Loopback transport that cannot forward Anki media uploadChanges."""

    _allowed_methods = _DOWNLOAD_ONLY_MEDIA_METHODS
    _proxy_label = "media sync"
    _route_namespace = "msync"
    _thread_name = "anki-builder-download-only-media-proxy"
    _upload_method = _DOWNLOAD_ONLY_MEDIA_UPLOAD_METHOD

    def __init__(self, auth):
        self._upstream_endpoint = _validated_media_sync_endpoint(auth)
        upstream = urlsplit(self._upstream_endpoint)
        self._upstream_scheme = upstream.scheme
        self._upstream_hostname = upstream.hostname
        self._io_timeout = _media_sync_io_timeout(auth)
        self._token = secrets.token_urlsafe(24)
        self._lock = threading.Lock()
        self._events = []
        self._request_counts = {
            method: 0 for method in sorted(self._allowed_methods)
        }
        self._blocked_upload_requests = 0
        self._denied_requests = 0
        self._forward_failures = 0
        self._ssl_context = ssl.create_default_context()
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                owner._handle_post(self)

            def do_GET(self):
                owner._deny_non_post(self)

            do_DELETE = do_GET
            do_HEAD = do_GET
            do_OPTIONS = do_GET
            do_PATCH = do_GET
            do_PUT = do_GET

            def log_message(self, _format, *args):
                del args

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._server.block_on_close = False
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name=self._thread_name,
            daemon=True,
        )
        port = self._server.server_address[1]
        self.endpoint = f"http://127.0.0.1:{port}/{self._token}/"
        self.auth = _auth_with_endpoint(auth, self.endpoint)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, _error_type, _error, _traceback):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)
        if self._thread.is_alive() and _error is None:
            raise Exception("download-only media proxy did not stop")

    def _method_from_path(self, path):
        parsed = urlsplit(path)
        if parsed.query or parsed.fragment:
            return None
        prefix = f"/{self._token}/{self._route_namespace}/"
        if not parsed.path.startswith(prefix):
            return None
        method = parsed.path[len(prefix) :]
        if not method or "/" in method:
            return None
        return method

    def _send_empty(self, handler, status):
        handler.send_response(status)
        handler.send_header("Content-Length", "0")
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.close_connection = True

    def _deny_non_post(self, handler):
        with self._lock:
            self._denied_requests += 1
        self._send_empty(handler, 405)

    def _record_completed_response(self, method, status, response_bytes):
        with self._lock:
            self._request_counts[method] += 1
            self._events.append(
                {
                    "method": method,
                    "response_bytes": response_bytes,
                    "status": status,
                }
            )

    def _handle_post(self, handler):
        method = self._method_from_path(handler.path)
        if method == self._upload_method:
            with self._lock:
                self._blocked_upload_requests += 1
            self._send_empty(handler, 403)
            return
        if method not in self._allowed_methods:
            with self._lock:
                self._denied_requests += 1
            self._send_empty(handler, 403)
            return
        try:
            body = _read_proxy_request(handler)
            connection, response = self._forward_request(
                method,
                body,
                handler.headers,
            )
        except Exception:
            with self._lock:
                self._forward_failures += 1
            self._send_empty(handler, 502)
            return
        response_bytes = 0
        try:
            chunk = response.read(_DOWNLOAD_ONLY_MEDIA_RESPONSE_CHUNK_BYTES)
            handler.send_response(response.status)
            for name, value in response.getheaders():
                if name.lower() not in _DOWNLOAD_ONLY_MEDIA_HOP_HEADERS:
                    handler.send_header(name, value)
            content_length = response.getheader("Content-Length")
            if content_length is not None:
                handler.send_header("Content-Length", content_length)
            handler.send_header("Connection", "close")
            if not chunk:
                self._record_completed_response(method, response.status, 0)
                handler.end_headers()
            else:
                handler.end_headers()
            while chunk:
                next_chunk = response.read(_DOWNLOAD_ONLY_MEDIA_RESPONSE_CHUNK_BYTES)
                response_bytes += len(chunk)
                if not next_chunk:
                    self._record_completed_response(
                        method,
                        response.status,
                        response_bytes,
                    )
                handler.wfile.write(chunk)
                chunk = next_chunk
            handler.wfile.flush()
        except Exception:
            with self._lock:
                self._forward_failures += 1
        finally:
            handler.close_connection = True
            response.close()
            connection.close()

    def _request_headers(self, incoming_headers):
        headers = {}
        for name, value in incoming_headers.items():
            if name.lower() not in _DOWNLOAD_ONLY_MEDIA_HOP_HEADERS:
                headers[name] = value
        headers["Connection"] = "close"
        return headers

    def _validated_target(self, target, method):
        parsed = urlsplit(target)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or not _is_ankiweb_sync_hostname(parsed.hostname)
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.path != f"/{self._route_namespace}/{method}"
        ):
            raise Exception(
                f"{self._proxy_label} redirect left its download-only route"
            )
        try:
            port = parsed.port
        except ValueError as error:
            raise Exception(
                f"{self._proxy_label} redirect has an invalid port"
            ) from error
        if port not in (None, 443):
            raise Exception(
                f"{self._proxy_label} redirect attempted to disclose sync auth"
            )
        return parsed

    def _open_connection(self, parsed):
        if parsed.scheme == "https":
            return http.client.HTTPSConnection(
                parsed.hostname,
                parsed.port or 443,
                timeout=self._io_timeout,
                context=self._ssl_context,
            )
        return http.client.HTTPConnection(
            parsed.hostname,
            parsed.port or 80,
            timeout=self._io_timeout,
        )

    def _forward_request(self, method, body, incoming_headers):
        target = urljoin(
            self._upstream_endpoint,
            f"{self._route_namespace}/{method}",
        )
        headers = self._request_headers(incoming_headers)
        for redirect_count in range(_DOWNLOAD_ONLY_MEDIA_MAX_REDIRECTS + 1):
            parsed = self._validated_target(target, method)
            connection = self._open_connection(parsed)
            connection.request("POST", parsed.path, body=body, headers=headers)
            response = connection.getresponse()
            if response.status not in {307, 308}:
                if 300 <= response.status < 400:
                    response.close()
                    connection.close()
                    raise Exception(
                        f"{self._proxy_label} returned an unsafe redirect"
                    )
                return connection, response
            if redirect_count >= _DOWNLOAD_ONLY_MEDIA_MAX_REDIRECTS:
                response.close()
                connection.close()
                raise Exception(
                    f"{self._proxy_label} exceeded its redirect limit"
                )
            location = response.getheader("Location")
            redirect_body = response.read(
                _DOWNLOAD_ONLY_MEDIA_MAX_REDIRECT_BODY_BYTES + 1
            )
            response.close()
            connection.close()
            if (
                not location
                or len(redirect_body) > _DOWNLOAD_ONLY_MEDIA_MAX_REDIRECT_BODY_BYTES
            ):
                raise Exception(
                    f"{self._proxy_label} returned an invalid redirect"
                )
            target = urljoin(target, location)
        raise Exception(f"{self._proxy_label} exceeded its redirect limit")

    def raise_if_upload_was_attempted(self):
        with self._lock:
            blocked = self._blocked_upload_requests
        if blocked:
            raise Exception(
                "download-only recovery refused an Anki "
                f"{self._upload_method} request"
            )

    def completion_evidence(self):
        with self._lock:
            counts = dict(self._request_counts)
            blocked = self._blocked_upload_requests
            denied = self._denied_requests
            failures = self._forward_failures
            events = list(self._events)
        if blocked:
            raise Exception(
                "download-only media recovery refused an Anki uploadChanges request"
            )
        if denied or failures:
            raise Exception("download-only media proxy did not complete cleanly")
        if any(not 200 <= event["status"] < 300 for event in events):
            raise Exception("download-only media proxy returned a failed upstream status")
        if counts["begin"] != 1:
            raise Exception(
                "download-only media sync did not complete one begin request"
            )
        if counts["mediaSanity"] not in {0, 1}:
            raise Exception("download-only media sync repeated its sanity request")
        transcript = json.dumps(
            events,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("ascii")
        return {
            "download_only_transport": "loopback-media-route-allowlist-v1",
            "media_begin_request_count": counts["begin"],
            "media_changes_request_count": counts["mediaChanges"],
            "media_download_request_count": counts["downloadFiles"],
            "media_sanity_request_count": counts["mediaSanity"],
            "media_upload_request_count": 0,
            "media_blocked_upload_request_count": blocked,
            "media_transport_transcript_sha256": hashlib.sha256(transcript).hexdigest(),
        }


class _DownloadOnlyCollectionProxy(_DownloadOnlyMediaProxy):
    """Loopback transport that permits only pinned Anki collection download."""

    _allowed_methods = frozenset({"download"})
    _proxy_label = "collection sync"
    _route_namespace = "sync"
    _thread_name = "anki-builder-download-only-collection-proxy"
    _upload_method = "upload"

    def completion_evidence(self):
        with self._lock:
            counts = dict(self._request_counts)
            blocked = self._blocked_upload_requests
            denied = self._denied_requests
            failures = self._forward_failures
            events = list(self._events)
        if blocked:
            raise Exception(
                "download-only collection recovery refused an Anki upload request"
            )
        if denied or failures:
            raise Exception("download-only collection proxy did not complete cleanly")
        if any(not 200 <= event["status"] < 300 for event in events):
            raise Exception(
                "download-only collection proxy returned a failed upstream status"
            )
        if counts["download"] != 1:
            raise Exception(
                "download-only collection sync did not complete one download request"
            )
        transcript = json.dumps(
            events,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("ascii")
        return {
            "collection_blocked_upload_request_count": blocked,
            "collection_download_request_count": counts["download"],
            "collection_transport_transcript_sha256": hashlib.sha256(
                transcript
            ).hexdigest(),
            "collection_upload_request_count": 0,
            "download_only_transport": "loopback-collection-route-allowlist-v1",
        }


def _assert_accepting_work(window):
    if bool(getattr(window, "_anki_builder_draining", False)):
        raise Exception("Anki is draining for shutdown")


def _begin_drain(window):
    window._anki_builder_draining = True
    return {"draining": True}


def _disable_automatic_sync(window):
    profile = window.pm.profile
    changed = False
    if profile is not None:
        changed = (
            profile.get("autoSync", True)
            or profile.get("autoSyncMediaMinutes", 15) != 0
        )
        profile["autoSync"] = False
        profile["autoSyncMediaMinutes"] = 0
    if window.pm.check_for_updates():
        window.pm.set_update_check(False)
        changed = True
    if changed and window.pm.name is not None:
        window.pm.save()


def _disable_automatic_sync_for_open_profile():
    window = aqt.mw
    if window is not None:
        _disable_automatic_sync(window)


def _assert_profile_switch_ready(window):
    status = _profile_switch_status(window)
    if status["background_operations"]:
        raise Exception(
            "cannot switch Anki profiles while a background operation is active"
        )
    if status["media_syncing"]:
        raise Exception(
            "cannot switch Anki profiles while media sync is active"
        )


def _profile_switch_status(window):
    sync_job = _current_sync_job(window)
    sync_job_active = bool(sync_job is not None and not sync_job["terminal"])
    background_operations = max(
        0,
        int(getattr(window, "_background_op_count", 0) or 0),
    )
    if sync_job_active:
        background_operations = max(1, background_operations)
    media_syncer = getattr(window, "media_syncer", None)
    media_syncing = bool(
        media_syncer is not None and media_syncer.is_syncing()
    )
    collection = getattr(window, "col", None)
    if collection is not None and not sync_job_active:
        status = collection.media_sync_status()
        if bool(_field_value(status, "active")):
            media_syncing = True
    return {
        "ready": not background_operations and not media_syncing,
        "background_operations": background_operations,
        "media_syncing": media_syncing,
    }


def _safe_value(value):
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    name = getattr(value, "name", None)
    if isinstance(name, str):
        return name
    try:
        return int(value)
    except Exception:
        return repr(value)


def _object_info(obj):
    fields = {}
    list_fields = getattr(obj, "ListFields", None)
    if callable(list_fields):
        for field, value in list_fields():
            fields[field.name] = _safe_value(value)
    for name in dir(obj):
        if name.startswith("_"):
            continue
        try:
            value = getattr(obj, name)
        except Exception:
            continue
        if callable(value):
            continue
        fields[name] = _safe_value(value)
    return fields


def _field_value(obj, *names):
    for name in names:
        try:
            value = getattr(obj, name)
        except Exception:
            continue
        if value is not None:
            return value
    list_fields = getattr(obj, "ListFields", None)
    if callable(list_fields):
        for field, value in list_fields():
            if field.name in names:
                return value
    return None


def _sync_auth(window):
    auth = window.pm.sync_auth()
    if not auth:
        raise Exception("sync: auth not configured")
    return auth


def _state_from_params(sync_state):
    if isinstance(sync_state, str):
        state = json.loads(sync_state)
    elif isinstance(sync_state, dict):
        state = sync_state
    else:
        raise Exception("sync state must be a JSON object")
    if not isinstance(state, dict):
        raise Exception("sync state must be a JSON object")
    sync_key = state.get("syncKey")
    if not isinstance(sync_key, str) or not sync_key.strip():
        raise Exception("sync state is missing syncKey")
    return state


def _apply_sync_state_to_current_profile_if_missing(window, sync_state):
    state = _state_from_params(sync_state)
    profile = window.pm.profile
    refreshing = bool(profile.get("syncKey"))
    identity_bound = state.get("ankiBuilderAccountBindingVersion") == 1
    if refreshing:
        # Existing deployed accounts retain their historical loading contract.
        # Only explicit registrations opt into identity-checked refreshes.
        if not identity_bound:
            return "preserved"

        def text(value):
            return value.strip() if isinstance(value, str) else ""

        old_user = text(profile.get("syncUser")).casefold()
        new_user = text(state.get("syncUser")).casefold()
        same_server = (
            text(profile.get("customSyncUrl")).rstrip("/")
            == text(state.get("customSyncUrl")).rstrip("/")
        )
        same_account = same_server and (
            old_user == new_user
            if old_user and new_user
            else profile.get("syncKey") == state.get("syncKey")
        )
        if not same_account:
            raise Exception(
                "This profile belongs to a different AnkiWeb login. "
                "Reconnect through Anki Setup to prepare an isolated account; "
                "the existing collection has not been replaced."
            )
        if (
            profile.get("syncKey") == state.get("syncKey")
            and profile.get("ankiBuilderAccountBindingVersion") == 1
        ):
            return "preserved"
    profile["syncKey"] = state.get("syncKey")
    profile["syncUser"] = state.get("syncUser")
    profile["hostNum"] = int(state.get("hostNum") or 0)
    profile["syncMedia"] = bool(state.get("syncMedia", True))
    profile["currentSyncUrl"] = state.get("currentSyncUrl")
    profile["customSyncUrl"] = state.get("customSyncUrl")
    if identity_bound:
        profile["ankiBuilderAccountBindingVersion"] = 1
    profile["autoSync"] = False
    profile["autoSyncMediaMinutes"] = 0
    window.pm.save()
    return "refreshed" if refreshing else "applied"


def _export_sync_state(window):
    profile = window.pm.profile or {}
    if not profile.get("syncKey"):
        raise Exception("sync: auth not configured")
    return {
        **(
            {"ankiBuilderAccountBindingVersion": 1}
            if profile.get("ankiBuilderAccountBindingVersion") == 1 else {}
        ),
        "syncKey": profile.get("syncKey"),
        "syncUser": profile.get("syncUser"),
        "hostNum": int(profile.get("hostNum") or 0),
        "syncMedia": bool(profile.get("syncMedia", True)),
        "currentSyncUrl": profile.get("currentSyncUrl"),
        "customSyncUrl": profile.get("customSyncUrl"),
    }


def _current_sync_job(window):
    return getattr(window, "_anki_builder_sync_job", None)


def _clean_job_id(job_id):
    if not isinstance(job_id, str) or not job_id.strip():
        raise Exception("jobId is required")
    return job_id.strip()


def _job_snapshot(job):
    return {
        "job_id": job["job_id"],
        "operation": job["operation"],
        "phase": job["phase"],
        "terminal": job["terminal"],
        "result": job["result"],
        "error": job["error"],
    }


def _new_sync_job(window, job_id, operation, media_syncing):
    cleaned_job_id = _clean_job_id(job_id)
    current = _current_sync_job(window)
    if current is not None and current["job_id"] == cleaned_job_id:
        if current["operation"] != operation:
            raise Exception("jobId is already assigned to a different sync operation")
        return current, False
    _assert_accepting_work(window)
    if current is not None and not current["terminal"]:
        raise Exception(
            f"sync job is already active: {current['job_id']}"
        )

    job = {
        "job_id": cleaned_job_id,
        "operation": operation,
        "phase": "collection",
        "terminal": False,
        "result": None,
        "error": None,
        "abort_requested": False,
        "auth": _sync_auth(window),
        "media_syncing": bool(media_syncing),
        "collection": window.col,
        "sync_output": None,
        "pending_result": None,
    }
    window._anki_builder_sync_job = job
    return job, True


def _complete_job(window, job, result):
    if _current_sync_job(window) is not job:
        return
    try:
        window.reset()
    except Exception as error:
        code = _collection_failure_code(job)
        _fail_job(window, job, code, error)
        return
    job["phase"] = "complete"
    job["terminal"] = True
    job["result"] = result
    job["error"] = None


def _fail_job(window, job, code, error):
    if _current_sync_job(window) is not job:
        return
    message = str(error).strip() or error.__class__.__name__
    job["phase"] = "failed"
    job["terminal"] = True
    job["result"] = None
    job["error"] = {"code": code, "message": message}


def _cancel_job(window, job):
    if _current_sync_job(window) is not job:
        return
    job["phase"] = "cancelled"
    job["terminal"] = True
    job["result"] = None
    job["error"] = {
        "code": "cancelled",
        "message": "sync job was cancelled",
    }


def _accepted_sync_requirements(sync_output):
    return {
        getattr(sync_output, "NO_CHANGES", 0),
        getattr(sync_output, "NORMAL_SYNC", 1),
    }


def _collection_failure_code(job):
    if job["operation"] in {
        "full_download",
        "server_download_collection",
    }:
        return "full_download_failed"
    return "collection_sync_failed"


def _collection_sync_work(job):
    collection = job["collection"]
    out = collection.sync_collection(job["auth"], job["media_syncing"])
    info = _object_info(out)
    server_usn = _field_value(
        out,
        "server_usn",
        "serverUsn",
        "server_media_usn",
        "serverMediaUsn",
    )
    required = _field_value(out, "required")
    if (
        job["operation"] == "full_download"
        and required not in _accepted_sync_requirements(out)
        and server_usn is None
    ):
        status = collection.sync_status(job["auth"])
        info["sync_status"] = _object_info(status)
        server_usn = _field_value(
            status,
            "server_usn",
            "serverUsn",
            "server_media_usn",
            "serverMediaUsn",
        )
    return out, info, server_usn


def _schedule_collection_sync(window, job):
    try:
        window.taskman.run_in_background(
            lambda: _collection_sync_work(job),
            lambda future: _collection_sync_finished(window, job, future),
            uses_collection=True,
        )
    except Exception as error:
        _fail_job(window, job, "collection_sync_failed", error)


def _collection_sync_finished(window, job, future):
    if _current_sync_job(window) is not job or job["terminal"]:
        return
    try:
        out, info, server_usn = future.result()
        window.col._load_scheduler()
        window.pm.set_host_number(out.host_number)
        if out.new_endpoint:
            window.pm.set_current_sync_url(out.new_endpoint)
    except BaseException as error:
        if job["abort_requested"]:
            _cancel_job(window, job)
        else:
            _fail_job(window, job, "collection_sync_failed", error)
        return

    job["sync_output"] = info
    if job["abort_requested"]:
        if job["media_syncing"]:
            _schedule_media_monitor(window, job)
        else:
            _cancel_job(window, job)
        return

    if _field_value(out, "required") in _accepted_sync_requirements(out):
        _finish_collection_phase(window, job, mode="normal")
        return
    if job["operation"] != "full_download":
        _fail_job(
            window,
            job,
            "full_sync_required",
            Exception(
                "ordinary collection sync requires operator-approved "
                f"server-authoritative recovery: {info!r}"
            ),
        )
        return
    if job["operation"] == "full_download" and server_usn is None:
        _fail_job(
            window,
            job,
            "full_download_failed",
            Exception(
                f"full download required but server_usn is unavailable: {info!r}"
            ),
        )
        return
    _schedule_full_sync(window, job, server_usn)


def _finish_collection_phase(window, job, *, mode):
    result = {"mode": mode, "sync_output": job["sync_output"]}
    if job["media_syncing"]:
        job["pending_result"] = result
        _schedule_media_monitor(window, job)
    else:
        _complete_job(window, job, result)


def _full_sync_work(job, server_usn):
    collection = job["collection"]
    collection.close_for_full_sync()
    if job["operation"] == "server_download_collection":
        with _DownloadOnlyCollectionProxy(job["auth"]) as proxy:
            collection.full_upload_or_download(
                auth=proxy.auth,
                server_usn=None,
                upload=False,
            )
            return proxy.completion_evidence()
    collection.full_upload_or_download(
        auth=job["auth"],
        server_usn=server_usn if job["media_syncing"] else None,
        upload=False,
    )
    return None


def _schedule_full_sync(window, job, server_usn):
    job["phase"] = "full_download"
    try:
        window.taskman.run_in_background(
            lambda: _full_sync_work(job, server_usn),
            lambda future: _full_sync_finished(window, job, future),
            uses_collection=True,
        )
    except Exception as error:
        _fail_job(window, job, _collection_failure_code(job), error)


def _full_sync_finished(window, job, future):
    if _current_sync_job(window) is not job or job["terminal"]:
        return
    try:
        window.reopen(after_full_sync=True)
    except Exception as error:
        _fail_job(window, job, _collection_failure_code(job), error)
        return
    try:
        transport_evidence = future.result()
    except BaseException as error:
        if job["abort_requested"]:
            window.reset()
            _cancel_job(window, job)
        else:
            window.reset()
            _fail_job(window, job, _collection_failure_code(job), error)
        return

    if job["operation"] == "server_download_collection":
        if not isinstance(transport_evidence, dict):
            window.reset()
            _fail_job(
                window,
                job,
                "full_download_failed",
                Exception(
                    "download-only collection recovery returned no transport evidence"
                ),
            )
            return
        job["sync_output"].update(transport_evidence)
    elif transport_evidence is not None:
        window.reset()
        _fail_job(
            window,
            job,
            _collection_failure_code(job),
            Exception("ordinary full download returned recovery transport evidence"),
        )
        return

    if job["abort_requested"]:
        job["collection"] = window.col
        if job["media_syncing"]:
            _schedule_media_monitor(window, job)
        else:
            window.reset()
            _cancel_job(window, job)
        return
    job["collection"] = window.col
    _finish_collection_phase(window, job, mode=job["operation"])


def _abort_media_sync(collection):
    collection.set_wants_abort()
    collection.abort_media_sync()


def _abort_and_wait_for_media_sync(collection):
    _abort_media_sync(collection)
    deadline = time.monotonic() + _MEDIA_SYNC_ABORT_TIMEOUT_SECONDS
    while True:
        try:
            status = collection.media_sync_status()
        except Exception:
            return
        if not bool(_field_value(status, "active")):
            return
        if time.monotonic() >= deadline:
            raise _MediaAbortUnconfirmed("media sync remained active after its abort deadline")
        time.sleep(_MEDIA_SYNC_POLL_SECONDS)


def _wait_for_media_sync(collection, timeout_seconds=None):
    if timeout_seconds is None:
        timeout_seconds = _MEDIA_SYNC_TIMEOUT_SECONDS
    deadline = time.monotonic() + timeout_seconds
    while True:
        status = collection.media_sync_status()
        if not bool(_field_value(status, "active")):
            return status
        if time.monotonic() >= deadline:
            _abort_and_wait_for_media_sync(collection)
            raise Exception(
                "media sync did not finish within "
                f"{timeout_seconds:g} seconds"
            )
        time.sleep(_MEDIA_SYNC_POLL_SECONDS)


def _schedule_media_monitor(window, job):
    job["phase"] = "aborting" if job["abort_requested"] else "media"
    job["collection"] = window.col
    try:
        window.taskman.run_in_background(
            lambda: _wait_for_media_sync(job["collection"]),
            lambda future: _media_monitor_finished(window, job, future),
            uses_collection=False,
        )
    except Exception as error:
        _fail_job(window, job, "media_sync_failed", error)


def _media_monitor_finished(window, job, future):
    if _current_sync_job(window) is not job or job["terminal"]:
        return
    try:
        future.result()
    except _MediaAbortUnconfirmed:
        # An abort request is not proof that the backend has stopped. Leave a
        # nonterminal snapshot for the gateway's abort deadline and quarantine.
        job["abort_requested"] = True
        job["phase"] = "aborting"
        return
    except BaseException as error:
        if job["abort_requested"]:
            _cancel_job(window, job)
        else:
            _fail_job(window, job, "media_sync_failed", error)
        return
    if job["abort_requested"]:
        _cancel_job(window, job)
    else:
        _complete_job(window, job, job["pending_result"])


def _start_sync_job(window, job_id, operation, media_syncing):
    job, created = _new_sync_job(
        window,
        job_id,
        operation,
        media_syncing,
    )
    if created:
        _schedule_collection_sync(window, job)
    return _job_snapshot(job)


def _media_sync_work(job):
    # A deadline can arrive while the worker is still queued on the GUI thread.
    if job["abort_requested"]:
        return
    collection = job["collection"]
    collection.sync_media(job["auth"])
    if job["abort_requested"]:
        _abort_and_wait_for_media_sync(collection)
        return
    return _wait_for_media_sync(collection)


def _start_media_sync_job(window, job_id):
    job, created = _new_sync_job(window, job_id, "media", True)
    if created:
        job["phase"] = "media"
        job["pending_result"] = {"mode": "media", "sync_output": {}}
        try:
            window.taskman.run_in_background(
                lambda: _media_sync_work(job),
                lambda future: _media_monitor_finished(window, job, future),
                uses_collection=False,
            )
        except Exception as error:
            _fail_job(window, job, "media_sync_failed", error)
    return _job_snapshot(job)


def _start_server_download_collection_job(window, job_id):
    job, created = _new_sync_job(
        window,
        job_id,
        "server_download_collection",
        False,
    )
    if created:
        try:
            _validated_media_sync_endpoint(job["auth"])
        except Exception as error:
            _fail_job(window, job, "full_download_failed", error)
            return _job_snapshot(job)
        job["phase"] = "full_download"
        job["sync_output"] = {
            "full_download_completed": True,
            "ordinary_sync": False,
            "upload": False,
        }
        _schedule_full_sync(window, job, None)
    return _job_snapshot(job)


def _reset_local_media_for_server_download(collection):
    collection_path = collection.path
    media_path, media_db_path = media_paths_from_col_path(collection_path)
    collection.close()
    try:
        _remove_sqlite_database(media_db_path)
        try:
            shutil.rmtree(media_path)
        except FileNotFoundError:
            pass
    finally:
        collection.reopen()
    if os.listdir(media_path):
        raise Exception(
            "recovery media directory changed after its download-only reset"
        )
    if any(os.path.lexists(f"{media_db_path}{suffix}") for suffix in ("", "-wal", "-shm")):
        raise Exception(
            "recovery media database changed after its download-only reset"
        )
    return {
        "local_media_reset": True,
        "local_media_empty": True,
        "media_database_removed": True,
        "network_accessed": False,
    }


def _terminal_media_status_evidence(status):
    if bool(_field_value(status, "active")):
        raise Exception("media sync status remained active at completion")
    progress = _field_value(status, "progress")
    if progress is None:
        raise Exception("media sync completed without terminal progress evidence")
    evidence = {}
    for field in ("checked", "added", "removed"):
        value = _field_value(progress, field)
        if not isinstance(value, str) or len(value) > 512:
            raise Exception("media sync returned invalid terminal progress evidence")
        evidence[field] = value
    return evidence


def _pending_media_upload_count(collection):
    _media_path, media_db_path = media_paths_from_col_path(collection.path)
    absolute_path = os.path.abspath(os.fspath(media_db_path))
    database_uri = f"file:{quote(absolute_path, safe='/')}?mode=ro"
    connection = sqlite3.connect(database_uri, uri=True, timeout=5)
    try:
        connection.execute("PRAGMA query_only = ON")
        columns = [
            str(row[1])
            for row in connection.execute("PRAGMA table_info(media)").fetchall()
        ]
        if columns != ["fname", "csum", "mtime", "dirty"]:
            raise Exception("media database schema does not match pinned Anki")
        integrity = connection.execute("PRAGMA quick_check").fetchone()
        if integrity != ("ok",):
            raise Exception("media database quick check failed")
        row = connection.execute(
            "SELECT count(*) FROM media WHERE dirty != 0"
        ).fetchone()
        if row is None or type(row[0]) is not int or row[0] < 0:
            raise Exception("media database returned an invalid pending upload count")
        return row[0]
    finally:
        connection.close()


def _server_download_media_work(job):
    if job["abort_requested"]:
        return
    collection = job["collection"]
    if job["reset_local_media"]:
        raise Exception(
            "media reset must be checkpointed before server download starts"
        )
    with _DownloadOnlyMediaProxy(job["auth"]) as proxy:
        collection.sync_media(proxy.auth)
        try:
            status = _wait_for_media_sync(
                collection,
                timeout_seconds=_SERVER_DOWNLOAD_MEDIA_SYNC_TIMEOUT_SECONDS,
            )
        except BaseException:
            proxy.raise_if_upload_was_attempted()
            raise
        transport_evidence = proxy.completion_evidence()
    pending_upload_count = _pending_media_upload_count(collection)
    if pending_upload_count:
        raise Exception("download-only media recovery ended with pending local uploads")
    return {
        **transport_evidence,
        "local_pending_upload_count": pending_upload_count,
        "terminal_media_progress": _terminal_media_status_evidence(status),
    }


def _schedule_server_download_media(window, job):
    job["phase"] = "media"
    job["collection"] = window.col
    try:
        window.taskman.run_in_background(
            lambda: _server_download_media_work(job),
            lambda future: _server_download_media_finished(window, job, future),
            uses_collection=True,
        )
    except Exception as error:
        _fail_job(window, job, "media_sync_failed", error)


def _server_download_media_finished(window, job, future):
    if _current_sync_job(window) is not job or job["terminal"]:
        return
    try:
        evidence = future.result()
    except BaseException as error:
        if job["abort_requested"]:
            _cancel_job(window, job)
        else:
            _fail_job(window, job, "media_sync_failed", error)
        return
    if job["abort_requested"]:
        _cancel_job(window, job)
        return
    if not isinstance(evidence, dict):
        _fail_job(
            window,
            job,
            "media_sync_failed",
            Exception("download-only media recovery returned no completion evidence"),
        )
        return
    job["pending_result"]["sync_output"].update(evidence)
    _complete_job(window, job, job["pending_result"])


def _start_server_download_media_job(window, job_id, reset_local_media):
    if type(reset_local_media) is not bool:
        raise Exception("resetLocalMedia must be a boolean")
    if reset_local_media:
        raise Exception(
            "resetLocalMedia must be false after the reset checkpoint"
        )
    job, created = _new_sync_job(
        window,
        job_id,
        "server_download_media",
        True,
    )
    if created:
        job["reset_local_media"] = reset_local_media
        job["pending_result"] = {
            "mode": "server_download_media",
            "sync_output": {
                "local_media_reset": reset_local_media,
                "local_media_empty_before_sync": reset_local_media,
                "media_download_completed": True,
                "ordinary_sync": False,
                "upload": False,
            },
        }
        _schedule_server_download_media(window, job)
    elif job.get("reset_local_media") is not reset_local_media:
        raise Exception("sync job resetLocalMedia does not match")
    return _job_snapshot(job)


def _switch_profile(window, profile_name):
    _assert_accepting_work(window)
    cleaned = str(profile_name or "").strip()
    if not cleaned:
        raise Exception("profileName is required")
    _assert_profile_switch_ready(window)
    if window.pm.name == cleaned and getattr(window, "col", None):
        _disable_automatic_sync(window)
        return cleaned
    _disable_automatic_sync(window)
    if getattr(window, "col", None):
        window.col.close()
        window.col = None
    if window.pm.profile is not None and window.pm.name is not None:
        window.pm.save()
    if cleaned not in window.pm.profiles():
        window.pm.create(cleaned)
    window.pm.load(cleaned)
    _disable_automatic_sync(window)
    if not window.loadCollection():
        raise Exception(f"could not load Anki profile: {cleaned}")
    window.reset()
    return cleaned


def _profile_names(window):
    return sorted(str(name) for name in window.pm.profiles())


def _switch_existing_profile(window, profile_name):
    cleaned = str(profile_name or "").strip()
    if not cleaned:
        raise Exception("profileName is required")
    if cleaned not in window.pm.profiles():
        raise Exception(f"Anki profile not found: {cleaned}")
    return _switch_profile(window, cleaned)


def _remove_sqlite_database(path):
    for suffix in ("", "-wal", "-shm"):
        try:
            os.remove(f"{path}{suffix}")
        except FileNotFoundError:
            pass


@util.api()
def ankiBuilderStudyDeck(self, deckId, account, token=None, rating=None, media=None, checkRating=False):
    """Use the native scheduler while the gateway owns the profile lease."""
    from anki.scheduler.v3 import CardAnswer

    window = self.window()
    _assert_accepting_work(window)
    col = window.col
    if not col.decks.get(deckId, default=False):
        return {"state": "missing"}
    if col.decks.get_current_id() != deckId:
        col.decks.select(deckId)
    queue = col.sched.get_queued_cards(fetch_limit=1)
    counts = {"new": queue.new_count, "learning": queue.learning_count, "review": queue.review_count}
    if not queue.cards:
        if token is not None or rating is not None:
            return {"state": "changed"}
        return {"state": "ready", "finished": True, "counts": counts}

    queued = queue.cards[0]
    card = col.get_card(queued.card.id)
    output = card.render_output()
    face_hash = hashlib.sha256(json.dumps([output.question_text, output.answer_text]).encode()).digest()
    identity = (window.pm.name, account, deckId, card.id, card.reps, card.mod, card.due, face_hash)
    # Profiles may unload between clicks. Retain no Card or Collection object.
    pending = getattr(window, "_anki_builder_study", {})
    window._anki_builder_study = pending
    item = pending.get(account)
    if token is None and rating is None and media is None:
        if len(pending) >= 256 and account not in pending:
            del pending[next(iter(pending))]
        token = secrets.token_urlsafe(24)
        item = pending[account] = {"token": token, "identity": identity,
                                   "started": time.time(), "revealed": False}
    elif (not item or item["identity"] != identity or item["token"] != token
          or time.time() - item["started"] > 3600):
        return {"state": "changed"}
    elif media is not None:
        if rating is not None or not media or any(c in media for c in ("/", chr(92), ":", chr(0))):
            return {"state": "missing"}
        html = output.question_text
        tags = list(output.question_av_tags)
        if item["revealed"]:
            html += output.answer_text
            tags.extend(output.answer_av_tags)
        allowed = col.media.files_in_str(card.note().mid, html)
        allowed.extend(getattr(tag, "filename", None) for tag in tags)
        path = os.path.join(col.media.dir(), media)
        if media not in allowed or os.path.islink(path) or not os.path.isfile(path):
            return {"state": "missing"}
        with open(path, "rb") as source:
            data = source.read(8 * 1024 * 1024 + 1)
        if len(data) > 8 * 1024 * 1024:
            return {"state": "missing"}
        return {"state": "ready", "data": base64.b64encode(data).decode("ascii")}
    elif rating is None:
        item["revealed"] = True
    elif item["revealed"] and type(rating) is int and 1 <= rating <= 4:
        if checkRating:
            return {"state": "ready", "can_rate": True}
        card.timer_started = item["started"]
        answer = col.sched.build_answer(card=card, states=queued.states,
                                        rating=(CardAnswer.AGAIN, CardAnswer.HARD,
                                                CardAnswer.GOOD, CardAnswer.EASY)[rating - 1])
        del pending[account]
        col.sched.answer_card(answer)
        return {"state": "ready", "saved": True}
    else:
        return {"state": "changed"}
    result = {"state": "ready", "finished": False, "counts": counts, "token": token,
              "front": output.question_and_style(), "revealed": item["revealed"],
              "audio": {"q": [getattr(tag, "filename", None) for tag in output.question_av_tags]}}
    if item["revealed"]:
        result.update(back=output.answer_and_style(), intervals=list(col.sched.describe_next_states(queued.states)))
        result["audio"]["a"] = [getattr(tag, "filename", None) for tag in output.answer_av_tags]
    return result


@util.api()
def ankiBuilderExportSyncState(self):
    return _export_sync_state(self.window())


@util.api()
def ankiBuilderBeginDrain(self):
    return _begin_drain(self.window())


@util.api()
def ankiBuilderLoadUserProfile(self, profileName, syncState=None):
    window = self.window()
    state = _state_from_params(syncState) if syncState is not None else None
    loaded = _switch_profile(window, profileName)
    sync_state_result = (
        _apply_sync_state_to_current_profile_if_missing(window, state)
        if state is not None
        else "not_provided"
    )
    return {"profile": loaded, "sync_state": sync_state_result}


@util.api()
def ankiBuilderListProfiles(self):
    window = self.window()
    return {
        "current_profile": str(window.pm.name or ""),
        "profiles": _profile_names(window),
    }


@util.api()
def ankiBuilderProfileSwitchStatus(self):
    return _profile_switch_status(self.window())


@util.api()
def ankiBuilderLoadExistingProfile(self, profileName, syncState=None):
    window = self.window()
    state = _state_from_params(syncState) if syncState is not None else None
    loaded = _switch_existing_profile(window, profileName)
    sync_state_result = (
        _apply_sync_state_to_current_profile_if_missing(window, state)
        if state is not None
        else "not_provided"
    )
    return {"profile": loaded, "sync_state": sync_state_result}


@util.api()
def ankiBuilderUnloadToIdle(self, profileName):
    window = self.window()
    loaded = _switch_profile(window, profileName)
    return {"profile": loaded}


@util.api()
def ankiBuilderResetRegistration(self):
    window = self.window()
    _assert_accepting_work(window)
    _assert_profile_switch_ready(window)
    _disable_automatic_sync(window)
    window.pm.clear_sync_auth()
    window.pm.save()
    if getattr(window, "col", None):
        window.col.close()
        window.col = None
    collection_path = window.pm.collectionPath()
    media_path, media_db_path = media_paths_from_col_path(collection_path)
    _remove_sqlite_database(collection_path)
    _remove_sqlite_database(media_db_path)
    try:
        shutil.rmtree(media_path)
    except FileNotFoundError:
        pass
    if not window.loadCollection():
        raise Exception("could not reload registration collection")
    window.reset()
    return {"reset": True}


def _assert_note_identity(
    collection,
    note_id,
    expected_model,
    note_key_field,
    expected_note_key,
    *,
    phase,
):
    note = collection.get_note(note_id)
    note_type = note.note_type()
    model_name = (
        str(note_type.get("name") or "")
        if isinstance(note_type, dict)
        else ""
    )
    if model_name != expected_model:
        raise Exception(f"note model changed {phase} card recreation")
    if note_key_field not in note.keys():
        raise Exception(f"note key field is missing {phase} card recreation")
    if str(note[note_key_field]).strip() != expected_note_key:
        raise Exception(f"note identity changed {phase} card recreation")


@util.api()
def ankiBuilderSetNewCardDueValues(self, updates):
    """Persist one validated due-only batch on the current profile, synchronously."""

    window = self.window()
    _assert_accepting_work(window)
    _assert_profile_switch_ready(window)
    if not isinstance(updates, list) or len(updates) > 500:
        raise Exception("due updates must be a list of at most 500 entries")
    collection = window.col
    if collection is None:
        raise Exception("collection is not available")
    cards = []
    seen = set()
    for update in updates:
        if not isinstance(update, dict) or set(update) != {"card", "due"}:
            raise Exception("each due update requires only card and due")
        card_id, due = update["card"], update["due"]
        if type(card_id) is not int or not 0 < card_id < 2**63 or card_id in seen:
            raise Exception("due updates require unique positive card IDs")
        if type(due) is not int or not -(2**31) <= due < 2**31:
            raise Exception("due must be a signed 32-bit integer")
        seen.add(card_id)
        card = collection.get_card(card_id)
        if card.queue != 0 or card.type != 0 or card.reps != 0 or card.odid != 0:
            raise Exception("due updates require unstudied, unfiltered new cards")
        cards.append(card)
    # Validate all cards before changing even the in-memory card objects. The
    # native bulk API owns its transaction, modification metadata and undo.
    for card, update in zip(cards, updates, strict=False):
        card.due = update["due"]
    if cards:
        collection.update_cards(cards)
    return {"updated_count": len(cards)}


@util.api()
def ankiBuilderEnsureNoteCards(
    self,
    noteId,
    expectedModelName,
    noteKeyField,
    expectedNoteKey,
):
    """Idempotently generate cards for one exact, already-existing note."""

    window = self.window()
    _assert_accepting_work(window)
    if type(noteId) is not int or noteId <= 0:
        raise Exception("noteId must be a positive integer")
    expected_model = str(expectedModelName or "").strip()
    note_key_field = str(noteKeyField or "").strip()
    expected_note_key = str(expectedNoteKey or "").strip()
    if not expected_model or not note_key_field or not expected_note_key:
        raise Exception("expected note identity is required")

    collection = window.col
    _assert_note_identity(
        collection,
        noteId,
        expected_model,
        note_key_field,
        expected_note_key,
        phase="before",
    )

    card_ids = list(collection.card_ids_of_note(noteId))
    created = not card_ids
    if created:
        collection.after_note_updates(
            [noteId],
            mark_modified=False,
            generate_cards=True,
        )
        collection.autosave()
        _assert_note_identity(
            collection,
            noteId,
            expected_model,
            note_key_field,
            expected_note_key,
            phase="after",
        )
        card_ids = list(collection.card_ids_of_note(noteId))
    if not card_ids:
        raise Exception("Anki did not generate a card for the existing note")
    return {
        "note_id": noteId,
        "card_ids": card_ids,
        "created": created,
    }


gui_hooks.profile_did_open.append(
    _disable_automatic_sync_for_open_profile
)


@util.api()
def ankiBuilderSyncStart(self, jobId, syncMedia):
    window = self.window()
    if not isinstance(syncMedia, bool):
        raise Exception("syncMedia must be a boolean")
    operation = "collection_and_media" if syncMedia else "collection"
    return _start_sync_job(window, jobId, operation, syncMedia)


@util.api()
def ankiBuilderMediaSyncStart(self, jobId):
    return _start_media_sync_job(self.window(), jobId)


@util.api()
def ankiBuilderSyncInfo(self):
    window = self.window()
    auth = _sync_auth(window)
    out = window.col.sync_status(auth)
    return _object_info(out)


@util.api()
def ankiBuilderSyncCurrent(self):
    job = _current_sync_job(self.window())
    return _job_snapshot(job) if job is not None else None


@util.api()
def ankiBuilderFullDownloadStart(self, jobId):
    window = self.window()
    return _start_sync_job(
        window,
        jobId,
        "full_download",
        False,
    )


@util.api()
def ankiBuilderServerDownloadCollectionStart(self, jobId):
    return _start_server_download_collection_job(self.window(), jobId)


@util.api()
def ankiBuilderServerDownloadMediaReset(self):
    window = self.window()
    _assert_accepting_work(window)
    _assert_profile_switch_ready(window)
    _sync_auth(window)
    return _reset_local_media_for_server_download(window.col)


@util.api()
def ankiBuilderServerDownloadMediaStart(self, jobId, resetLocalMedia):
    return _start_server_download_media_job(
        self.window(),
        jobId,
        resetLocalMedia,
    )


@util.api()
def ankiBuilderSyncStatus(self, jobId):
    window = self.window()
    job = _current_sync_job(window)
    cleaned_job_id = _clean_job_id(jobId)
    if job is None or job["job_id"] != cleaned_job_id:
        raise Exception(f"sync job not found: {cleaned_job_id}")
    return _job_snapshot(job)


@util.api()
def ankiBuilderSyncAbort(self, jobId):
    window = self.window()
    job = _current_sync_job(window)
    cleaned_job_id = _clean_job_id(jobId)
    if job is None or job["job_id"] != cleaned_job_id:
        raise Exception(f"sync job not found: {cleaned_job_id}")
    if job["terminal"] or job["phase"] == "aborting":
        return _job_snapshot(job)

    phase = job["phase"]
    collection = job["collection"]
    if phase == "media":
        _abort_media_sync(collection)
    elif phase in {"collection", "full_download"}:
        collection.abort_sync()
    else:
        raise Exception(f"sync job cannot be aborted in phase: {phase}")
    job["abort_requested"] = True
    job["phase"] = "aborting"
    return _job_snapshot(job)


AnkiConnect.ankiBuilderStudyDeck = ankiBuilderStudyDeck
AnkiConnect.ankiBuilderExportSyncState = ankiBuilderExportSyncState
AnkiConnect.ankiBuilderBeginDrain = ankiBuilderBeginDrain
AnkiConnect.ankiBuilderLoadUserProfile = ankiBuilderLoadUserProfile
AnkiConnect.ankiBuilderListProfiles = ankiBuilderListProfiles
AnkiConnect.ankiBuilderProfileSwitchStatus = ankiBuilderProfileSwitchStatus
AnkiConnect.ankiBuilderLoadExistingProfile = ankiBuilderLoadExistingProfile
AnkiConnect.ankiBuilderUnloadToIdle = ankiBuilderUnloadToIdle
AnkiConnect.ankiBuilderResetRegistration = ankiBuilderResetRegistration
AnkiConnect.ankiBuilderEnsureNoteCards = ankiBuilderEnsureNoteCards
AnkiConnect.ankiBuilderSetNewCardDueValues = ankiBuilderSetNewCardDueValues
AnkiConnect.ankiBuilderSyncStart = ankiBuilderSyncStart
AnkiConnect.ankiBuilderMediaSyncStart = ankiBuilderMediaSyncStart
AnkiConnect.ankiBuilderSyncInfo = ankiBuilderSyncInfo
AnkiConnect.ankiBuilderSyncCurrent = ankiBuilderSyncCurrent
AnkiConnect.ankiBuilderFullDownloadStart = ankiBuilderFullDownloadStart
AnkiConnect.ankiBuilderServerDownloadCollectionStart = (
    ankiBuilderServerDownloadCollectionStart
)
AnkiConnect.ankiBuilderServerDownloadMediaReset = ankiBuilderServerDownloadMediaReset
AnkiConnect.ankiBuilderServerDownloadMediaStart = ankiBuilderServerDownloadMediaStart
AnkiConnect.ankiBuilderSyncStatus = ankiBuilderSyncStatus
AnkiConnect.ankiBuilderSyncAbort = ankiBuilderSyncAbort
