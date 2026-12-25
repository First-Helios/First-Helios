"""Extraction over ``menu-page`` Versions: chunks → llama-server → repairs → validator → Menu.

ADR-0013 implementation slice 5 (session P5-4). For each due Version
(:func:`~apps.menu_pipeline.menu_writes.due_pages`), from its Capture's bundle
(no refetch):

1. **Extract.** The page's chunks go to ``llama-server`` (:mod:`.llama_client`),
   :data:`~apps.menu_pipeline.llama_client.SLOTS` requests in flight over a
   look-ahead of pages, as the spike measured throughput (X3). The raw answers
   are saved content-addressed (:class:`OutputStore`) before anything is
   written, keyed by the extractor's inputs (model file, prompt, chunking,
   segmenter) and the page's text hash: a page whose answers are already saved
   is not sent again. So a repairs, validator or classifier bump re-validates
   saved answers in minutes, and only a model, prompt, chunking or segmenter
   bump runs the model again (X2). (Amendment 37) Each answered chunk is also
   saved on its own, keyed by its exact text (:mod:`.chunk_answers`): a changed
   page sends only the chunks not answered before word for word.
2. **Validate.** The answers are parsed, repaired and stitched
   (``output.rows_of``), the validator decides every row, and [5b] price
   resolution (``resolve.judge``, Amendment 19) re-judges its no-match
   downgrades. On the ``llm`` stream (``page_template.llm_stream``), [5d]
   (Amendment 29) then applies the page's own item template when it passes its
   gate, every row it adds or rewrites is judged again, duplicate emissions are
   removed, and [5c] (``dom_sections.assign``, Amendment 28) files the items under
   the page's own section headings when its structure passes the page gate. The
   page's schema.org JSON-LD goes through the same validator (§1), without [5b],
   [5c] or [5d] (no tuning data for them).
3. **Write.** Per page, the Evidence its nodes cite is committed first (Menu
   admission accepts only committed input), then in one transaction the ``llm``
   page aggregate and, when
   JSON-LD has (or had) items, the ``jsonld`` one (:mod:`.menu_writes`). A
   page whose scope is not eligible yet is counted ``scope_not_eligible`` and
   stays due (Amendment 3).

**R4** (Amendment 24 item 5, Amendment 27). A run first withdraws the
published Menu streams of records whose menu URL was withdrawn or whose latest
fetch the classifier rejected (:func:`~.menu_writes.retract_rejected`); those
records are not due. Each due page's bundle is then scored with the verifier
before any model call (:func:`rejects`), so a pipeline-version bump re-scores
every stored page: a page it rejects is withdrawn the same way and not
extracted. ``apps.menu_pipeline.rescore`` runs both without the model.

A chunk that still fails after its retry fails its page: nothing is written,
the page stays due and is retried next run; after
:data:`MAX_CONSECUTIVE_FAILURES` failed pages in a row the run stops (the
server is likely gone) and says so. (ADR-0030) A run with :class:`NoModel` uses
saved answers only and has no such stop: a page that needs the model is expected
to fail and stays due.

**Pipeline version** (X2): ``method_version`` names every component of the
interpretation (:class:`PipelineVersion`); a page is up to date when its
``llm`` head is on the record's latest Version with exactly this string.

**Run report** (Amendment 19 item 8b): per extracted page, the shares of its
priced ``llm`` rows the validator downgraded and [5b] accepted, and its
``unlabeled_price_runs`` flag (:class:`PageShares`); pages above the tuning sets'
range (:data:`TUNING_DOWNGRADED_SHARE_MAX`, :data:`TUNING_RESOLVED_SHARE_MAX`) are
listed for review.
"""

from __future__ import annotations

import fcntl
import gzip
import hashlib
import json
import os
import re
import tempfile
import threading
import time
import zlib
from collections import Counter, deque
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Protocol

