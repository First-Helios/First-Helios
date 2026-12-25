"""LLM extraction and Menu writes (ADR-0013 slice 5, session P5-4).

No live network and no model: ``llama-server`` is an ``httpx.MockTransport``
that answers from the chunk it is sent, pages are synthetic, and the page
classifier is a fixed probability. The end-to-end tests commit like the CLIs
(Menu admission needs committed Bronze input) in a disposable ``*_test``
database, with UUID keys so other committed rows never interfere.
"""

from __future__ import annotations

import gzip
import json
import re
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

import apps.discovery.url_pipeline as url_pipeline
import apps.menu_pipeline.evaluate as evaluate
import apps.menu_pipeline.extraction as extraction
import apps.menu_pipeline.menu_writes as menu_writes
import apps.menu_pipeline.page_bronze as page_bronze
import apps.menu_pipeline.run_report as run_report
import apps.menu_pipeline.spot_check as spot_check
from apps.api.db import get_session
from apps.api.main import app
from apps.api.schemas import VenueMenuResponse
from apps.discovery.pipeline import run_discovery
from apps.discovery.url_pipeline import resolve_urls
from apps.gold.refresh import refresh_gold
from apps.menu_pipeline.bundle import BundleStore, excerpt
from apps.menu_pipeline.classifier import VERIFIER_NAME
from apps.menu_pipeline.extract import EXTRACTION_MODEL
from apps.menu_pipeline.extraction import (
    TUNING_MIN_ROWS,
    TUNING_RESOLVED_SHARE_MAX,
    ExtractionReport,
    OutputStore,
    PageShares,
    PipelineVersion,
    SocProbe,
    model_tag,
    run_extraction,
)
from apps.menu_pipeline.llama_client import (
    ChunkFailed,
    LlamaClient,
    ServerNotReady,
    WrongModel,
)
from apps.menu_pipeline.menu_writes import (
    FLAGGED_PRICE_CONFIDENCE,
    PRICE_CONFIDENCE,
    RESOLVED_PRICE_CONFIDENCE,
)
from apps.menu_pipeline.models import load_manifest
from apps.menu_pipeline.page_bronze import REFETCH_WINDOW, run_menu_pages
from packages.helios_core.domains.menu.enumeration import enumerate_current_requests
from packages.helios_core.domains.menu.models import (
    EvidenceLink,
    MenuItem,
    MenuPage,
    MenuSection,
    MenuVariant,
    PriceObservation,
)
from packages.helios_core.gold.models import CurrentMenu
from packages.helios_core.identity.contracts import SubjectNotEligibleError
from packages.helios_core.identity.models import Establishment
from packages.helios_core.provenance.models import (
    Capture,
    Evidence,
    SourceEndpoint,
    SourceRecord,
    SourceRecordVersion,
)
from packages.helios_parsing.chunking import chunks
from packages.helios_parsing.evaluation import gold_page, metrics, score_page
from packages.helios_parsing.menu_shape import shape
from packages.helios_parsing.prompt import GRAMMAR, SYSTEM_PROMPT, token_cap
from packages.helios_parsing.segment import segment, text_hash
from packages.helios_parsing.validator import Row, validate
from test.test_menu_page_bronze import _page, _Pages, _Sites, _WordVerifier
from test.test_url_pipeline import _NOW, _FakeResolver, _poi
from test.test_web_client import _fetcher

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session, sessionmaker


_REPO_ROOT = Path(__file__).resolve().parents[1]
_LINE = re.compile(r"^(b\d{4}) \| (.*)$")
_MENU = (
    "<html><body><nav>Drinks</nav><h1>Menu</h1><p>MENU</p><h2>Tacos</h2>"
    "<p>Carne Asada Taco</p><p>$3.50</p><p>Queso</p><p>$6.00</p>"
    "<h2>Drinks</h2><p>Horchata</p><p>$2.50/Small</p><p>$3.50/Large</p></body></html>"
)
_PRICES: dict[str, list[tuple[str, str | None]]] = {
    "Carne Asada Taco": [("3.50", None)],
    "Queso": [("6.00", None)],
    "Horchata": [("2.50", "Small"), ("3.50", "Large")],
    "Elote": [("4.25", None)],
    "3/6 Catfish Dinner": [("9.95", "3"), ("17.99", "6")],
}
_SECTIONS = {"Carne Asada Taco": "Tacos", "Queso": "Tacos", "Horchata": "Drinks"}


# -- a scripted llama-server -------------------------------------------------------


def _answer(chunk: str) -> str:
    """The rows a perfect extractor returns for ``chunk`` (the prompt's JSON form)."""
    sections: dict[str, list[dict[str, str]]] = {}
    for line in chunk.splitlines():
        match = _LINE.match(line)
        if match is None or match.group(2) not in _PRICES:
            continue
        block, name = match.groups()
        for price, variant in _PRICES[name]:
            item = {"b": block, "n": name, "p": price}
            if variant:
                item["v"] = variant
            sections.setdefault(_SECTIONS.get(name, "Specials"), []).append(item)
    return json.dumps(
        {"sections": [{"section": s, "items": items} for s, items in sections.items()]},
        separators=(",", ":"),
    )


@dataclass
class _Server:
    """``/health``, ``/props`` and ``/v1/chat/completions``; ``mode`` scripts failures."""

    mode: str = "ok"  # ok | sparse | truncate | timeout_once | error
    health: list[int] = field(default_factory=lambda: [200])
    model_path: str = "/models/Qwen3-4B-Instruct-2507-Q4_0.gguf"
    slots: int = 2
    bodies: list[dict[str, Any]] = field(default_factory=list)
    timeouts: int = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            status = self.health.pop(0) if len(self.health) > 1 else self.health[0]
            return httpx.Response(status, json={"status": "ok" if status == 200 else "loading"})
        if request.url.path == "/props":
            return httpx.Response(
                200, json={"model_path": self.model_path, "total_slots": self.slots}
            )
        body = json.loads(request.content)
        self.bodies.append(body)
        user = body["messages"][1]["content"]
        if self.mode == "error":
            return httpx.Response(500, text="boom")
        if self.mode == "timeout_once" and self.timeouts == 0:
            self.timeouts += 1
            raise httpx.ReadTimeout("slow", request=request)
        content, finish = _answer(user.split("\n\n(This text prints")[0]), "stop"
        if self.mode == "sparse" and "(This text prints" not in user:
            content = '{"sections":[]}'
        if self.mode == "truncate":
            content, finish = content[: content.rindex("},{") + 1], "length"  # cut mid-list
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}, "finish_reason": finish}],
                "timings": {"prompt_n": 100, "predicted_n": 20},
            },
        )


def _client(server: _Server, **kwargs: Any) -> LlamaClient:
    return LlamaClient(
        httpx.Client(transport=httpx.MockTransport(server)), base_url="http://llama", **kwargs
    )


# -- client ------------------------------------------------------------------------


