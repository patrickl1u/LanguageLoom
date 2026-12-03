from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class OpusMosesCorpusSpec:
    key: str
    display_name: str
    url: str
    zh_suffix: str = ""
    en_suffix: str = "en"
    priority: int = 50
    kind: str = "opus_moses"
    note: str = ""


CORPORA: dict[str, OpusMosesCorpusSpec] = {
    "mac": OpusMosesCorpusSpec(
        key="mac",
        # display_name="MAC literary Chinese-English corpus",
        display_name="MAC",
        url="https://github.com/bfsujason/mac/archive/refs/heads/main.zip",
        priority=100,
        kind="mac_tsv_zip",
        note="Direct download. Manually aligned chapters from six Chinese novels.",
    ),
    "bwb": OpusMosesCorpusSpec(
        key="bwb",
        # display_name="BWB Chinese web novel corpus",
        display_name="BWB",
        url="https://github.com/EleanorJiang/BlonDe/tree/main/BWB",
        priority=95,
        kind="bwb_local",
        note=(
            "Manual ingest only. The public repo documents BWB, but the archive does "
            "not include the actual annotation files."
        ),
    ),
    "guofeng": OpusMosesCorpusSpec(
        key="guofeng",
        # display_name="GuoFeng Webnovel Corpus zh-en",
        display_name="GuoFeng Webnovel",
        url="https://github.com/longyuewangdcu/GuoFeng-Webnovel",
        priority=92,
        kind="guofeng_local",
        note=(
            "Manual ingest only. Requires registration/download from the GuoFeng "
            "project; supports train.zh/train.en style files once local."
        ),
    ),
    "ted2020": OpusMosesCorpusSpec(
        key="ted2020",
        display_name="TED2020",
        url="https://object.pouta.csc.fi/OPUS-TED2020/v1/moses/en-zh_cn.txt.zip",
        zh_suffix="zh_cn",
        priority=70,
        note="Direct download. Clean spoken/expository fallback.",
    ),
    "globalvoices": OpusMosesCorpusSpec(
        key="globalvoices",
        display_name="GlobalVoices",
        url="https://object.pouta.csc.fi/OPUS-GlobalVoices/v2018q4/moses/en-zhs.txt.zip",
        zh_suffix="zhs",
        priority=60,
        note="Direct download. Written news/blog fallback for formal vocabulary.",
    ),
    "unpc": OpusMosesCorpusSpec(
        key="unpc",
        # display_name="UNPC United Nations Parallel Corpus en-zh",
        display_name="UNPC",
        url="https://object.pouta.csc.fi/OPUS-UNPC/v1.0/moses/en-zh.txt.zip",
        zh_suffix="zh",
        priority=35,
        note=(
            "Direct download. Very large formal/legal/diplomatic fallback; useful for "
            "institutional vocabulary, not literary prose."
        ),
    ),
}