from apps.menu_pipeline.chunk_answers import CHUNK_FORMAT, chunk_key
from apps.menu_pipeline.llama_client import SLOTS, ChunkFailed, ChunkResult
from apps.menu_pipeline.menu_writes import (
    Withdrawals,
    due_pages,
    head_has_items,
    record_span_evidence,
    retract_rejected,
    withdraw,
    write_page,
)
from packages.helios_core.identity.contracts import SubjectNotEligibleError
from packages.helios_parsing.chunking import CHUNKER_VERSION, chunks
from packages.helios_parsing.jsonld import JSONLD_VERSION, menu_items, validate_menu_items
from packages.helios_parsing.menu_shape import shape
from packages.helios_parsing.output import REPAIRS_VERSION, parse_output
from packages.helios_parsing.page_template import llm_stream
from packages.helios_parsing.prompt import PROMPT_VERSION
from packages.helios_parsing.resolve import RESOLVER_VERSION, resolved
from packages.helios_parsing.segment import SEGMENTER_VERSION, text_hash
from packages.helios_parsing.validator import VALIDATOR_VERSION

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from sqlalchemy.orm import Session

    from apps.menu_pipeline.bundle import Bundle, BundleStore
    from apps.menu_pipeline.menu_writes import DuePage
    from apps.menu_pipeline.models import ModelSpec
    from packages.helios_core.domains.menu.contracts import SourceKind
    from packages.helios_parsing.validator import Validation

OUTPUT_FORMAT = "menu-extract-v1"
OUTPUT_PREFIX = PurePosixPath("var/replay/menu-extract")
LOOKAHEAD = 2  # pages whose chunks are queued behind the one being finished
MAX_CONSECUTIVE_FAILURES = 3
# (Amendment 21) the tuning sets' range of per-page shares of priced llm rows, on their
# saved answers under v9 (212 pages with at least TUNING_MIN_ROWS priced rows), rounded
# up; a page above either is listed for review. Downgrades: the 95th percentile (0.462;
# the maximum is 1.0, which would list nothing). [5b] accepts: the maximum (0.222).
TUNING_DOWNGRADED_SHARE_MAX = 0.47
TUNING_RESOLVED_SHARE_MAX = 0.23
TUNING_MIN_ROWS = 5
_METHOD_VERSION_MAX = 128  # menu_page.method_version
RESCORED = "rescored"  # (R4) a withdrawal because the verifier rejects the stored page


class ChunkExtractor(Protocol):
    """What the run needs from :class:`~apps.menu_pipeline.llama_client.LlamaClient`."""

    def extract_chunk(self, chunk: str) -> ChunkResult: ...


class NoModel:
    """(ADR-0030) An extractor that refuses every call, for a run on saved answers only.

    A chunk with no saved answer fails its page, which stays due for a run with the
    model. ``refused`` counts the refused calls (the pool calls from several threads).
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.refused = 0

    def extract_chunk(self, chunk: str) -> ChunkResult:
        with self._lock:
            self.refused += 1
        raise ChunkFailed("no model in this run: the page stays due")


class PageScorer(Protocol):
    """The page verifier: its name (a pipeline-version part), its probability (page
    confidence) and its verdict."""

    @property
    def name(self) -> str: ...

    def probability(self, html: str, url: str) -> float: ...

    def is_menu(self, html: str, url: str, *, trust_path: bool) -> bool: ...


def model_tag(spec: ModelSpec) -> str:
    """``<manifest name>@<sha256 prefix>`` of the extraction model's single file."""
    (file,) = spec.files
    return f"{spec.name.lower()}@{file.sha256[:12]}"


def extractor_version(model: str) -> str:
    """:attr:`PipelineVersion.extractor` for a ``model_tag``."""
    return f"{model};{PROMPT_VERSION};{CHUNKER_VERSION};{SEGMENTER_VERSION}"


