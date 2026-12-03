"""One Discord attachment listener per user and channel across edit panels."""


class ImageUploadSessions:
    """Event-loop-owned leases, released only by the admitting upload callback."""

    def __init__(self) -> None:
        self._claims: dict[tuple[int, int], object] = {}

    def claim(self, user_id: int, channel_id: int) -> object | None:
        key = (user_id, channel_id)
        if key in self._claims:
            return None
        token = object()
        self._claims[key] = token
        return token

    def release(self, user_id: int, channel_id: int, token: object) -> None:
        key = (user_id, channel_id)
        if self._claims.get(key) is token:
            del self._claims[key]
