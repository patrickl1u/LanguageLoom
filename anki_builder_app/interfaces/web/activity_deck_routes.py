"""Browse and study existing Anki decks for a verified Discord Activity account."""

from collections.abc import Callable
from html.parser import HTMLParser
from typing import Annotated

import httpx
from fastapi import APIRouter, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse
from anki_builder_app.interfaces.activity_study import LinkedReviewInput

from anki_builder_app.anki_runtime import AnkiOperationAccessMode, AnkiOperationContext, AnkiProfileLoadMode
from anki_builder_app.anki_runtime.client import new_operation_id
from anki_builder_app.anki_runtime.ports import AnkiGatewaySyncClient
from anki_builder_app.anki_runtime.errors import AnkiRuntimeError
from anki_builder_app.external.calls import ExternalCallError
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER

from .account_operations import enqueue_account_sync
from .dependencies import WebRequestDependencies, web_dependencies

ACTIVITY_DECKS_PATH = "/api/activity/connected-decks"
PAGE_SIZE = 25
PREVIEW_LIMIT = 1200
PREVIEW_SECTIONS = 24


class _CardTextParser(HTMLParser):
    _HIDDEN = frozenset({"head", "script", "style", "template"})
    _BLOCKS = frozenset({"div", "p", "br", "hr", "li", "tr", "section", "h1", "h2", "h3", "h4", "h5", "h6"})

    def __init__(self) -> None:
        super().__init__()
        self.hidden: list[str] = []
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._HIDDEN or (self.hidden and tag == self.hidden[-1]):
            self.hidden.append(tag)
        elif not self.hidden and tag in self._BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
        elif tag in self._BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.parts.append(data.replace("\n", " "))


    def text(self) -> str:
        lines = (" ".join(line.split()) for line in "".join(self.parts).split("\n"))
        return "\n".join(line for line in lines if line)


class _CardBackParser(_CardTextParser):
    _READING = {"kana", "pinyin", "reading"}
    _SECTION_LABELS = {"Definition", "Example translation", "Character breakdown", "Usage notes", "Also written"}

    def __init__(self) -> None:
        super().__init__()
        self.sections: list[dict[str, str]] = []
        self.group: tuple[str, str] | None = None
        self.depth = 0

    def flush(self) -> None:
        body = self.text()
        self.parts.clear()
        if not body:
            return
        kind = self.group[1] if self.group else "text"
        label, _, rest = body.partition("\n")
        if kind == "section" and label in self._SECTION_LABELS and rest:
            self.sections.append({"kind": kind, "label": label, "text": rest})
        else:
            self.sections.append({"kind": kind, "text": body})

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if not self.hidden:
            attributes = dict(attrs)
            classes = set((attributes.get("class") or "").split())
            if tag == "hr" and attributes.get("id") == "answer":
                self.sections.clear()
                self.parts.clear()
                self.group = None
                self.depth = 0
                return
            if tag == "div" and "audio-row" in classes:
                self.hidden.append(tag)
                return
            if self.group:
                if tag == self.group[0]:
                    self.depth += 1
            elif tag in {"div", "p", "section"} and (classes & self._READING or "section" in classes):
                self.flush()
                self.group = (tag, "reading" if classes & self._READING else "section")
                self.depth = 1
        super().handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if not self.hidden and self.group and tag == self.group[0]:
            self.depth -= 1
            if not self.depth:
                self.flush()
                self.group = None
        super().handle_endtag(tag)


def _card_text(html: str) -> str:
    parser = _CardTextParser()
    parser.feed(html)
    parser.close()
    return parser.text()[:PREVIEW_LIMIT]


def _card_back_sections(html: str) -> list[dict[str, str]]:
    parser = _CardBackParser()
    parser.feed(html)
    parser.close()
    parser.flush()
    sections = []
    remaining = PREVIEW_LIMIT
    for section in parser.sections[:PREVIEW_SECTIONS]:
        remaining -= len(section.get("label", "")) + 1
        if remaining <= 0:
            break
        body = section["text"][:remaining]
        sections.append({**section, "text": body})
        remaining -= len(body)
    return sections