@dataclass(frozen=True, slots=True)
class PipelineVersion:
    """The components of an interpretation; their strings are ``method_version``."""

    model: str  # model_tag()
    classifier: str  # the page classifier's name (page confidence)

    @property
    def extractor(self) -> str:
        """What the model's answers depend on: the key of saved raw outputs."""
        return extractor_version(self.model)

    @property
    def llm(self) -> str:
        # Both streams finish in one transaction, including an empty JSON-LD read.
        # Its version belongs in the completion marker used by due_pages.
        interpretation = (
            f"{JSONLD_VERSION};{REPAIRS_VERSION};{VALIDATOR_VERSION};{RESOLVER_VERSION};"
            f"{self.classifier}"
        )
        version = f"{self.extractor};{interpretation}"
        if len(version) > _METHOD_VERSION_MAX:
            # Spot-check packets read the exact extractor key from the first four parts.
            digest = hashlib.sha256(interpretation.encode()).hexdigest()[:24]
            version = f"{self.extractor};interpretation@{digest}"
        return _checked(version)

    @property
    def jsonld(self) -> str:
        return _checked(
            f"{JSONLD_VERSION};{VALIDATOR_VERSION};{SEGMENTER_VERSION};{self.classifier}"
        )

    @property
    def streams(self) -> dict[SourceKind, str]:
        """Each Menu stream's ``method_version``."""
        return {"llm": self.llm, "jsonld": self.jsonld}


def _checked(version: str) -> str:
    if len(version) > _METHOD_VERSION_MAX:
        raise ValueError(f"method_version longer than {_METHOD_VERSION_MAX}: {version}")
    return version


class OutputStore:
    """Raw extractor answers per (extractor version, text hash), under ``base_dir``.

    ``var/replay/menu-extract/<sha256(extractor)[:16]>/<text hash>.json.gz``: one
    record per page text, in the harness's format (``{"chunks": [{"raw": …}]}``),
    so ``apps.menu_pipeline.evaluate`` can score what production extracted.
    Written only when every chunk answered; never rewritten. A chunk answered from
    a saved chunk answer is recorded as ``{"raw": …, "reused": <chunk key>}``
    (no timings: the model did not run).

    (Amendment 37) Beside them, ``chunks/<chunk key>.json.gz``: one record per
    chunk the model answered (:mod:`.chunk_answers`), written with its page record (or by ``apps.menu_pipeline.backfill_chunks``);
    never rewritten.
    """

    def __init__(self, base_dir: Path) -> None:
        self._base_dir = base_dir

    def folder(self, extractor: str) -> Path:
        """Where one extractor version's records live."""
        name = hashlib.sha256(extractor.encode("utf-8")).hexdigest()[:16]
        return self._base_dir / OUTPUT_PREFIX / name

    def _path(self, extractor: str, page_text_hash: str) -> Path:
        digest = page_text_hash.removeprefix("sha256:")
        return self.folder(extractor) / f"{digest}.json.gz"

    def _chunk_path(self, extractor: str, key: str) -> Path:
        return self.folder(extractor) / "chunks" / f"{key}.json.gz"

    def read(
        self, extractor: str, page_text_hash: str, *, expected_chunks: int | None = None
    ) -> list[str] | None:
        """The saved raw answers, one per chunk, or ``None``."""
        record = _read_answer(
            self._path(extractor, page_text_hash),
            extractor,
            OUTPUT_FORMAT,
            "text_hash",
            page_text_hash,
            expected_chunks=expected_chunks,
        )
        return None if record is None else [str(chunk["raw"]) for chunk in record["chunks"]]

    def read_record(self, extractor: str, page_text_hash: str) -> dict[str, Any] | None:
        """The whole saved page record, or ``None``."""
        path = self._path(extractor, page_text_hash)
        return _read_answer(
            path, extractor, OUTPUT_FORMAT, "text_hash", page_text_hash, recover=False
        )

    def write(
        self, extractor: str, page_text_hash: str, chunks: Sequence[Mapping[str, object]]
    ) -> None:
        """Save a page's chunk records (``ChunkResult.record()``, or a reused answer)."""
        path = self._path(extractor, page_text_hash)
        if path.exists():
            return
        _write_gz(
            path,
            {
                "format": OUTPUT_FORMAT,
                "extractor": extractor,
                "text_hash": page_text_hash,
                "chunks": list(chunks),
            },
        )

    def read_chunk(self, extractor: str, chunk: str) -> str | None:
        """(Amendment 37) The saved answer to this exact chunk text, or ``None``."""
        key = chunk_key(chunk)
        path = self._chunk_path(extractor, key)
        record = _read_answer(path, extractor, CHUNK_FORMAT, "key", key)
        return None if record is None else str(record["chunk"]["raw"])

    def write_chunk(
        self, extractor: str, chunk: str, answer: Mapping[str, object], *, page_text_hash: str
    ) -> bool:
        """Save one model-answered chunk's record (``{"raw": …}`` and its timings) unless
        its key is saved already; whether it was written."""
        key = chunk_key(chunk)
        path = self._chunk_path(extractor, key)
        if path.exists():
            return False
        return _write_gz(
            path,
            {
                "format": CHUNK_FORMAT,
                "extractor": extractor,
                "key": key,
                "text_hash": page_text_hash,  # the page it was answered on
                "chunk": dict(answer),
            },
        )