def test_wait_ready_polls_health_until_200_and_times_out() -> None:
    server = _Server(health=[503, 503, 200])
    sleeps: list[float] = []
    _client(server, sleep=sleeps.append, clock=lambda: 0.0).wait_ready(timeout_s=10, poll_s=2)
    assert sleeps == [2, 2]

    now = [0.0]

    def tick(seconds: float) -> None:
        now[0] += seconds

    stuck = _client(_Server(health=[503]), sleep=tick, clock=lambda: now[0])
    with pytest.raises(ServerNotReady, match="HTTP 503"):
        stuck.wait_ready(timeout_s=10, poll_s=5)


def test_check_model_refuses_another_file_or_slot_count() -> None:
    _client(_Server()).check_model("Qwen3-4B-Instruct-2507-Q4_0.gguf")
    with pytest.raises(WrongModel, match="other.gguf"):
        _client(_Server(model_path="/models/other.gguf")).check_model(
            "Qwen3-4B-Instruct-2507-Q4_0.gguf"
        )
    with pytest.raises(WrongModel, match="1 slots"):
        _client(_Server(slots=1)).check_model("Qwen3-4B-Instruct-2507-Q4_0.gguf")


def _chunk() -> str:
    return "b0004 | Carne Asada Taco\nb0005 | $3.50\nb0006 | Queso\nb0007 | $6.00\nb0009 | $9.00"


def test_extract_chunk_sends_the_measured_request() -> None:
    server = _Server()
    result = _client(server).extract_chunk(_chunk())
    (body,) = server.bodies
    assert body["messages"][0] == {"role": "system", "content": SYSTEM_PROMPT}
    assert body["messages"][1]["content"] == _chunk()
    assert (body["temperature"], body["grammar"], body["cache_prompt"]) == (0, GRAMMAR, True)
    assert body["max_tokens"] == token_cap(_chunk())
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert [r.name for s in result.output.sections for r in s.rows] == ["Carne Asada Taco", "Queso"]
    assert (result.first, result.truncated, result.resent) == (None, False, 0)
    assert result.record()["raw"] == result.attempt.raw


def test_truncated_output_keeps_its_complete_rows() -> None:
    result = _client(_Server(mode="truncate")).extract_chunk(_chunk())
    assert result.truncated and result.output.recovered
    assert [r.name for s in result.output.sections for r in s.rows] == ["Carne Asada Taco"]


def test_sparse_chunk_is_asked_once_more_and_the_first_answer_kept() -> None:
    server = _Server(mode="sparse")
    result = _client(server).extract_chunk(_chunk())
    assert len(server.bodies) == 2
    assert server.bodies[1]["messages"][1]["content"].startswith(
        _chunk() + "\n\n(This text prints 3"
    )
    assert server.bodies[1]["max_tokens"] == token_cap(_chunk())
    assert result.first is not None and result.first.raw == '{"sections":[]}'
    assert result.output.priced_rows == 2
    assert result.record()["retry"]["first"]["raw"] == '{"sections":[]}'


def test_timeout_is_resent_once_then_the_chunk_fails() -> None:
    result = _client(_Server(mode="timeout_once")).extract_chunk(_chunk())
    assert result.resent == 1 and result.output.priced_rows == 2
    with pytest.raises(ChunkFailed, match="2 attempts"):
        _client(_Server(mode="error")).extract_chunk(_chunk())

    def not_found(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="no route")

    calls = LlamaClient(httpx.Client(transport=httpx.MockTransport(not_found)))
    with pytest.raises(ChunkFailed, match="HTTP 404"):
        calls.extract_chunk(_chunk())


def test_evaluate_extract_saves_harness_records_that_score(tmp_path: Path) -> None:
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "p1.html").write_text(_MENU, encoding="utf-8")
    blocks = segment(_MENU)
    ids = {b.text: b.id for b in blocks}
    label = {
        "page_id": "p1",
        "page_label": "menu",
        "reviewed": True,
        "items": [
            {"name": "Queso", "block": ids["Queso"], "prices": [{"amount": "6.00"}]},
            {"name": "Elote", "block": None, "prices": [{"amount": "4.25"}]},
        ],
    }
    gold = {"p1": gold_page(label)}
    server = _Server()

    evaluate.cmd_extract(tmp_path, gold, "t1", _client(server))
    evaluate.cmd_extract(tmp_path, gold, "t1", _client(server))  # saved pages are skipped

    assert len(server.bodies) == 1
    rows = evaluate.extracted_rows(tmp_path, "t1", "p1", blocks)
    counts = score_page(gold["p1"], blocks, rows)
    assert metrics(counts)["item_recall"] == 0.5 and counts["accepted_price_exact"] == 1


# -- pure parts ----------------------------------------------------------------------


def test_shape_grounds_sections_groups_variants_and_keeps_downgrades() -> None:
    blocks = segment(_MENU + "<p>Cake</p>")
    ids = {b.text: b.id for b in blocks}
    rows = [
        Row("Carne Asada Taco", "3.50", section="Tacos", claimed_block=ids["Carne Asada Taco"]),
        Row("Carne Asada Taco", "3.50", section="Tacos", claimed_block=ids["Carne Asada Taco"]),
        Row("Horchata", "2.50", variant="Small", section="Drinks", claimed_block=ids["Horchata"]),
        Row("Horchata", "3.50", variant="Large", section="Drinks", claimed_block=ids["Horchata"]),
        Row("Cake", None, section="Desserts", claimed_block=ids["Cake"]),
        Row("Pizza", "9.00", section="Tacos"),
    ]
    decisions = validate(blocks, rows).verdicts
    assert [v.decision for v in decisions] == [
        "accept",
        "reject",  # duplicate row
        "accept",
        "accept",
        "downgrade",
        "reject",  # not on the page
    ]
    unsectioned, tacos, drinks = shape(blocks, decisions)
    assert (unsectioned.key, [i.name for i in unsectioned.items]) == (None, ["Cake"])
    assert unsectioned.items[0].prices == () and unsectioned.items[0].variants == ()
    assert tacos.name == "Tacos" and tacos.key == f"{ids['Tacos']}:tacos"
    assert [(p.amount_minor, p.evidence[0].locator) for p in tacos.items[0].prices] == [
        (350, f"blocks:segment-v2:{ids['$3.50']}[0:5]")
    ]
    # the heading, not the nav link that prints the same word earlier
    assert drinks.key == f"{ids['Drinks']}:drinks" and ids["Drinks"] != blocks[0].id
    horchata = drinks.items[0]
    assert [(v.label, [p.amount_minor for p in v.prices]) for v in horchata.variants] == [
        ("Small", [250]),
        ("Large", [350]),
    ]