def discord_activity_owner(client: httpx.Client, application_id: str, authorization: str) -> str:
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not 1 <= len(token) <= 4096 or any(c.isspace() for c in token):
        raise HTTPException(401, "Sign in through Discord to open your connected decks.")
    try:
        response = client.get(
            "https://discord.com/api/v10/oauth2/@me",
            headers={"Authorization": f"Bearer {token}"},
        )
        if response.status_code in {401, 403}:
            raise HTTPException(401, "Your Discord session expired. Reopen the Activity.")
        response.raise_for_status()
        grant = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(503, "Discord verification is temporarily unavailable.") from exc

    if isinstance(grant, dict):
        app = grant.get("application")
        user = grant.get("user")
        scopes = grant.get("scopes")
        if (isinstance(app, dict) and app.get("id") == application_id
                and isinstance(scopes, list) and "identify" in scopes
                and isinstance(user, dict)):
            subject = user.get("id")
            if isinstance(subject, str) and subject.isascii() and subject.isdecimal() and 6 <= len(subject) <= 25:
                return subject
    raise HTTPException(403, "This Discord session cannot open connected decks.")


def connected_decks_router(verify_owner: Callable[[str], str]) -> APIRouter:
    router = APIRouter(prefix=ACTIVITY_DECKS_PATH)

    @router.get("")
    def list_decks(request: Request, access_only: bool = False) -> JSONResponse:
        owner = verify_owner(request.headers.get("authorization", ""))
        return _account_decks(web_dependencies(request), owner, access_only=access_only)

    @router.get("/{deck_id}")
    def browse_deck(
        request: Request,
        deck_id: Annotated[int, Path(gt=0, le=2**63 - 1)],
        page: Annotated[int, Query(ge=1, le=2**31 - 1)] = 1,
    ) -> JSONResponse:
        owner = verify_owner(request.headers.get("authorization", ""))
        return _account_decks(web_dependencies(request), owner, deck_id=deck_id, page=page)

    @router.post("/{deck_id}/study")
    def study_deck(
        request: Request, deck_id: Annotated[int, Path(gt=0, le=2**63 - 1)], review: LinkedReviewInput,
    ) -> JSONResponse:
        owner = verify_owner(request.headers.get("authorization", ""))
        if (review.rating is not None or review.media is not None) and not review.token:
            raise HTTPException(422, "Open a card first.")
        if review.rating is not None and review.media is not None:
            raise HTTPException(422, "Choose one review action.")
        return _account_decks(web_dependencies(request), owner, deck_id=deck_id, review=review)

    return router