def _read_answer(
    path: Path,
    extractor: str,
    record_format: str,
    key_field: str,
    key: str,
    *,
    expected_chunks: int | None = None,
    recover: bool = True,
) -> dict[str, Any] | None:
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    try:
        record = json.loads(gzip.decompress(data))
        if not isinstance(record, dict) or (
            record.get("format"),
            record.get("extractor"),
            record.get(key_field),
        ) != (record_format, extractor, key):
            raise ValueError("answer identity mismatch")
        answers = record.get("chunks") if record_format == OUTPUT_FORMAT else [record.get("chunk")]
        if not isinstance(answers, list) or not all(
            isinstance(answer, dict) and isinstance(answer.get("raw"), str) for answer in answers
        ):
            raise ValueError("invalid saved answer")
        if expected_chunks is not None and len(answers) != expected_chunks:
            raise ValueError("incomplete page record")
    except (ValueError, gzip.BadGzipFile, EOFError, zlib.error):
        if not recover:
            return None
        # Recheck under a directory lock so two recovery workers cannot move a
        # newly regenerated answer after the first worker moved the damaged one.
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX)
            with suppress(FileNotFoundError):
                if path.read_bytes() == data:
                    path.rename(path.with_suffix(f".{time.time_ns()}.corrupt"))
        finally:
            os.close(directory)
        return None
    return record


def _write_gz(path: Path, record: Mapping[str, object]) -> bool:
    """Publish one complete record atomically. Concurrent writers keep the first answer."""
    data = json.dumps(record, sort_keys=True, ensure_ascii=False).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        os.fchmod(fd, 0o644)  # mkstemp's 0600 breaks rsync between hosts (ADR-0030 Q6)
        with os.fdopen(fd, "wb") as handle:
            handle.write(gzip.compress(data, mtime=0))
        try:
            os.link(tmp_name, path)
        except FileExistsError:
            return False
        return True
    finally:
        Path(tmp_name).unlink(missing_ok=True)


@dataclass(slots=True)
class SocProbe:
    """SoC temperature and frequency cap, read when the host exposes them (ADR-0013 §3).

    ``max_temp_c`` is the hottest thermal zone seen; ``freq_cap`` the lowest
    ``scaling_max_freq / cpuinfo_max_freq`` over CPUs (below 1.0 = throttled or
    capped). Both stay ``None`` where ``/sys`` doesn't have them.
    """

    root: Path = Path("/sys")
    max_temp_c: float | None = None
    freq_cap: float | None = None

    def sample(self) -> None:
        for zone in self.root.glob("class/thermal/thermal_zone*/temp"):
            try:
                celsius = int(zone.read_text().strip()) / 1000
            except (OSError, ValueError):
                continue
            self.max_temp_c = max(celsius, self.max_temp_c or celsius)
        for cpu in self.root.glob("devices/system/cpu/cpu[0-9]*/cpufreq"):
            try:
                ratio = int((cpu / "scaling_max_freq").read_text()) / int(
                    (cpu / "cpuinfo_max_freq").read_text()
                )
            except (OSError, ValueError, ZeroDivisionError):
                continue
            self.freq_cap = min(ratio, self.freq_cap or ratio)