def test_shape_stores_one_variant_per_choice_of_one_printed_price() -> None:
    # Amendment 34: a choice line's labels share its one printed price span.
    blocks = segment(
        "<h2>Nachos</h2><p>Nachos</p><p>Chicken, Bistec or Pastor 14.99</p><p>Shrimp 16.99</p>"
        "<h2>Sides</h2><p>Rice</p><p>Small or Large 3.00</p>"
    )
    ids = {b.text: b.id for b in blocks}

    def row(item: str, amount: str, variant: str | None, section: str) -> Row:
        return Row(item, amount, variant=variant, section=section, claimed_block=ids[item])

    rows = [
        *(row("Nachos", "14.99", choice, "Nachos") for choice in ("Chicken", "Bistec", "Pastor")),
        row("Nachos", "14.99", "Chicken", "Nachos"),  # the same label again: one row
        row("Nachos", "16.99", "Shrimp", "Nachos"),
    ]
    verdicts = [v for v in validate(blocks, rows).verdicts if v.decision == "accept"]
    (nachos_section,) = shape(blocks, verdicts)
    (nachos,) = nachos_section.items
    assert [(v.label, [p.amount_minor for p in v.prices]) for v in nachos.variants] == [
        ("Chicken", [1499]),
        ("Bistec", [1499]),
        ("Pastor", [1499]),
        ("Shrimp", [1699]),
    ]
    assert len({v.prices[0].evidence for v in nachos.variants[:3]}) == 1  # one span cited

    # A span never prices the item both with and without a label, in either order. The
    # validator downgrades such a row (price_belongs_to_other_variant); shape holds anyway.
    (small,) = validate(blocks, [row("Rice", "3.00", "Small", "Sides")]).verdicts
    bare = replace(small, row=replace(small.row, variant=None))
    ((labelled,),) = [s.items for s in shape(blocks, [small, bare])]
    assert labelled.prices == () and [v.label for v in labelled.variants] == ["Small"]
    ((unlabelled,),) = [s.items for s in shape(blocks, [bare, small])]
    assert [p.amount_minor for p in unlabelled.prices] == [300] and unlabelled.variants == ()


def test_pipeline_version_names_every_component_within_the_column() -> None:
    spec = load_manifest()["Qwen3-4B-Instruct-2507-Q4_0"]
    version = PipelineVersion(model=model_tag(spec), classifier="classifier-v2")
    assert version.llm.startswith(version.extractor + ";")
    assert len(version.llm) <= 128
    assert version.jsonld == "jsonld-v2;validator-v16;segment-v2;classifier-v2"
    assert model_tag(spec) in version.extractor


def test_output_store_round_trip(tmp_path: Path) -> None:
    store = OutputStore(tmp_path)
    result = _client(_Server()).extract_chunk(_chunk())
    assert store.read("x", "sha256:ab") is None
    store.write("x", "sha256:ab", [result.record()])
    assert store.read("x", "sha256:ab") == [result.attempt.raw]
    assert store.read("y", "sha256:ab") is None  # another extractor version: not reused
    (path,) = tmp_path.glob("var/replay/menu-extract/*/ab.json.gz")
    path.write_bytes(gzip.compress(b'{"format": "other"}'))
    assert store.read("x", "sha256:ab") is None
    store.write("x", "sha256:ab", [result.record()])
    assert store.read("x", "sha256:ab") == [result.attempt.raw]


def test_soc_probe_reads_temperature_and_frequency_cap(tmp_path: Path) -> None:
    (tmp_path / "class/thermal/thermal_zone0").mkdir(parents=True)
    (tmp_path / "class/thermal/thermal_zone0/temp").write_text("61500\n")
    cpu = tmp_path / "devices/system/cpu/cpu4/cpufreq"
    cpu.mkdir(parents=True)
    (cpu / "scaling_max_freq").write_text("1800000")
    (cpu / "cpuinfo_max_freq").write_text("2400000")
    probe = SocProbe(root=tmp_path)
    probe.sample()
    assert (probe.max_temp_c, probe.freq_cap) == (61.5, 0.75)
    empty = SocProbe(root=tmp_path / "none")
    empty.sample()
    assert (empty.max_temp_c, empty.freq_cap) == (None, None)


# -- database: end to end ----------------------------------------------------------------


@dataclass
class _Scorer:
    """A fixed probability; 0 for a page whose HTML has ``reject`` (R4 re-score)."""

    name: str = "word-v1"
    value: float = 0.9123456
    threshold: float = 0.5
    reject: str | None = None

    def probability(self, html: str, url: str) -> float:
        del url
        return 0.0 if self.reject is not None and self.reject in html else self.value

    def is_menu(self, html: str, url: str, *, trust_path: bool) -> bool:
        del trust_path
        return self.probability(html, url) >= self.threshold


