"""Analyze a zhwiki XML dump before adding it to the local corpus index."""

from __future__ import annotations

import argparse
import bz2
import json
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable
from xml.etree.ElementTree import iterparse

from anki_builder_app.content.corpora.models import Example
from anki_builder_app.content.corpora.scoring import score_chinese_only_example


DEFAULT_DUMP_PATH = Path("zhwiki-latest-pages-articles.xml.bz2")
DEFAULT_EN_PLACEHOLDER = "Chinese Wikipedia article sentence."
SENTENCE_RE = re.compile(r"[^。！？!?]{8,160}[。！？!?]")
CJK_RE = re.compile(r"[\u3400-\u9fff]")
ASCII_RE = re.compile(r"[A-Za-z]")
URL_RE = re.compile(r"https?://|www\.", re.I)
TAG_RE = re.compile(r"<[^>]+>")
REF_RE = re.compile(r"<ref\b[^>/]*(?:/>|>.*?</ref>)", re.I | re.S)
LINK_WITH_LABEL_RE = re.compile(r"\[\[[^|\]]+\|([^\]]+)\]\]")
SIMPLE_LINK_RE = re.compile(r"\[\[([^\]]+)\]\]")
FILE_LINK_RE = re.compile(r"\[\[(?:File|Image|Category|文件|圖像|图像|分類|分类):[^\]]+\]\]", re.I)
TABLE_LINE_RE = re.compile(r"^\s*(?:\{\||\|\}|\|-|!|\|)")
TEMPLATE_START_RE = re.compile(r"\{\{")
BAD_ARTIFACT_RE = re.compile(r"[{}\[\]<>]|&[a-z]+;|\|{2,}|={2,}")
DISAMBIG_RE = re.compile(r"\{\{\s*(?:disambig|消歧义|消歧義|dab)", re.I)


@dataclass
class PageSample:
    title: str
    sentence: str
    chinese_only_scorer_pass: bool
    chinese_only_scorer_score: float | None


@dataclass
class AnalysisReport:
    dump_path: str
    dump_size_mb: float
    pages_seen: int = 0
    articles_seen: int = 0
    redirects_skipped: int = 0
    disambiguation_skipped: int = 0
    candidate_sentences: int = 0
    sentences_with_artifacts: int = 0
    sentences_chinese_only_scorer_pass: int = 0
    rejection_reasons: Counter[str] = field(default_factory=Counter)
    namespaces: Counter[str] = field(default_factory=Counter)
    samples: list[PageSample] = field(default_factory=list)
    term_hits: dict[str, int] = field(default_factory=dict)
    term_samples: dict[str, list[PageSample]] = field(default_factory=dict)


@dataclass(frozen=True)
class WikiPage:
    title: str
    namespace: str
    text: str
    is_redirect: bool


def main() -> int:
    """Analyze zhwiki dump sentence quality without modifying corpus indexes."""
    args = parse_args()
    dump_path = Path(args.dump)
    if not dump_path.exists():
        print(f"Dump not found: {dump_path}")
        return 1

    report = analyze_dump(
        dump_path,
        max_pages=args.max_pages,
        max_articles=args.max_articles,
        sample_size=args.samples,
        terms=args.term,
    )
    print_report(report)
    if args.output:
        write_json_report(report, Path(args.output))
    return 0