@dataclass(frozen=True, slots=True)
class PageShares:
    """One extracted page's priced ``llm`` rows: how many, and the shares the validator
    downgraded and [5b] accepted."""

    key: str
    priced: int
    downgraded: float
    resolved: float
    flagged: bool

    @property
    def outside_tuning_range(self) -> bool:
        return self.priced >= TUNING_MIN_ROWS and (
            self.downgraded > TUNING_DOWNGRADED_SHARE_MAX
            or self.resolved > TUNING_RESOLVED_SHARE_MAX
        )


def page_shares(key: str, validation: Validation) -> PageShares:
    priced = [v for v in validation.verdicts if v.row.amount is not None]
    n = len(priced)
    return PageShares(
        key=key,
        priced=n,
        downgraded=sum(v.decision == "downgrade" for v in priced) / n if n else 0.0,
        resolved=sum(resolved(v) for v in priced) / n if n else 0.0,
        flagged=validation.unlabeled_price_runs,
    )


@dataclass(slots=True)
class ExtractionReport:
    """Counts from one extraction run (pages unless named otherwise)."""

    method_version: str = ""
    due: int = 0
    due_by_reason: Counter[str] = field(default_factory=Counter)  # new / changed / restore / ...
    up_to_date: int = 0
    needs_review: int = 0  # records not resolved to a scope
    no_bundle: int = 0
    # (R4) records out of the queue: menu URL withdrawn, latest fetch rejected, withdrawn
    menu_url_withdrawn: int = 0
    fetch_rejected: int = 0
    withdrawn: int = 0
    rejected: int = 0  # due pages whose bundle the verifier rejects: not extracted
    rejected_unwritten: int = 0  # of those, with no published stream to withdraw (stay due)
    withdrawals: Withdrawals = field(default_factory=Withdrawals)
    attempted: int = 0  # pages taken this run (``--limit`` counts these)
    extracted: int = 0  # pages written (an llm page, maybe a jsonld one)
    reused_outputs: int = 0  # pages validated from saved answers, no model call
    reused_chunks: int = 0  # (Amendment 37) chunks answered from a saved chunk answer
    empty: int = 0  # llm pages with no item
    flagged: int = 0  # pages with unlabeled_price_runs
    jsonld_pages: int = 0
    scope_not_eligible: int = 0
    failed: Counter[str] = field(default_factory=Counter)  # chunk_failed, bundle_*
    aborted: bool = False
    chunks: int = 0  # chunks sent to the model
    sparse_retries: int = 0
    truncated_chunks: int = 0
    resent_requests: int = 0
    rows: Counter[str] = field(default_factory=Counter)  # "<kind>:<decision>[:<reason>]"
    # (Amendment 29) llm pages [5d] gated, its actions (rows) and duplicate rows removed
    template: Counter[str] = field(default_factory=Counter)
    pages: list[PageShares] = field(default_factory=list)  # per extracted page (llm rows)
    items_written: int = 0
    prices_written: int = 0
    unsectioned_items: int = 0  # stored, not projected to Gold (no native key)
    wall_s: float = 0.0
    soc_max_temp_c: float | None = None
    cpu_freq_cap: float | None = None

    def summary(self) -> dict[str, object]:
        out: dict[str, object] = {}
        for name in self.__dataclass_fields__:
            if name == "pages":
                continue
            value = getattr(self, name)
            out[name] = dict(sorted(value.items())) if isinstance(value, Counter) else value
        out["withdrawals"] = self.withdrawals.summary()
        out["pages_with_resolved_rows"] = sum(p.resolved > 0 for p in self.pages)
        out["outside_tuning_range"] = [
            {
                "key": p.key,
                "priced": p.priced,
                "downgraded": round(p.downgraded, 3),
                "resolved": round(p.resolved, 3),
                "flagged": p.flagged,
            }
            for p in self.pages
            if p.outside_tuning_range
        ]
        out["wall_s"] = round(self.wall_s, 1)
        hours = self.wall_s / 3600
        out["pages_per_hour"] = round(self.extracted / hours, 2) if hours > 0 else None
        return out


