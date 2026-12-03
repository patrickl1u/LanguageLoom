"""Browse and study linked decks through the account web adapter."""

from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException

from anki_builder_app.interfaces.activity_study import LinkedReviewInput


class ConnectedDecksClient:
    def __init__(self, origin: str, client: httpx.AsyncClient) -> None:
        url = urlsplit(origin)
        if (not url.hostname or url.username is not None or url.password is not None
                or url.path not in ("", "/") or url.query or url.fragment
                or not (url.scheme == "https" or (
                    url.scheme == "http" and url.hostname.endswith(".svc.cluster.local")
                ))):
            raise ValueError("Connected decks require an HTTPS or internal Kubernetes service origin.")
        self.origin = origin.rstrip("/")
        self.client = client

    async def close(self) -> None:
        await self.client.aclose()

    async def read(self, token: str, *, deck_id: int | None = None, page: int = 1, access_only: bool = False) -> dict:
        path = f"/{deck_id}" if deck_id is not None else ""
        params = {"access_only": "true"} if access_only else {"page": str(page)} if deck_id is not None else None
        return await self._request(token, path, params=params)

    async def study(self, token: str, deck_id: int, review: LinkedReviewInput) -> dict:
        return await self._request(token, f"/{deck_id}/study", review=review)

    async def _request(
        self, token: str, path: str, *, params: dict[str, str] | None = None,
        review: LinkedReviewInput | None = None,
    ) -> dict:
        try:
            response = await self.client.request(
                "POST" if review is not None else "GET", self.origin + "/api/activity/connected-decks" + path,
                headers={"Authorization": f"Bearer {token}"}, params=params, follow_redirects=False,
                json=review.model_dump(exclude_none=True) if review is not None else None,
            )
            if response.status_code in (401, 403):
                raise HTTPException(401, "Reopen the Activity to refresh your Discord sign-in.")
            if response.status_code == 404 and path:
                raise HTTPException(404, "That deck is unavailable. Refresh your connected decks.")
            if response.status_code == 409:
                raise HTTPException(409, "The linked account or current card changed. Refresh the deck.")
            response.raise_for_status()
            payload = response.json()
            if isinstance(payload, dict) and payload.get("state") in ("ready", "setup_required"):
                return payload
        except (httpx.HTTPError, ValueError) as exc:
            raise HTTPException(503, "Connected Anki decks are temporarily unavailable. Try again shortly.") from exc
        raise HTTPException(503, "Connected Anki decks returned an invalid response.")