class _Venues:
    """Committed venues with own-site menu URLs; runs see only these records."""

    def __init__(
        self, factory: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.factory = factory
        self.tmp_path = tmp_path
        self.token = uuid4().hex[:12]
        self.sites: dict[str, _FakeResolver] = {}
        self.menus: dict[str, str] = {}  # gers -> menu URL
        original_saved = page_bronze._saved_menu_urls  # noqa: SLF001 - test isolation
        original_states = menu_writes.page_states

        def saved(session: Session) -> list[tuple[str, int, str, Any]]:
            return [row for row in original_saved(session) if self.token in row[0]]

        def states(session: Session) -> list[menu_writes.PageState]:
            return [s for s in original_states(session) if self.token in s.key]

        original_venues = url_pipeline.iter_venues_to_resolve

        def mine(session: Session, *, page_size: int = 100) -> Iterator[Any]:
            for venue in original_venues(session, page_size=page_size):
                if self.token in venue.gers_id:
                    yield venue

        monkeypatch.setattr(page_bronze, "_saved_menu_urls", saved)
        # due_pages and R4's retraction both read page_states
        monkeypatch.setattr(menu_writes, "page_states", states)
        # discovery re-verifies saved URLs: other tests' venues keep theirs
        monkeypatch.setattr(url_pipeline, "iter_venues_to_resolve", mine)

    def add(self, name: str, *, website: str | None = None) -> str:
        gers = f"{self.token}-{len(self.menus)}"
        site = website or f"https://{gers}.example.com"
        self.menus[gers] = f"{site}/menu"
        resolver = _FakeResolver(self.menus[gers])
        self.sites[site] = self.sites[site + "/"] = resolver  # the website as saved
        with self.factory.begin() as session:
            run_discovery(
                session,
                [_poi(f"{name} {gers}", 30.3, -97.7, gers_id=gers, websites=(site,))],
                decided_at=_NOW,
                observed_at=_NOW,
                release="s3://overturemaps-us-west-2/release/2026-01-01.0/theme=places/type=place/*",
            )
        return gers

    def resolve(self) -> None:
        with self.factory.begin() as session:
            report = resolve_urls(
                session, resolver=_Sites(self.sites), registry={}, decided_at=_NOW, observed_at=_NOW
            )
        assert report.menu_urls_found >= 1, report

    def fetch(self, html: dict[str, str], *, at: Any) -> None:
        pages = _Pages({self.menus[g]: _page(self.menus[g], h, at=at) for g, h in html.items()})
        with self.factory() as session:
            report = run_menu_pages(
                session,
                fetcher=pages,
                verifier=_WordVerifier(),
                bundles=BundleStore(self.tmp_path),
                now=at,
                on_page=session.commit,
            )
            session.commit()
        assert report.versions_new + report.versions_changed == len(html), report.summary()

    def extract(
        self,
        server: _Server | None,
        *,
        scorer: _Scorer | None = None,
        model: str = "test-model@0123456789ab",
        limit: int | None = None,
        no_model: extraction.NoModel | None = None,
    ) -> extraction.ExtractionReport:
        with self.factory() as session:
            report = run_extraction(
                session,
                extractor=no_model or _client(server or _Server()),
                scorer=scorer or _Scorer(),
                bundles=BundleStore(self.tmp_path),
                outputs=OutputStore(self.tmp_path),
                model=model,
                limit=limit,
                commit=session.commit,
                soc=SocProbe(root=self.tmp_path / "no-sys"),
                stop_after=None if no_model else extraction.MAX_CONSECUTIVE_FAILURES,
            )
            session.commit()
        return report

    def pages(self, gers: str) -> list[MenuPage]:
        with self.factory() as session:
            return list(
                session.scalars(
                    select(MenuPage)
                    .join(
                        SourceRecord,
                        SourceRecord.id == MenuPage.source_record_id,
                    )
                    .where(SourceRecord.external_key == gers)
                    .order_by(MenuPage.source_kind, MenuPage.stream_revision)
                )
            )


@pytest.fixture
def venues(
    committed_menu_sessions: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> _Venues:
    return _Venues(committed_menu_sessions, tmp_path, monkeypatch)


_T1 = _NOW + timedelta(minutes=1)


def _rows(session: Session, page_id: int) -> list[tuple[str, str | None, int, Decimal]]:
    """(item, variant label, amount, confidence) of a page's prices."""
    out = []
    for price in session.scalars(
        select(PriceObservation).where(PriceObservation.page_id == page_id)
    ):
        variant = session.get(MenuVariant, price.variant_id) if price.variant_id else None
        item_id = variant.item_id if variant else price.item_id
        item = session.get(MenuItem, item_id)
        assert item is not None and price.amount_minor is not None
        out.append(
            (
                str(item.name),
                variant.label if variant else None,
                price.amount_minor,
                price.confidence,
            )
        )
    return sorted(out)


def test_a_truncated_bundle_fails_its_page_and_the_run_goes_on(venues: _Venues) -> None:
    # review R7: removing eight bytes from one gzip file let EOFError escape and stop the run
    damaged, sound = venues.add("Damaged"), venues.add("Sound")
    venues.resolve()
    venues.fetch({damaged: _MENU, sound: _MENU.replace("Queso", "Guacamole")}, at=_T1)
    files = sorted(venues.tmp_path.glob("var/replay/menu-page/*/*/*.json.gz"))
    assert len(files) == 2  # noqa: PLR2004
    by_url = {gzip.decompress(f.read_bytes()).count(damaged.encode()) > 0: f for f in files}
    victim = by_url[True]
    original = victim.read_bytes()
    victim.write_bytes(original[:-8])

    report = venues.extract(_Server())

    assert (report.due, report.extracted, report.aborted) == (2, 1, False)
    assert report.failed == {"bundle_unreadable": 1}
    assert venues.pages(damaged) == [] and len(venues.pages(sound)) == 1
    assert victim.read_bytes() == original[:-8], "the damaged file stays for restoration"

    victim.write_bytes(original)  # restored from a backup: the page is still due
    again = venues.extract(_Server())
    assert (again.due, again.extracted, again.failed) == (1, 1, {})
    assert len(venues.pages(damaged)) == 1


def test_extraction_writes_an_llm_page_with_checkable_evidence_and_reruns_idempotently(
    venues: _Venues,
) -> None:
    gers = venues.add("Kerbey Lane")
    venues.resolve()
    venues.fetch({gers: _MENU}, at=_T1)
    server = _Server()

    report = venues.extract(server)

    assert (report.due, report.extracted, report.failed, report.aborted) == (1, 1, {}, False)
    assert report.due_by_reason == {"new": 1}
    assert report.rows == {"llm:accept": 4}
    assert (report.items_written, report.prices_written, report.empty) == (3, 4, 0)
    assert (report.chunks, report.jsonld_pages, report.reused_outputs) == (1, 0, 0)
    (page,) = venues.pages(gers)
    assert (page.source_kind, page.operation, page.stream_revision) == ("llm", "initial", 1)
    assert page.method == "menu-pipeline" and page.method_version == report.method_version
    assert page.confidence == Decimal("0.9123") and page.subject_kind == "organization"
    with venues.factory() as session:
        assert _rows(session, page.id) == [
            ("Carne Asada Taco", None, 350, PRICE_CONFIDENCE),
            ("Horchata", "Large", 350, PRICE_CONFIDENCE),
            ("Horchata", "Small", 250, PRICE_CONFIDENCE),
            ("Queso", None, 600, PRICE_CONFIDENCE),
        ]
        sections = sorted(
            (s.name, s.source_native_key)
            for s in session.scalars(select(MenuSection).where(MenuSection.page_id == page.id))
        )
        assert [name for name, _ in sections] == ["Drinks", "Tacos"]
        assert all(
            key and key.startswith(f"v{page.source_record_version_id}:") for _, key in sections
        )
        # every Capture-targeted locator is checkable from the Version's bundle alone
        capture = session.scalar(
            select(Capture)
            .join(Evidence, Evidence.capture_id == Capture.id)
            .join(EvidenceLink, EvidenceLink.evidence_id == Evidence.id)
            .where(EvidenceLink.page_id == page.id)
            .limit(1)
        )
        assert capture is not None and capture.bundle_path is not None
        bundle = BundleStore(venues.tmp_path).read(capture.bundle_path)
        spans = session.scalars(
            select(Evidence)
            .join(EvidenceLink, EvidenceLink.evidence_id == Evidence.id)
            .where(EvidenceLink.page_id == page.id, Evidence.capture_id.is_not(None))
        ).all()
        assert {excerpt(bundle, e.locator) for e in spans} >= {"Tacos", "Queso", "$6.00", "$2.50"}
        # version-local native keys (N1): the prices enumerate for Gold, one target each
        requests = [
            r
            for r in enumerate_current_requests(session, effective_instant=datetime.now(UTC))
            if r.source_record_id == page.source_record_id
        ]
        assert len(requests) == 4
        assert all(r.target.native_path[0][0] == "section" for r in requests)

    again = venues.extract(server)
    assert (again.due, again.extracted) == (0, 0) and again.up_to_date >= 1
    assert len(server.bodies) == 1  # no model call on the re-run
    assert len(venues.pages(gers)) == 1
    assert list(venues.tmp_path.glob("var/replay/menu-extract/*/*.json.gz"))


def _stored(venues: _Venues, gers: str) -> dict[str, int]:
    """The record's Versions, Menu pages and price observations, and its URL's Captures."""
    pages = [p.id for p in venues.pages(gers)]
    with venues.factory() as session:
        return {
            "versions": session.scalar(
                select(func.count())
                .select_from(SourceRecordVersion)
                .join(SourceRecord, SourceRecord.id == SourceRecordVersion.source_record_id)
                .where(SourceRecord.external_key == gers)
            )
            or 0,
            "pages": len(pages),
            "prices": session.scalar(
                select(func.count())
                .select_from(PriceObservation)
                .where(PriceObservation.page_id.in_(pages))
            )
            or 0,
            "captures": session.scalar(
                select(func.count())
                .select_from(Capture)
                .join(SourceEndpoint, SourceEndpoint.id == Capture.source_endpoint_id)
                .where(SourceEndpoint.canonical_uri == venues.menus[gers])
            )
            or 0,
        }


def test_a_rerun_against_unchanged_pages_adds_no_observation_and_no_extraction(
    venues: _Venues,
) -> None:
    """ROADMAP Phase 6 "done when" (ADR-0030 Amendment 1 A5): a re-run against an unchanged
    site writes no Version, Menu page or price observation and calls no model. Its re-read
    is replayed from the stored bundle (no network) and is the freshness signal (A3); the
    run's newly extracted page is the spot check's only candidate (A4)."""
    gers = venues.add("Kerbey Lane")
    venues.resolve()
    url = venues.menus[gers]
    first_started = datetime.now(UTC)
    venues.fetch({gers: _MENU}, at=_T1)
    server = _Server()
    model = model_tag(load_manifest()[EXTRACTION_MODEL])
    scorer = _Scorer(name=VERIFIER_NAME)
    assert venues.extract(server, model=model, scorer=scorer).extracted == 1
    first_ended = datetime.now(UTC)
    stored = _stored(venues, gers)
    (page,) = venues.pages(gers)

    # The re-run: past the refetch window, the same bytes, read back from the replay bundle.
    later = _T1 + REFETCH_WINDOW
    with venues.factory() as session:
        capture = session.scalar(
            select(Capture)
            .join(SourceRecordVersion, SourceRecordVersion.capture_id == Capture.id)
            .where(SourceRecordVersion.id == page.source_record_version_id)
        )
        assert capture is not None and capture.bundle_path is not None
        body = BundleStore(venues.tmp_path).read(capture.bundle_path).body
        assert body is not None
        replayed = _Pages({url: _page(url, body.decode("utf-8"), at=later)})
        fetched = run_menu_pages(
            session,
            fetcher=replayed,
            verifier=_WordVerifier(),
            bundles=BundleStore(venues.tmp_path),
            now=later,
            on_page=session.commit,
        )
        session.commit()
    rerun = venues.extract(server, model=model, scorer=scorer)

    assert (fetched.fetched, fetched.unchanged) == (1, 1)
    assert (fetched.versions_new, fetched.versions_changed) == (0, 0)
    assert (rerun.due, rerun.extracted, rerun.chunks, rerun.prices_written) == (0, 0, 0, 0)
    assert len(server.bodies) == 1, "no model call on the re-run"
    assert _stored(venues, gers) == stored | {"captures": stored["captures"] + 1}

    # The spot check draws the first pass's page; the re-run extracted nothing new.
    with venues.factory() as session:
        first = spot_check.candidates(session, first_started, first_ended)
        mine = [c for c in first if c.record_key == gers]
        assert [c.page_id for c in mine] == [page.id]
        later_pool = spot_check.candidates(session, first_ended, datetime.now(UTC))
        assert gers not in {c.record_key for c in later_pool}
    packet = venues.tmp_path / "packet"
    manifest = spot_check.write_packet(
        packet,
        run_id="20261210T180002Z",
        seed=1,
        since=first_started,
        until=first_ended,
        pool=mine,
        chosen=mine,
        base_dir=venues.tmp_path,
    )
    assert manifest["pages"][0]["answers"] is True and manifest["candidates"] == 1
    assert "Carne Asada Taco" in (packet / "pages" / f"{page.id}.html").read_text()
    assert evaluate.blocks_of(packet, str(page.id)) == list(
        BundleStore(venues.tmp_path).read(capture.bundle_path).blocks
    ), "the harness scores the blocks production read"
    answers = json.loads(
        (packet / "extract" / "run-20261210T180002Z" / f"{page.id}.json").read_text()
    )
    assert [chunk["raw"] for chunk in answers["chunks"]]
    assert list((packet / "labels").iterdir()) == []

    # Freshness: the venue's newest observation is the unchanged re-read. Gold is rebuilt in a
    # transaction that is rolled back, so no Gold row outlives the test.
    with venues.factory() as session:
        refresh_gold(session, effective_instant=later + timedelta(days=1))
        venue = session.scalar(
            select(Establishment.subject_id).where(
                Establishment.organization_subject_id == page.subject_id
            )
        )
        seen = run_report.observed_at(session)
        session.rollback()
    assert venue is not None and seen[venue] == later


@pytest.mark.parametrize("mode", ["truncate", "sparse", "timeout_once"])
def test_truncated_sparse_and_timed_out_chunks_end_to_end(venues: _Venues, mode: str) -> None:
    gers = venues.add("Veracruz")
    venues.resolve()
    venues.fetch({gers: _MENU}, at=_T1)

    report = venues.extract(_Server(mode=mode))

    assert report.extracted == 1
    expected = {"truncate": (1, 0, 0), "sparse": (0, 1, 0), "timeout_once": (0, 0, 1)}[mode]
    assert (report.truncated_chunks, report.sparse_retries, report.resent_requests) == expected
    # the cut-off last row (Horchata Large) comes back through labelled variant completion
    assert report.rows == {"llm:accept": 4}


def test_version_bump_reinterprets_from_saved_output_and_new_text_is_an_observation(
    venues: _Venues,
) -> None:
    gers = venues.add("Juan in a Million")
    venues.resolve()
    venues.fetch({gers: _MENU}, at=_T1)
    server = _Server()
    venues.extract(server)

    bumped = venues.extract(server, scorer=_Scorer(name="word-v2"))

    assert bumped.due_by_reason == {"reinterpret": 1} and bumped.reused_outputs == 1
    assert len(server.bodies) == 1  # re-validated from the saved answer, no model call
    first, second = venues.pages(gers)
    assert (second.operation, second.stream_revision, second.interpretation_revision) == (
        "correction",
        2,
        2,
    )
    assert second.supersedes_page_id == first.id
    assert second.source_record_version_id == first.source_record_version_id

    later = _T1 + REFETCH_WINDOW + timedelta(minutes=1)
    # above the first heading: [5c] assigns 3 of 4 items, under its gate, so Elote stays
    # Unsectioned
    elote = "<p>Elote</p><p>$4.25</p><h2>Tacos</h2>"
    venues.fetch({gers: _MENU.replace("<h2>Tacos</h2>", elote)}, at=later)
    changed = venues.extract(server, scorer=_Scorer(name="word-v2"))

    assert changed.due_by_reason == {"changed": 1} and changed.chunks == 1
    third = venues.pages(gers)[-1]
    assert (third.operation, third.stream_revision, third.interpretation_revision) == (
        "observation",
        3,
        1,
    )
    assert changed.unsectioned_items == 1  # "Specials" is not printed on the page
    with venues.factory() as session:
        assert ("Elote", None, 425, PRICE_CONFIDENCE) in _rows(session, third.id)
        elote = session.scalar(
            select(MenuItem).where(MenuItem.page_id == third.id, MenuItem.name == "Elote")
        )
        assert elote is not None and elote.source_native_key is None  # Unsectioned: not in Gold


def test_a_changed_page_sends_only_the_chunks_not_answered_word_for_word(
    venues: _Venues,
) -> None:
    """(Amendment 37) The chunks of a changed page that were answered before, text and
    block ids alike, reuse their saved answers; a block inserted on top renumbers every
    line, so all its chunks are sent."""
    gers = venues.add("Kerbey Lane")
    venues.resolve()
    filler = "".join(f"<p>{'Slow-cooked brisket and sides ' * 6}{n}</p>" for n in range(20))
    menu = _MENU.replace("</body>", f"{filler}</body>")
    venues.fetch({gers: menu}, at=_T1)
    server = _Server()
    first = venues.extract(server)
    sent = len(server.bodies)
    assert first.chunks == sent >= 3 and first.reused_chunks == 0
    assert len(list(venues.tmp_path.glob("var/replay/menu-extract/*/chunks/*.json.gz"))) == sent

    later = _T1 + REFETCH_WINDOW + timedelta(minutes=1)
    changed_html = menu.replace("sides 19</p>", "sides 19, now with pickles</p>")
    venues.fetch({gers: changed_html}, at=later)
    changed = venues.extract(server)

    assert changed.due_by_reason == {"changed": 1}
    assert (changed.chunks, changed.reused_chunks) == (1, sent - 1)
    assert len(server.bodies) == sent + 1  # only the last chunk went to the model
    assert changed.rows == {"llm:accept": 4}
    old_page, new_page = venues.pages(gers)
    with venues.factory() as session:
        assert _rows(session, new_page.id) == _rows(session, old_page.id)
    records = [
        json.loads(gzip.decompress(p.read_bytes()))
        for p in venues.tmp_path.glob("var/replay/menu-extract/*/*.json.gz")
    ]
    (reused,) = [r for r in records if any("reused" in c for c in r["chunks"])]
    assert ["reused" in c for c in reused["chunks"]] == [True] * (sent - 1) + [False]

    shifted = later + REFETCH_WINDOW + timedelta(minutes=1)
    venues.fetch({gers: changed_html.replace("<nav>", "<nav>Order online</nav><nav>")}, at=shifted)
    renumbered = venues.extract(server)
    assert (renumbered.chunks, renumbered.reused_chunks) == (sent, 0)
    assert renumbered.rows == {"llm:accept": 4}


def test_5c_files_items_under_the_pages_own_headings(
    venues: _Venues, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(_SECTIONS, "Queso", "Carne Asada Taco")  # a dish named as the section
    gers = venues.add("Veracruz")
    venues.resolve()
    venues.fetch({gers: _MENU}, at=_T1)

    report = venues.extract(_Server())

    assert "resolve-v6" in report.method_version
    assert (report.items_written, report.prices_written, report.unsectioned_items) == (3, 4, 0)
    (page,) = venues.pages(gers)
    with venues.factory() as session:
        filed = sorted(
            (str(section.name), str(item.name))
            for section, item in session.execute(
                select(MenuSection, MenuItem)
                .join(MenuItem, MenuItem.section_id == MenuSection.id)
                .where(MenuSection.page_id == page.id)
            )
        )
        assert filed == [("Drinks", "Horchata"), ("Tacos", "Carne Asada Taco"), ("Tacos", "Queso")]
        capture = session.scalar(
            select(Capture)
            .join(Evidence, Evidence.capture_id == Capture.id)
            .join(EvidenceLink, EvidenceLink.evidence_id == Evidence.id)
            .where(EvidenceLink.page_id == page.id)
            .limit(1)
        )
        assert capture is not None and capture.bundle_path is not None
        bundle = BundleStore(venues.tmp_path).read(capture.bundle_path)
        cited = {
            excerpt(bundle, e.locator)
            for e in session.scalars(
                select(Evidence)
                .join(EvidenceLink, EvidenceLink.evidence_id == Evidence.id)
                .where(EvidenceLink.page_id == page.id, Evidence.capture_id.is_not(None))
            )
        }
        assert {"Tacos", "Drinks"} <= cited  # the sections cite their heading blocks


# (Amendment 29) one card per dish, an h3 title over a price div; the model misses Flautas
_CARD_DISHES = {
    "Enchiladas Suizas": "12.99",
    "Chile Relleno": "11.49",
    "Carne Asada Plate": "15.99",
    "Pollo Loco": "13.49",
    "Caldo de Res": "10.99",
    "Torta Ahogada": "9.49",
}
_CARDS = (
    "<html><body><h1>Menu</h1><p>MENU</p><h2>Platos</h2><div class='menu'>"
    + "".join(
        f'<div class="item"><h3 class="title">{name}</h3><div class="price">${price}</div></div>'
        for name, price in [*_CARD_DISHES.items(), ("Flautas", "8.99")]
    )
    + "</div></body></html>"
)


def test_5d_adds_the_template_line_the_model_missed(
    venues: _Venues, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, price in _CARD_DISHES.items():
        monkeypatch.setitem(_PRICES, name, [(price, None)])
        monkeypatch.setitem(_SECTIONS, name, "Platos")
    gers = venues.add("Jarochos")
    venues.resolve()
    venues.fetch({gers: _CARDS}, at=_T1)

    report = venues.extract(_Server())

    assert report.template == {
        "gated": 1,
        "added": 1,
        "dropped": 0,
        "renamed": 0,
        "attached": 0,
        "duplicates": 0,
    }
    assert report.rows == {"llm:accept": 7}  # the added row, judged again, is accepted
    assert (report.items_written, report.prices_written) == (7, 7)
    (page,) = venues.pages(gers)
    with venues.factory() as session:
        assert ("Flautas", None, 899, PRICE_CONFIDENCE) in _rows(session, page.id)
        flautas = session.scalar(
            select(MenuItem).where(MenuItem.page_id == page.id, MenuItem.name == "Flautas")
        )
        assert flautas is not None and flautas.source_native_key is not None  # under Platos
        capture = session.scalar(
            select(Capture)
            .join(Evidence, Evidence.capture_id == Capture.id)
            .join(EvidenceLink, EvidenceLink.evidence_id == Evidence.id)
            .where(EvidenceLink.page_id == page.id)
            .limit(1)
        )
        assert capture is not None and capture.bundle_path is not None
        bundle = BundleStore(venues.tmp_path).read(capture.bundle_path)
        cited = {
            excerpt(bundle, e.locator)
            for e in session.scalars(
                select(Evidence)
                .join(EvidenceLink, EvidenceLink.evidence_id == Evidence.id)
                .where(EvidenceLink.page_id == page.id, Evidence.capture_id.is_not(None))
            )
        }
        assert {"Flautas", "$8.99"} <= cited  # its name and price cite its own card


_JSONLD = (
    '<script type="application/ld+json">{"@type":"Menu","hasMenuSection":{"@type":"MenuSection",'
    '"name":"Tacos","hasMenuItem":[{"@type":"MenuItem","name":"Queso","offers":{"@type":"Offer",'
    '"price":"6.00","priceCurrency":"USD"}},{"@type":"MenuItem","name":"Queso Fundido","offers":'
    '{"price":"9.00"}}]}}</script>'
)


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        (
            _MENU,
            [
                ("Carne Asada Taco", "", 350),
                ("Horchata", "Large", 350),
                ("Horchata", "Small", 250),
                ("Queso", "", 600),
            ],
        ),
        (
            "<h1>MENU</h1><h2>Specials</h2><div><strong>Elote</strong></div><div>$4.25</div>",
            [("Elote", "", 425)],
        ),
    ],
    ids=["taqueria", "specials"],
)
def test_menu_fixture_from_capture_to_api(
    venues: _Venues,
    monkeypatch: pytest.MonkeyPatch,
    document: str,
    expected: list[tuple[str, str, int]],
) -> None:
    gers = venues.add("Fixture Taqueria")
    url = venues.menus[gers]
    homepage = url.removesuffix("menu")
    routes = {homepage: (200, "<p>Taqueria</p>", "text/html"), url: (200, document, "text/html")}
    with (
        _fetcher(venues.tmp_path, routes, page_check=_WordVerifier()) as fetcher,
        venues.factory.begin() as session,
    ):
        discovery = resolve_urls(
            session, resolver=fetcher, registry={}, decided_at=_NOW, observed_at=_NOW
        )
        assert discovery.menu_urls_found == 1, discovery
    venues.fetch({gers: document}, at=_T1)
    assert venues.extract(_Server()).extracted == 1
    (page,) = venues.pages(gers)
    with venues.factory() as session:
        extracted = [
            (name, variant or "", amount) for name, variant, amount, _ in _rows(session, page.id)
        ]
        assert sorted(extracted) == expected, "extracted menu prices"
        refresh_gold(session, effective_instant=datetime.now(UTC))
        selected = [
            (r.item_name, r.content_name if r.target_kind == "variant" else "", r.amount_minor)
            for r in session.scalars(
                select(CurrentMenu).where(CurrentMenu.source_record_id == page.source_record_id)
            )
        ]
        assert sorted(selected, key=str) == expected, "Gold selected prices"
        venue = session.scalars(
            select(Establishment.subject_id).where(
                Establishment.organization_subject_id == page.subject_id
            )
        ).one()
        monkeypatch.setitem(app.dependency_overrides, get_session, lambda: session)
        with TestClient(app) as client:
            result = client.get(f"/v1/venues/{venue}/menu")
        assert result.status_code == 200
        response = VenueMenuResponse.model_validate(result.json())
        served: list[tuple[str | None, str | None, int | None]] = []
        for menu in response.menus:
            assert menu.source_url == venues.menus[gers]
            for section in menu.sections:
                for item in section.items:
                    served.extend((item.name, "", p.amount_minor) for p in item.prices)
                    for variant in item.variants:
                        served.extend(
                            (item.name, variant.name, p.amount_minor) for p in variant.prices
                        )
        assert sorted(served, key=str) == expected, "published venue prices"


def test_jsonld_stream_beside_llm_and_its_empty_successor(venues: _Venues) -> None:
    gers = venues.add("Taco Deli")
    venues.resolve()
    venues.fetch({gers: _MENU.replace("<body>", "<body>" + _JSONLD)}, at=_T1)

    report = venues.extract(_Server())

    assert report.jsonld_pages == 1
    # "Queso Fundido" isn't printed on the page: the validator rejects it
    assert report.rows["jsonld:accept"] == 1 and report.rows["jsonld:reject:name_not_grounded"] == 1
    jsonld = next(p for p in venues.pages(gers) if p.source_kind == "jsonld")
    assert jsonld.method_version == "jsonld-v2;validator-v16;segment-v2;word-v1"
    with venues.factory() as session:
        assert _rows(session, jsonld.id) == [("Queso", None, 600, PRICE_CONFIDENCE)]
        refresh_gold(session, effective_instant=datetime.now(UTC))
        assert session.scalars(
            select(CurrentMenu.amount_minor).where(CurrentMenu.price_page_id == jsonld.id)
        ).all() == [600]

    # JSON-LD gone with identical visible text: an empty successor, so its prices stop being current
    later = _T1 + REFETCH_WINDOW + timedelta(minutes=1)
    venues.fetch({gers: _MENU}, at=later)
    replay = venues.extract(_Server())
    assert replay.reused_outputs == 1 and replay.chunks == 0
    heads = [p for p in venues.pages(gers) if p.source_kind == "jsonld"]
    assert [p.operation for p in heads] == ["initial", "observation"]
    with venues.factory() as session:
        assert session.scalar(select(func.count()).where(MenuItem.page_id == heads[-1].id)) == 0
        refresh_gold(session, effective_instant=datetime.now(UTC))
        assert (
            session.scalar(
                select(func.count())
                .select_from(CurrentMenu)
                .where(CurrentMenu.price_page_id == jsonld.id)
            )
            == 0
        )


def test_a_page_with_nothing_extracted_writes_an_empty_llm_page(venues: _Venues) -> None:
    gers = venues.add("Empty Plate")
    venues.resolve()
    venues.fetch({gers: "<html><body><h1>MENU</h1><p>Opening soon.</p></body></html>"}, at=_T1)

    report = venues.extract(_Server())

    assert (report.extracted, report.empty, report.items_written) == (1, 1, 0)
    (page,) = venues.pages(gers)
    assert page.source_kind == "llm"
    assert venues.extract(_Server()).due == 0  # done at this pipeline version


def test_flagged_page_gets_the_lower_price_confidence(venues: _Venues) -> None:
    gers = venues.add("Home Slice")
    venues.resolve()
    flagged = _MENU.replace("<p>$2.50/Small</p><p>$3.50/Large</p>", "<p>$2.50 | $3.50</p>")
    venues.fetch({gers: flagged}, at=_T1)

    report = venues.extract(_Server())

    assert report.flagged == 1
    (page,) = venues.pages(gers)
    with venues.factory() as session:
        confidences = {c for *_, c in _rows(session, page.id)}
    assert confidences == {FLAGGED_PRICE_CONFIDENCE}


def test_a_resolved_price_gets_its_own_confidence_reason_and_run_share(venues: _Venues) -> None:
    gers = venues.add("Catfish Shack")
    venues.resolve()
    catfish = _MENU.replace("</body>", "<p>3/6 Catfish Dinner</p><p>$9.95/$17.99</p></body>")
    venues.fetch({gers: catfish}, at=_T1)

    report = venues.extract(_Server())

    # "3" / "6" are read from the name, not printed with the prices: [5b] grounds them
    assert report.rows["llm:accept:resolved_name_pair"] == 2
    assert report.rows["llm:accept"] == 4
    (shares,) = report.pages
    assert (shares.priced, shares.resolved, shares.downgraded) == (6, 2 / 6, 0.0)
    assert shares.flagged and report.flagged == 1  # "$9.95/$17.99" is an unlabeled run
    (page,) = venues.pages(gers)
    with venues.factory() as session:
        rows = _rows(session, page.id)
    assert ("3/6 Catfish Dinner", "3", 995, RESOLVED_PRICE_CONFIDENCE) in rows
    assert ("3/6 Catfish Dinner", "6", 1799, RESOLVED_PRICE_CONFIDENCE) in rows
    assert ("Queso", None, 600, FLAGGED_PRICE_CONFIDENCE) in rows
    assert RESOLVED_PRICE_CONFIDENCE < FLAGGED_PRICE_CONFIDENCE < PRICE_CONFIDENCE
    assert "resolve-v6" in page.method_version


def test_run_report_lists_pages_outside_the_tuning_range() -> None:
    inside = PageShares("a", priced=10, downgraded=0.1, resolved=0.0, flagged=False)
    resolved_many = PageShares(
        "b", priced=10, downgraded=0.1, resolved=TUNING_RESOLVED_SHARE_MAX + 0.1, flagged=True
    )
    tiny = PageShares("c", priced=TUNING_MIN_ROWS - 1, downgraded=1.0, resolved=1.0, flagged=False)
    report = ExtractionReport(pages=[inside, resolved_many, tiny])
    summary = report.summary()
    assert "pages" not in summary
    assert summary["pages_with_resolved_rows"] == 2
    assert summary["outside_tuning_range"] == [
        {
            "key": "b",
            "priced": 10,
            "downgraded": 0.1,
            "resolved": round(resolved_many.resolved, 3),
            "flagged": True,
        }
    ]


def test_failed_pages_stay_due_and_repeated_failures_stop_the_run(venues: _Venues) -> None:
    menus = {venues.add(f"Cafe {i}"): _MENU for i in range(4)}
    venues.resolve()
    venues.fetch(menus, at=_T1)

    report = venues.extract(_Server(mode="error"))

    assert report.aborted and report.failed == {"chunk_failed": 3}
    assert report.extracted == 0 and report.attempted == 3
    assert all(venues.pages(g) == [] for g in menus)

    retry = venues.extract(_Server(), limit=2)
    assert (retry.due, retry.attempted, retry.extracted, retry.aborted) == (4, 2, 2, False)


def test_a_failed_page_keeps_its_answered_chunks(venues: _Venues) -> None:
    gers = venues.add("Two Chunk Cafe")
    venues.resolve()
    items = "".join(
        f"<li>House plate number {i} with rice and beans ${i}.50</li>" for i in range(5, 95)
    )
    venues.fetch({gers: _MENU.replace("</body>", f"<ul>{items}</ul></body>")}, at=_T1)

    class _FailsLastChunk(_Server):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            if b"number 94 " in request.content:
                return httpx.Response(500)
            return super().__call__(request)

    failed = venues.extract(_FailsLastChunk())
    assert (failed.failed, failed.extracted) == ({"chunk_failed": 1}, 0)
    assert venues.pages(gers) == []

    retry = venues.extract(_Server())
    assert (retry.extracted, retry.chunks) == (1, 1)  # only the chunk that failed
    assert retry.reused_chunks >= 1


def test_a_no_model_run_leaves_pages_due_and_does_not_stop(venues: _Venues) -> None:
    menus = {venues.add(f"Cafe {i}"): _MENU for i in range(4)}
    venues.resolve()
    venues.fetch(menus, at=_T1)
    no_model = extraction.NoModel()

    report = venues.extract(None, no_model=no_model)

    assert not report.aborted and report.failed == {"chunk_failed": 4}
    assert (report.attempted, report.extracted, report.chunks) == (4, 0, 0)
    assert no_model.refused >= 4
    assert all(venues.pages(g) == [] for g in menus)

    with_model = venues.extract(_Server())
    assert (with_model.due, with_model.extracted, with_model.aborted) == (4, 4, False)


def test_scope_not_eligible_is_counted_and_retried(
    venues: _Venues, monkeypatch: pytest.MonkeyPatch
) -> None:
    gers = venues.add("Bouldin Creek")
    venues.resolve()
    venues.fetch({gers: _MENU}, at=_T1)
    original = menu_writes.write_page

    def not_eligible(*args: Any, **kwargs: Any) -> Any:
        raise SubjectNotEligibleError("not yet")

    monkeypatch.setattr("apps.menu_pipeline.extraction.write_page", not_eligible)
    report = venues.extract(_Server())
    assert (report.scope_not_eligible, report.extracted) == (1, 0)
    assert venues.pages(gers) == []

    monkeypatch.setattr("apps.menu_pipeline.extraction.write_page", original)
    again = venues.extract(_Server())
    assert (again.due, again.extracted, again.reused_outputs) == (1, 1, 1)


def test_structured_reader_upgrade_replays_empty_result(
    venues: _Venues, monkeypatch: pytest.MonkeyPatch
) -> None:
    gers = venues.add("Empty Structured Stream")
    venues.resolve()
    venues.fetch({gers: _MENU.replace("<body>", "<body>" + _JSONLD)}, at=_T1)
    with monkeypatch.context() as old:
        old.setattr(extraction, "JSONLD_VERSION", "jsonld-v1")
        old.setattr(extraction, "menu_items", lambda _: [])
        assert venues.extract(_Server()).jsonld_pages == 0
    replay = venues.extract(_Server())
    assert (replay.jsonld_pages, replay.reused_outputs, replay.chunks) == (1, 1, 0)
    assert venues.extract(_Server()).due == 0


def test_corrupt_answers_recover_without_interrupting_other_pages(venues: _Venues) -> None:
    first = venues.add("Corrupt Cache Cafe")
    second = venues.add("Healthy Cache Cafe")
    venues.resolve()
    venues.fetch({first: _MENU, second: _MENU.replace("Queso", "Elote")}, at=_T1)
    store = OutputStore(venues.tmp_path)
    version = PipelineVersion("test-model@0123456789ab", "word-v1")
    blocks = segment(_MENU)
    digest = text_hash(blocks)
    store.write(version.extractor, digest, [{"raw": "{}"}])
    (path,) = store.folder(version.extractor).glob("*.json.gz")
    path.write_bytes(path.read_bytes()[:8])
    text = chunks(blocks)[0]
    store.write_chunk(version.extractor, text, {"raw": "{}"}, page_text_hash=digest)
    (path,) = (path.parent / "chunks").glob("*.json.gz")
    record = json.loads(gzip.decompress(path.read_bytes()))
    record["key"] = "wrong"
    path.write_bytes(gzip.compress(json.dumps(record).encode()))
    report = venues.extract(_Server())
    assert report.extracted == 2 and not report.failed
    assert len(list(store.folder(version.extractor).rglob("*.corrupt"))) == 2