@dataclass(slots=True)
class _Pending:
    due: DuePage
    bundle: Bundle | None = None
    failure: str | None = None
    rejected: bool = False  # the verifier rejects the bundle (R4): nothing is extracted
    saved: list[str] | None = None
    texts: list[str] = field(default_factory=list)  # the page's chunks
    # one per chunk: a saved chunk answer or the model's request
    parts: list[str | Future[ChunkResult]] = field(default_factory=list)


def _charset(content_type: str) -> str:
    match = re.search(r"charset=([\w.-]+)", content_type, re.IGNORECASE)
    return match.group(1) if match else "utf-8"


def page_html(bundle: Bundle) -> str:
    """The page text the classifier and the JSON-LD reader read: the render, else the body."""
    if bundle.rendered_dom is not None:
        return bundle.rendered_dom
    body = bundle.body or b""
    try:
        return body.decode(_charset(bundle.content_type), errors="replace")
    except LookupError:  # an unknown charset in the Content-Type header
        return body.decode("utf-8", errors="replace")


def count_skipped(report: ExtractionReport, skipped: dict[str, int]) -> None:
    """Copy :func:`due_pages`'s not-due counts into the report."""
    report.up_to_date = skipped["up_to_date"]
    report.needs_review = skipped["needs_review"]
    report.no_bundle = skipped["no_bundle"]
    report.menu_url_withdrawn = skipped["menu_url_withdrawn"]
    report.fetch_rejected = skipped["fetch_rejected"]
    report.withdrawn = skipped["withdrawn"]


def rejects(scorer: PageScorer, bundle: Bundle) -> bool:
    """Whether the verifier rejects a stored page (R4's re-score, Amendment 24 item 5)."""
    return not scorer.is_menu(page_html(bundle), bundle.url, trust_path=False)


def _confidence(probability: float) -> Decimal:
    value = Decimal(repr(min(max(probability, 0.0), 1.0)))
    return value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)


def _count_rows(report: ExtractionReport, kind: str, validation: Validation) -> None:
    for verdict in validation.verdicts:
        shown = verdict.decision != "accept" or resolved(verdict)  # [5b]: its resolver
        reason = f":{verdict.reasons[0]}" if shown and verdict.reasons else ""
        report.rows[f"{kind}:{verdict.decision}{reason}"] += 1