def parse_args() -> argparse.Namespace:
    """Return command-line arguments for the zhwiki analyzer."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dump", default=str(DEFAULT_DUMP_PATH), help="Path to zhwiki XML .bz2 dump.")
    parser.add_argument("--max-pages", type=int, default=10_000, help="Stop after this many XML pages.")
    parser.add_argument("--max-articles", type=int, default=1_000, help="Stop after this many namespace-0 articles.")
    parser.add_argument("--samples", type=int, default=20, help="Number of accepted sample sentences to print.")
    parser.add_argument("--term", action="append", default=[], help="Target term to sample from zhwiki.")
    parser.add_argument("--output", help="Optional JSON report path.")
    return parser.parse_args()


def analyze_dump(
    dump_path: Path,
    *,
    max_pages: int,
    max_articles: int,
    sample_size: int,
    terms: list[str],
) -> AnalysisReport:
    """Return quality statistics from a streaming zhwiki dump scan."""
    report = AnalysisReport(
        dump_path=str(dump_path),
        dump_size_mb=round(dump_path.stat().st_size / (1024 * 1024), 2),
        term_hits={term: 0 for term in terms},
        term_samples={term: [] for term in terms},
    )
    for page in iter_wiki_pages(dump_path):
        report.pages_seen += 1
        report.namespaces[page.namespace] += 1
        if report.pages_seen > max_pages:
            break
        if page.namespace != "0":
            continue
        if page.is_redirect:
            report.redirects_skipped += 1
            continue
        if is_disambiguation(page.title, page.text):
            report.disambiguation_skipped += 1
            continue

        report.articles_seen += 1
        analyze_page_sentences(page, report, sample_size, terms)
        if report.articles_seen >= max_articles:
            break
    return report


def iter_wiki_pages(dump_path: Path) -> Iterable[WikiPage]:
    """Yield lightweight page records from a compressed MediaWiki XML dump."""
    with bz2.open(dump_path, "rt", encoding="utf-8", errors="replace") as handle:
        context = iterparse(handle, events=("end",))
        for _event, element in context:
            if local_name(element.tag) != "page":
                continue
            yield parse_page(element)
            element.clear()


def parse_page(element) -> WikiPage:
    """Return title, namespace, text, and redirect status for one page element."""
    title = ""
    namespace = ""
    text = ""
    is_redirect = False
    for child in element:
        name = local_name(child.tag)
        if name == "title":
            title = child.text or ""
        elif name == "ns":
            namespace = child.text or ""
        elif name == "redirect":
            is_redirect = True
        elif name == "revision":
            text = revision_text(child)
    return WikiPage(title=title, namespace=namespace, text=text, is_redirect=is_redirect)


def revision_text(revision_element) -> str:
    """Return the raw wiki text inside a revision element."""
    for child in revision_element:
        if local_name(child.tag) == "text":
            return child.text or ""
    return ""


def local_name(tag: str) -> str:
    """Return the XML local name without a namespace prefix."""
    return tag.rsplit("}", 1)[-1]


def is_disambiguation(title: str, text: str) -> bool:
    """Return whether a page looks like a disambiguation page."""
    return "消歧" in title or bool(DISAMBIG_RE.search(text[:2_000]))


def analyze_page_sentences(
    page: WikiPage,
    report: AnalysisReport,
    sample_size: int,
    terms: list[str],
) -> None:
    """Update the report with sentence quality metrics from one article."""
    cleaned = clean_wiki_text(page.text)
    for sentence in extract_sentences(cleaned):
        report.candidate_sentences += 1
        rejection = reject_sentence(sentence)
        if rejection:
            report.rejection_reasons[rejection] += 1
            continue
        has_artifacts = bool(BAD_ARTIFACT_RE.search(sentence))
        if has_artifacts:
            report.sentences_with_artifacts += 1
        score = score_chinese_only_example(
            Example(
                zh=sentence,
                en=DEFAULT_EN_PLACEHOLDER,
                source="zhwiki",
                ref=page.title,
            ),
            sentence[:2],
        )
        if score:
            report.sentences_chinese_only_scorer_pass += 1
        add_sample(report, page.title, sentence, score.score if score else None, sample_size)
        add_term_samples(report, page.title, sentence, score.score if score else None, sample_size, terms)


def clean_wiki_text(text: str) -> str:
    """Return a rough plain-text version of MediaWiki markup for analysis."""
    text = REF_RE.sub("", text)
    text = FILE_LINK_RE.sub("", text)
    text = remove_templates(text)
    text = LINK_WITH_LABEL_RE.sub(r"\1", text)
    text = SIMPLE_LINK_RE.sub(r"\1", text)
    text = TAG_RE.sub("", text)
    return "\n".join(clean_wiki_line(line) for line in text.splitlines())


def remove_templates(text: str) -> str:
    """Remove common nested template blocks using a simple brace-depth scan."""
    output: list[str] = []
    index = 0
    depth = 0
    while index < len(text):
        pair = text[index : index + 2]
        if pair == "{{":
            depth += 1
            index += 2
            continue
        if pair == "}}" and depth:
            depth -= 1
            index += 2
            continue
        if depth == 0:
            output.append(text[index])
        index += 1
    return "".join(output)


def clean_wiki_line(line: str) -> str:
    """Return a line stripped of table/list markup that hurts sentence quality."""
    if TABLE_LINE_RE.match(line):
        return ""
    line = line.strip()
    if not line or TEMPLATE_START_RE.search(line):
        return ""
    return line.replace("'''", "").replace("''", "")


def extract_sentences(text: str) -> Iterable[str]:
    """Yield sentence-like Chinese spans from cleaned text."""
    normalized = " ".join(text.split())
    for match in SENTENCE_RE.finditer(normalized):
        yield normalize_sentence(match.group(0))


def normalize_sentence(sentence: str) -> str:
    """Return a compact sentence string with normalized whitespace."""
    return " ".join(sentence.split()).strip()


def reject_sentence(sentence: str) -> str | None:
    """Return a rejection reason, or None when a sentence looks usable."""
    cjk_count = len(CJK_RE.findall(sentence))
    if cjk_count < 8:
        return "too_few_chinese_chars"
    if cjk_count > 90:
        return "too_many_chinese_chars"
    if URL_RE.search(sentence):
        return "url"
    if BAD_ARTIFACT_RE.search(sentence):
        return "markup_artifact"
    if len(ASCII_RE.findall(sentence)) / max(cjk_count, 1) > 0.25:
        return "ascii_heavy"
    if sentence.count("，") > 8:
        return "clause_list"
    return None


def add_sample(
    report: AnalysisReport,
    title: str,
    sentence: str,
    score: float | None,
    sample_size: int,
) -> None:
    """Add a sample sentence until the requested sample size is reached."""
    if len(report.samples) >= sample_size:
        return
    report.samples.append(
        PageSample(
            title=title,
            sentence=sentence,
            chinese_only_scorer_pass=score is not None,
            chinese_only_scorer_score=score,
        )
    )


def add_term_samples(
    report: AnalysisReport,
    title: str,
    sentence: str,
    score: float | None,
    sample_size: int,
    terms: list[str],
) -> None:
    """Track target-term hits and store representative sentence samples."""
    for term in terms:
        if term not in sentence:
            continue
        report.term_hits[term] += 1
        samples = report.term_samples[term]
        if len(samples) >= sample_size:
            continue
        term_score = score_chinese_only_example(
            Example(
                zh=sentence,
                en=DEFAULT_EN_PLACEHOLDER,
                source="zhwiki",
                ref=title,
            ),
            term,
        )
        samples.append(
            PageSample(
                title=title,
                sentence=sentence,
                chinese_only_scorer_pass=term_score is not None,
                chinese_only_scorer_score=term_score.score if term_score else None,
            )
        )


def print_report(report: AnalysisReport) -> None:
    """Print a compact human-readable zhwiki analysis report."""
    print(f"Dump: {report.dump_path}")
    print(f"Size: {report.dump_size_mb} MB")
    print(f"Pages scanned: {report.pages_seen}")
    print(f"Articles scanned: {report.articles_seen}")
    print(f"Redirects skipped: {report.redirects_skipped}")
    print(f"Disambiguation skipped: {report.disambiguation_skipped}")
    print(f"Candidate sentences extracted: {report.candidate_sentences}")
    print(f"Sentences with markup artifacts after cleanup: {report.sentences_with_artifacts}")
    print(f"Would pass Chinese-only zhwiki scorer: {report.sentences_chinese_only_scorer_pass}")
    print_counter("Namespaces", report.namespaces, limit=8)
    print_counter("Rejected sentences", report.rejection_reasons, limit=8)
    print_samples(report.samples)
    print_term_samples(report)


def print_counter(label: str, counter: Counter[str], *, limit: int) -> None:
    """Print the top values from a counter."""
    print(f"\n{label}:")
    for key, count in counter.most_common(limit):
        print(f"  {key}: {count}")


def print_samples(samples: list[PageSample]) -> None:
    """Print collected sample sentences."""
    print("\nSamples:")
    for index, sample in enumerate(samples, start=1):
        status = "passes Chinese-only scorer" if sample.chinese_only_scorer_pass else "rejected"
        score = "" if sample.chinese_only_scorer_score is None else f", score={sample.chinese_only_scorer_score}"
        print(f"{index}. {sample.title} ({status}{score})")
        print(f"   {sample.sentence}")


def print_term_samples(report: AnalysisReport) -> None:
    """Print target-term hit counts and sentence samples."""
    if not report.term_hits:
        return
    print("\nTarget term samples:")
    for term, count in report.term_hits.items():
        print(f"\n{term}: {count} clean hits")
        for index, sample in enumerate(report.term_samples.get(term, []), start=1):
            status = "passes Chinese-only scorer" if sample.chinese_only_scorer_pass else "rejected"
            score = "" if sample.chinese_only_scorer_score is None else f", score={sample.chinese_only_scorer_score}"
            print(f"  {index}. {sample.title} ({status}{score})")
            print(f"     {sample.sentence}")


def write_json_report(report: AnalysisReport, output_path: Path) -> None:
    """Write the analysis report to JSON."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = asdict(report)
    payload["rejection_reasons"] = dict(report.rejection_reasons)
    payload["namespaces"] = dict(report.namespaces)
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\nWrote JSON report: {output_path}")


if __name__ == "__main__":
    raise SystemExit(main())
