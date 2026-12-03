"""Chinese display formatting helpers."""

from __future__ import annotations

from .text import is_cjk


def bold_term_in_example(example: str, trad: str, simp: str) -> str:
    """Bold the first visible traditional or simplified term in an example field."""
    for term in [trad, simp]:
        if term and term in example:
            return example.replace(term, f'<b><span style="color: #e8a0a0;">{term}</span></b>', 1)
    return example


class PinyinFormatter:
    """Format Chinese text as character-level pinyin annotations."""

    def __init__(self) -> None:
        import jieba
        from pypinyin import Style, lazy_pinyin

        self._jieba = jieba
        self._lazy_pinyin = lazy_pinyin
        self._style = Style.TONE

    def format(self, text: str) -> str:
        """Return Chinese text annotated with pinyin after each character."""
        output: list[str] = []
        for token in self._jieba.cut(text, cut_all=False):
            self._append_token(output, token)
        return "".join(output)

    def _append_token(self, output: list[str], token: str) -> None:
        token_buffer: list[str] = []
        for char in token:
            if is_cjk(char):
                token_buffer.append(char)
                continue
            self._flush_chinese_run(output, token_buffer)
            output.append(char)
        self._flush_chinese_run(output, token_buffer)

    def _flush_chinese_run(self, output: list[str], chinese_chars: list[str]) -> None:
        if not chinese_chars:
            return
        chinese_text = "".join(chinese_chars)
        pinyin_values = self._lazy_pinyin(
            chinese_text,
            style=self._style,
            errors="default",
        )
        for char, pinyin_value in zip(
            chinese_chars,
            pinyin_values,
            strict=False,
        ):
            output.append(f"{char} ({pinyin_value})\t")
        chinese_chars.clear()