class _Run:
    def __init__(  # noqa: PLR0913 - the run's collaborators, injected for tests
        self,
        session: Session,
        *,
        extractor: ChunkExtractor,
        scorer: PageScorer,
        bundles: BundleStore,
        outputs: OutputStore,
        version: PipelineVersion,
        report: ExtractionReport,
        on_commit: Callable[[], None] | None,
        soc: SocProbe,
        stop_after: int | None,
    ) -> None:
        self._session = session
        self._extractor = extractor
        self._scorer = scorer
        self._bundles = bundles
        self._outputs = outputs
        self._version = version
        self._report = report
        self._on_commit = on_commit
        self._soc = soc
        self._stop_after = stop_after
        self._consecutive_failures = 0

    def start(self, due: DuePage, pool: ThreadPoolExecutor) -> _Pending:
        pending = _Pending(due)
        try:
            pending.bundle = self._bundles.read(due.bundle_path)
        except (OSError, ValueError):
            pending.failure = "bundle_unreadable"
            return pending
        blocks = list(pending.bundle.blocks)
        if text_hash(blocks) != due.text_hash:
            pending.failure = "bundle_mismatch"  # the bundle isn't the Version's text
            return pending
        if rejects(self._scorer, pending.bundle):
            pending.rejected = True
            return pending
        extractor = self._version.extractor
        pending.texts = chunks(blocks)
        pending.saved = self._outputs.read(
            extractor, due.text_hash, expected_chunks=len(pending.texts)
        )
        if pending.saved is None:
            for text in pending.texts:
                reused = self._outputs.read_chunk(extractor, text)
                pending.parts.append(
                    pool.submit(self._extractor.extract_chunk, text) if reused is None else reused
                )
        return pending

    def finish(self, pending: _Pending) -> None:
        report = self._report
        if pending.failure is not None or pending.bundle is None:
            report.failed[pending.failure or "bundle_unreadable"] += 1
            return
        if pending.rejected:
            report.rejected += 1
            report.rejected_unwritten += not withdraw(
                self._session,
                pending.due,
                RESCORED,
                method_versions=self._version.streams,
                withdrawals=report.withdrawals,
                commit=self._on_commit,
            )
            return
        due, bundle = pending.due, pending.bundle
        if pending.saved is not None:
            raws = pending.saved
            report.reused_outputs += 1
        else:
            answered = self._answers(pending)
            if answered is None:
                return
            raws = answered
        self._consecutive_failures = 0
        self._write(due, bundle, raws)
        self._soc.sample()

    def _answers(self, pending: _Pending) -> list[str] | None:
        """The page's chunk answers, saved ones and the model's, with its page record and
        the model's chunk records written; ``None`` (counted) when a chunk failed."""
        report, extractor, page_hash = self._report, self._version.extractor, pending.due.text_hash
        try:
            answers = [p if isinstance(p, str) else p.result() for p in pending.parts]
        except ChunkFailed:
            for part in pending.parts:
                if isinstance(part, Future):
                    part.cancel()
            self._keep_answered(pending)
            report.failed["chunk_failed"] += 1
            self._consecutive_failures += 1
            return None
        records: list[Mapping[str, object]] = []
        for text, answer in zip(pending.texts, answers, strict=True):
            if isinstance(answer, str):
                report.reused_chunks += 1
                records.append({"raw": answer, "reused": chunk_key(text)})
                continue
            report.chunks += 1
            report.sparse_retries += answer.first is not None
            report.truncated_chunks += answer.truncated
            report.resent_requests += answer.resent
            records.append(answer.record())
        self._outputs.write(extractor, page_hash, records)
        for text, answer in zip(pending.texts, answers, strict=True):
            if not isinstance(answer, str):
                self._outputs.write_chunk(
                    extractor, text, answer.record(), page_text_hash=page_hash
                )
        return [str(record["raw"]) for record in records]

    def _keep_answered(self, pending: _Pending) -> None:
        """Save a failed page's answered chunks, so its next try asks only for the rest."""
        for text, part in zip(pending.texts, pending.parts, strict=True):
            if isinstance(part, str) or part.cancelled() or part.exception() is not None:
                continue
            answer = part.result()
            self._outputs.write_chunk(
                self._version.extractor,
                text,
                answer.record(),
                page_text_hash=pending.due.text_hash,
            )

    def _write(self, due: DuePage, bundle: Bundle, raws: list[str]) -> None:
        report = self._report
        blocks = list(bundle.blocks)
        html = page_html(bundle)
        interpreted = llm_stream(blocks, [parse_output(raw) for raw in raws], html)
        llm = interpreted.validation
        streams: list[tuple[SourceKind, Validation]] = [("llm", llm)]
        structured_items = menu_items(html)
        if structured_items or head_has_items(self._session, due.source_record_id, "jsonld"):
            streams.append(("jsonld", validate_menu_items(html, blocks, structured_items)))
        headings = interpreted.sections.assignment  # [5c], llm stream only
        shapes = [
            shape(blocks, validation.verdicts, headings if kind == "llm" else None)
            for kind, validation in streams
        ]
        confidence = _confidence(self._scorer.probability(html, bundle.url))
        evidence_ids = record_span_evidence(self._session, due, blocks, shapes)
        self._commit()  # Menu admission accepts only committed Evidence
        try:
            with self._session.begin_nested():
                written = [
                    (
                        kind,
                        validation,
                        write_page(
                            self._session,
                            due,
                            kind=kind,
                            sections=sections,
                            evidence_ids=evidence_ids,
                            flagged=validation.unlabeled_price_runs,
                            page_confidence=confidence,
                            method_version=(
                                self._version.llm if kind == "llm" else self._version.jsonld
                            ),
                        ),
                    )
                    for (kind, validation), sections in zip(streams, shapes, strict=True)
                ]
        except SubjectNotEligibleError:
            report.scope_not_eligible += 1
            return
        self._commit()
        report.extracted += 1
        report.flagged += llm.unlabeled_price_runs
        report.pages.append(page_shares(due.key, llm))
        tpl = interpreted.template
        report.template.update(
            gated=tpl.gated,
            added=len(tpl.added),
            dropped=len(tpl.dropped),
            renamed=len(tpl.renamed),
            attached=len(tpl.attached),
            duplicates=interpreted.duplicates,
        )
        for kind, validation, page in written:
            _count_rows(report, kind, validation)
            report.items_written += page.items
            report.prices_written += page.prices
            report.unsectioned_items += page.unsectioned_items
            if kind == "llm" and page.items == 0:
                report.empty += 1
            report.jsonld_pages += kind == "jsonld"

    def _commit(self) -> None:
        if self._on_commit is not None:
            self._on_commit()

    @property
    def should_abort(self) -> bool:
        return self._stop_after is not None and self._consecutive_failures >= self._stop_after