def _account_decks(
    dependencies: WebRequestDependencies,
    subject: str,
    *,
    deck_id: int | None = None,
    page: int = 1,
    access_only: bool = False,
    review: LinkedReviewInput | None = None,
) -> JSONResponse:
    headers = {"Cache-Control": "no-store"}
    user = dependencies.identities.user_for_identity(DISCORD_IDENTITY_PROVIDER, subject)
    account = dependencies.accounts.account_for_user(user.id) if user and user.status == "active" else None
    if user is None or account is None or account.app_user_id != user.id or account.registration_status != "registered":
        return JSONResponse({"state": "setup_required"}, headers=headers)
    if access_only:
        return JSONResponse({"state": "ready"}, headers=headers)
    try:
        operation = AnkiOperationContext(
            operation_id=new_operation_id(),
            operation_name="activity_linked_study" if review else "activity_connected_decks",
            runtime_id=account.anki_runtime_id,
            profile_name=account.anki_profile_name,
            account_id=account.account_id,
            app_user_id=user.id,
            actor_user_id=int(subject),
            profile_id=None,
            profile_load_mode=AnkiProfileLoadMode.EXISTING_ONLY,
            access_mode=AnkiOperationAccessMode.NORMAL if review else AnkiOperationAccessMode.READ_ONLY,
            profile_sync_state=account.required_sync_state(),
        )
        with dependencies.anki_gateway_client_factory.open_session(operation) as client:
            if review is not None:
                if (dependencies.identities.user_for_identity(DISCORD_IDENTITY_PROVIDER, subject) != user
                        or dependencies.accounts.account_for_user(user.id) != account):
                    raise HTTPException(409, "Your linked Anki account changed. Refresh your decks.")
                params = {"deckId": deck_id, "account": account.account_id, **review.model_dump(exclude_none=True)}
                if review.rating is not None:
                    if client.invoke("ankiBuilderStudyDeck", {**params, "checkRating": True}) != {
                        "state": "ready", "can_rate": True,
                    }:
                        raise HTTPException(409, "The review changed. Open the current card again.")
                    # Queue before submitting the write, while the account's runtime
                    # is leased. A dropped response cannot strand a committed rating.
                    enqueue_account_sync(dependencies.sync_queue, dependencies.profiles, account)
                result = client.invoke("ankiBuilderStudyDeck", params)
                if isinstance(result, dict) and result.get("state") == "changed":
                    raise HTTPException(409, "The review changed. Open the current card again.")
                if isinstance(result, dict) and result.get("state") == "missing":
                    raise HTTPException(404, "That deck or card media is unavailable.")
                if not isinstance(result, dict) or result.get("state") != "ready":
                    raise ValueError("Invalid Anki review response.")
                payload = result
            else:
                payload = _browse(client, deck_id, page)
    except (AnkiRuntimeError, ExternalCallError, PermissionError, LookupError, ValueError) as exc:
        raise HTTPException(503, "Your connected Anki collection is temporarily unavailable.") from exc
    latest = dependencies.accounts.account_for_user(user.id)
    if (dependencies.identities.user_for_identity(DISCORD_IDENTITY_PROVIDER, subject) != user
            or latest is None or latest.registration_status != "registered"
            or (latest.account_id, latest.app_user_id, latest.anki_runtime_id, latest.anki_profile_name)
            != (account.account_id, user.id, account.anki_runtime_id, account.anki_profile_name)):
        raise HTTPException(409, "Your linked Anki account changed. Refresh your decks.")
    return JSONResponse(payload, headers=headers)


def _browse(client: AnkiGatewaySyncClient, deck_id: int | None, page: int) -> dict[str, object]:
    raw = client.invoke("deckNamesAndIds")
    if not isinstance(raw, dict):
        raise ValueError("Invalid Anki deck response.")
    names = {value: key for key, value in raw.items()
             if isinstance(key, str) and type(value) is int and value > 0}
    payload: dict[str, object]
    if deck_id is None:
        payload = {"state": "ready", "decks": [
            {"id": str(key), "name": name}
            for key, name in sorted(names.items(), key=lambda item: (item[1].casefold(), item[0]))
        ]}
    elif deck_id not in names:
        raise HTTPException(404, "That deck is unavailable in your connected collection.")
    else:
        ids = sorted(set(client.find_cards(f"did:{deck_id}")), reverse=True)
        start = (page - 1) * PAGE_SIZE
        page_ids = ids[start:start + PAGE_SIZE]
        card_rows = client.invoke("cardsInfo", {"cards": page_ids}) if page_ids else []
        if not isinstance(card_rows, list):
            raise ValueError("Invalid Anki card response.")
        allowed_ids = set(page_ids)
        cards = [
            {
                "front": _card_text(row["question"]),
                "back": _card_text(row["answer"]),
                "back_sections": _card_back_sections(row["answer"]),
            }
            for row in card_rows if isinstance(row, dict)
            and type(row.get("cardId")) is int and row["cardId"] in allowed_ids
            and row.get("deckName") == names[deck_id]
            and isinstance(row.get("question"), str) and isinstance(row.get("answer"), str)
        ]
        payload = {"state": "ready", "name": names[deck_id], "cards": cards,
                   "page": page, "previous": page > 1, "next": start + PAGE_SIZE < len(ids)}
    return payload
