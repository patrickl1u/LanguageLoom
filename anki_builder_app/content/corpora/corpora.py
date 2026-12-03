from __future__ import annotations

from pathlib import Path
from typing import Iterable

from .models import Example


class AlignedTextCorpus:
    def __init__(
        self,
        zh_path: str | Path,
        en_path: str | Path,
        *,
        name: str | None = None,
    ) -> None:
        self.zh_path = Path(zh_path)
        self.en_path = Path(en_path)
        self.name = name or self.zh_path.stem

    def iter_examples(self) -> Iterable[Example]:
        with (
            self.zh_path.open("r", encoding="utf-8") as zh_handle,
            self.en_path.open("r", encoding="utf-8") as en_handle,
        ):
            for line_num, (zh, en) in enumerate(
                zip(zh_handle, en_handle, strict=False),
                start=1,
            ):
                zh = zh.strip()
                en = en.strip()
                if zh and en:
                    yield Example(
                        zh=zh,
                        en=en,
                        source=self.name,
                        ref=f"{self.zh_path}:{line_num}",
                    )