def run_extraction(  # noqa: PLR0913 - the run's collaborators, injected for tests
    session: Session,
    *,
    extractor: ChunkExtractor,
    scorer: PageScorer,
    bundles: BundleStore,
    outputs: OutputStore,
    model: str,
    limit: int | None = None,
    commit: Callable[[], None] | None = None,
    soc: SocProbe | None = None,
    stop_after: int | None = MAX_CONSECUTIVE_FAILURES,
) -> ExtractionReport:
    """Extract and write every due page (at most ``limit``); the caller's ``commit`` ends each step.

    ``stop_after`` failed pages in a row stop the run; ``None`` never stops (a
    :class:`NoModel` run, where failing pages are the ones left for the model).

    ``commit`` runs after a page's Evidence and again after its Menu pages (the
    CLI passes ``session.commit``): Menu admission accepts only committed input.
    """
    started = time.monotonic()
    version = PipelineVersion(model=model, classifier=scorer.name)
    report = ExtractionReport(method_version=version.llm)
    retract_rejected(
        session, method_versions=version.streams, withdrawals=report.withdrawals, commit=commit
    )
    due, skipped = due_pages(session, version.llm)
    report.due = len(due)
    report.due_by_reason.update(page.reason for page in due)
    count_skipped(report, skipped)
    todo = due if limit is None else due[:limit]
    probe = soc or SocProbe()
    run = _Run(
        session,
        extractor=extractor,
        scorer=scorer,
        bundles=bundles,
        outputs=outputs,
        version=version,
        report=report,
        on_commit=commit,
        soc=probe,
        stop_after=stop_after,
    )
    pool = ThreadPoolExecutor(max_workers=SLOTS, thread_name_prefix="llama")
    window: deque[_Pending] = deque()
    try:
        for page in todo:
            report.attempted += 1
            window.append(run.start(page, pool))
            while len(window) > LOOKAHEAD and not run.should_abort:
                run.finish(window.popleft())
            if run.should_abort:
                break
        while window and not run.should_abort:
            run.finish(window.popleft())
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    if run.should_abort:
        report.aborted = True
        report.attempted -= len(window)  # queued pages that were never finished
    report.wall_s = time.monotonic() - started
    report.soc_max_temp_c, report.cpu_freq_cap = probe.max_temp_c, probe.freq_cap
    return report
