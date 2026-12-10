"""《榆岸晚报》航班栏校样查题的领域规则。

业务背景（榆影报库重录航班栏）：

* 一天 24 个版面，每版各留一张正刊底片与一张增刊底片，共 48 帧、48 张原题校样。
* 正刊原题题作 ``航班7``（ASCII 数字 7，U+0037）；增刊原题题作 ``航班⑦``
  （带圈数字七，U+2466）。
* 正刊目录题名分四批改录成宽字 ``航班７``（全角数字七，U+FF17），每批 6 版。
* 旧的裸串匹配不认宽字，48 张原题校样能查对的数量随四批改录由 48 一路跌到 24
  （只剩题名为带圈 ``航班⑦`` 的 24 张增刊校样）。

修复要点是**选择性归并**：只把全角/半角宽度形式（``７`` U+FF17 → ``7``）折成
同一键，绝不能像 ``unicodedata.normalize("NFKC")`` 那样把带圈的 ``⑦`` 也折成
``7``——否则 ``航班7`` 会误认增刊帧，``航班⑦`` 也会串到正刊。

本模块只依赖标准库，所有函数都是无副作用的纯领域规则，便于四人并发核校与单测。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
import re
import time
from typing import Any, Iterable, Sequence

# ---------------------------------------------------------------------------
# 题名常量与字符归并
# ---------------------------------------------------------------------------

PAPER = "elm-evening"          # 《榆岸晚报》在目录中的报纸代码
DEFAULT_ISSUE = "2026-12-10"  # 本次重录的报期（任务当天）
PAGE_COUNT = 24                # 一天 24 个版面
BATCH_COUNT = 4                # 正刊分四批改录
BATCH_SIZE = PAGE_COUNT // BATCH_COUNT  # 每批 6 版

REGULAR_TITLE = "航班7"        # 正刊原题（ASCII 7）
SUPPLEMENT_TITLE = "航班⑦"     # 增刊原题（带圈 ⑦ U+2466）
WIDE_REGULAR_TITLE = "航班７"   # 正刊四批改录后的宽字题名（全角 ７ U+FF17）

CIRCLED_SEVEN = "⑦"
FULLWIDTH_SEVEN = "７"
ASCII_SEVEN = "7"

EDITION_REGULAR = "flight-regular"
EDITION_SUPPLEMENT = "flight-supplement"
EDITION_LABELS = {EDITION_REGULAR: "正刊", EDITION_SUPPLEMENT: "增刊"}
VARIANT_BY_EDITION = {EDITION_REGULAR: "regular", EDITION_SUPPLEMENT: "supplement"}


def fold_width(text: str) -> str:
    """把全角 ASCII 宽度形式折成半角，但保留带圈数字等兼容字符的独立语义。

    ``U+FF01..U+FF5E`` 是全角 ASCII 可打印区，与半角相差 ``0xFEE0``；
    ``U+3000`` 是表意文字空格。注意 ``⑦``（U+2466）不在宽度区，因此不会被
    折成 ``7``——这正是“带圈原题只认增刊帧”的关键。
    """
    if not isinstance(text, str):
        return text  # type: ignore[return-value]
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        elif code == 0x3000:
            out.append(" ")
        else:
            out.append(ch)
    return "".join(out)


def title_key(title: Any) -> str:
    """题名匹配键：宽度归并 + 大小写折叠 + 首尾空白清理。

    带圈字符保持原样，所以 ``title_key("航班⑦") == "航班⑦"`` 与
    ``title_key("航班7") == "航班7"`` 永不相等。
    """
    if title is None:
        return ""
    return fold_width(str(title)).strip().casefold()


def title_matches(needle: Any, title: Any) -> bool:
    """查询题名片段 ``needle`` 是否命中目录题名 ``title``。

    与旧检索引擎的子串语义一致，但比较的是宽度安全的匹配键。
    """
    key_needle = title_key(needle)
    key_title = title_key(title)
    return bool(key_needle) and key_needle in key_title


# 借阅签上的括号备注，兼容全角（）与半角 ()。
_PAREN_NOTE = re.compile(r"^\s*(?P<base>.*?)\s*[（(](?P<note>[^（）()]*)[）)]\s*$")
_CIRCLE_NOTE = re.compile(r"外圈|圈痕|圆圈")
_UNCLEAR_NOTE = re.compile(r"不清|难辨|模糊|未辨|无法辨认|存疑")


@dataclass(frozen=True)
class SlipParse:
    raw: str
    base_title: str
    annotation: str
    circle_unclear: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_slip_text(raw: Any) -> SlipParse:
    """解析借阅签原文，例如 ``航班7（外圈不清）``。

    括号里的“外圈不清”是实物鉴定备注，不是题名的一部分：签面著录的原题仍是
    括号前的 ``航班7``。备注是否提示圈痕存疑会被结构化保留，但不会把查询
    改写成带圈题名，也不会把结果标成“待核”。
    """
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("借阅签题名不能为空")
    text = raw.strip()
    match = _PAREN_NOTE.match(text)
    if match:
        base = match.group("base").strip()
        note = match.group("note").strip()
    else:
        base, note = text, ""
    if not base:
        raise ValueError("借阅签缺少括号前的原题题名")
    circle_unclear = bool(note and _CIRCLE_NOTE.search(note) and _UNCLEAR_NOTE.search(note))
    # 备注写法可能整句就是“外圈不清”，上面的组合已覆盖；再宽松兜底一次。
    if not circle_unclear and "外圈不清" in text:
        circle_unclear = True
    return SlipParse(raw=text, base_title=base, annotation=note, circle_unclear=circle_unclear)


def parse_slip_request(payload: Any) -> tuple[str, int | None, str, str | None]:
    """从多种借阅签 JSON 形态中取出 (签文, 版面, 报期, 签号)。"""
    if isinstance(payload, str):
        return payload, None, DEFAULT_ISSUE, None
    if not isinstance(payload, dict):
        raise ValueError("借阅签必须是 JSON 对象或题名字符串")
    raw = payload.get("raw") or payload.get("text") or payload.get("slip") or payload.get("title")
    if raw is None:
        raise ValueError("借阅签缺少 raw/text/title 题名")
    page = payload.get("page", payload.get("版面"))
    if page is not None:
        if type(page) is not int or not 1 <= page <= PAGE_COUNT * 10:
            raise ValueError("借阅签版面必须是正整数")
    issue = payload.get("issue") or payload.get("期") or DEFAULT_ISSUE
    if not isinstance(issue, str) or not issue.strip():
        raise ValueError("借阅签报期不能为空")
    slip_id = payload.get("slip_id") or payload.get("签号")
    if slip_id is not None and not isinstance(slip_id, str):
        raise ValueError("借阅签号必须是字符串")
    return str(raw), page, issue.strip(), slip_id


# ---------------------------------------------------------------------------
# 目录帧与校样
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FlightFrame:
    """一张版面底片（正刊或增刊）在航班目录中的帧记录。"""

    frame_id: str
    issue: str
    page: int
    edition: str
    variant: str           # regular / supplement
    edition_label: str     # 正刊 / 增刊
    original_title: str    # 原题校样上的题字（从不改录）
    catalog_title: str     # 当前目录著录题名（正刊已为宽字）
    reel: str              # 卷号（库员开卷依据）
    frame_ref: str         # 卷内帧号，形如 R707-001
    volume_no: int         # 全期 48 卷的顺序号（正刊奇数、增刊偶数）
    batch: int | None = None
    state: str = "indexed"

    def to_record(self) -> dict[str, Any]:
        """转换成主检索引擎 evaluate 可消费的 page 记录形状。"""
        return {
            "id": self.frame_id,
            "kind": "page",
            "paper": PAPER,
            "issue": self.issue,
            "edition": self.edition,
            "page": self.page,
            "frame": self.frame_ref,
            "sequence": self.sequence_no(),
            "state": self.state,
            "heading": self.catalog_title,
            "priority": 1,
            # 航班栏专属元数据（主引擎会忽略额外字段）
            "variant": self.variant,
            "edition_label": self.edition_label,
            "original_title": self.original_title,
            "title_key": title_key(self.catalog_title),
            "reel_no": self.reel,
            "volume_no": self.volume_no,
            "recording_batch": self.batch,
        }

    def sequence_no(self) -> int:
        # 正刊先于增刊、版面升序，给主目录一个稳定的更正序号。
        return self.page * 2 - (1 if self.variant == "regular" else 0)


@dataclass(frozen=True)
class Proof:
    """一张原题校样：按原题应查对到唯一一张底片帧。"""

    proof_id: str
    issue: str
    page: int
    edition: str
    variant: str
    title: str                     # 原题题名
    expected_frame_id: str
    expected_reel: str
    expected_frame_ref: str
    batch: int | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _compact_issue(issue: str) -> str:
    digits = re.sub(r"\D", "", issue)
    return digits or issue


def frame_identity(issue: str, page: int, variant: str) -> tuple[str, str, str, str, int]:
    """返回 (frame_id, edition, reel, frame_ref, volume_no)。"""
    stamp = _compact_issue(issue)
    if variant == "regular":
        edition = EDITION_REGULAR
        reel = f"R7{page:02d}"          # 正刊第 p 版卷 R701..R724
        volume_no = 2 * page - 1
        batch = (page - 1) // BATCH_SIZE + 1
    elif variant == "supplement":
        edition = EDITION_SUPPLEMENT
        reel = f"R8{page:02d}"          # 增刊第 p 版卷 R801..R824
        volume_no = 2 * page
        batch = None
    else:
        raise ValueError(f"unknown flight variant: {variant}")
    frame_id = f"FLT-{stamp}-P{page:02d}-{'REG' if variant == 'regular' else 'SUP'}"
    frame_ref = f"{reel}-001"
    return frame_id, edition, reel, frame_ref, volume_no


def build_catalog(issue: str = DEFAULT_ISSUE,
                  pages: int = PAGE_COUNT,
                  batches: int = BATCH_COUNT,
                  rerecorded: bool = True) -> list[FlightFrame]:
    """构造本期 24×2=48 张底片。

    ``rerecorded=True``（默认）表示正刊已按四批全部改录成宽字 ``航班７``，
    即任务开始时的“坏状态”；``rerecorded=False`` 表示改录前的原题著录状态。
    """
    if type(pages) is not int or not 1 <= pages <= 200:
        raise ValueError("版面数必须是正整数")
    if type(batches) is not int or not 1 <= batches <= pages or pages % batches:
        raise ValueError("批次数必须能整除版面数")
    batch_size = pages // batches
    frames: list[FlightFrame] = []
    for page in range(1, pages + 1):
        for variant, original_title in (("regular", REGULAR_TITLE),
                                        ("supplement", SUPPLEMENT_TITLE)):
            frame_id, edition, reel, frame_ref, volume_no = frame_identity(issue, page, variant)
            if variant == "regular":
                batch = (page - 1) // batch_size + 1
                catalog_title = WIDE_REGULAR_TITLE if rerecorded else REGULAR_TITLE
            else:
                batch = None
                catalog_title = SUPPLEMENT_TITLE
            frames.append(FlightFrame(
                frame_id=frame_id, issue=issue, page=page, edition=edition,
                variant=variant, edition_label=EDITION_LABELS[edition],
                original_title=original_title, catalog_title=catalog_title,
                reel=reel, frame_ref=frame_ref, volume_no=volume_no, batch=batch,
            ))
    return frames


def build_proofs(frames: Sequence[FlightFrame] | None = None,
                 issue: str = DEFAULT_ISSUE) -> list[Proof]:
    """从 48 张底片生成 48 张原题校样（每张校样的题字取原题）。"""
    if frames is None:
        frames = build_catalog(issue)
    proofs: list[Proof] = []
    for frame in frames:
        proofs.append(Proof(
            proof_id=f"PRF-{frame.frame_id.removeprefix('FLT-')}",
            issue=frame.issue, page=frame.page, edition=frame.edition,
            variant=frame.variant, title=frame.original_title,
            expected_frame_id=frame.frame_id, expected_reel=frame.reel,
            expected_frame_ref=frame.frame_ref, batch=frame.batch,
        ))
    return proofs


def build_engine_records(issue: str = DEFAULT_ISSUE) -> list[dict[str, Any]]:
    """供主检索服务 ``search`` 使用的引擎兼容记录（48 条）。"""
    return [frame.to_record() for frame in build_catalog(issue)]


# ---------------------------------------------------------------------------
# 索引与查题
# ---------------------------------------------------------------------------


class FlightIndex:
    """只读、线程安全的航班帧索引（四人并发核校时共享同一实例）。"""

    def __init__(self, frames: Sequence[FlightFrame]):
        self.frames: tuple[FlightFrame, ...] = tuple(sorted(
            frames, key=lambda f: (f.issue, f.page, 0 if f.variant == "regular" else 1)))
        self._by_key: dict[str, list[FlightFrame]] = {}
        self._by_slot: dict[tuple[str, int], list[FlightFrame]] = {}
        self._by_id: dict[str, FlightFrame] = {}
        for frame in self.frames:
            self._by_key.setdefault(title_key(frame.catalog_title), []).append(frame)
            self._by_slot.setdefault((frame.issue, frame.page), []).append(frame)
            self._by_id[frame.frame_id] = frame

    @classmethod
    def from_records(cls, records: Iterable[dict[str, Any]]) -> "FlightIndex":
        frames = [FlightFrame(
            frame_id=r["id"], issue=r["issue"], page=int(r["page"]),
            edition=r["edition"], variant=r.get("variant") or (
                "regular" if r["edition"] == EDITION_REGULAR else "supplement"),
            edition_label=r.get("edition_label") or EDITION_LABELS.get(r["edition"], r["edition"]),
            original_title=r.get("original_title", r.get("heading", "")),
            catalog_title=r.get("heading", r.get("catalog_title", "")),
            reel=r.get("reel_no") or str(r.get("frame", "")).split("-")[0],
            frame_ref=r.get("frame", ""), volume_no=int(r.get("volume_no", 0) or 0),
            batch=r.get("recording_batch"), state=r.get("state", "indexed"),
        ) for r in records if r.get("kind", "page") == "page"]
        return cls(frames)

    def get(self, frame_id: str) -> FlightFrame | None:
        return self._by_id.get(frame_id)

    def lookup(self, title: str, *, issue: str | None = None,
               page: int | None = None, edition: str | None = None,
               variant: str | None = None) -> list[FlightFrame]:
        """按原题查帧。匹配键只做宽度归并，带圈字符严格区分。

        先走 ``title_key`` 精确桶（热路径），再用宽度安全的子串匹配补齐题名
        带追加说明/改写的帧；两路结果按 frame_id 去重。带圈差异始终由匹配键
        保证，``航班7`` 不会命中 ``航班⑦``。
        """
        key = title_key(title)

        def accepts(frame: FlightFrame) -> bool:
            if issue is not None and frame.issue != issue:
                return False
            if page is not None and frame.page != page:
                return False
            if edition is not None and frame.edition != edition:
                return False
            if variant is not None and frame.variant != variant:
                return False
            return True

        candidates = [frame for frame in self._by_key.get(key, ()) if accepts(frame)]
        seen = {frame.frame_id for frame in candidates}
        for frame in self.frames:
            if frame.frame_id in seen or not accepts(frame):
                continue
            if title_matches(title, frame.catalog_title):
                candidates.append(frame)
                seen.add(frame.frame_id)
        candidates.sort(key=lambda f: (f.page, 0 if f.variant == "regular" else 1))
        return candidates

    def slot(self, issue: str, page: int) -> list[FlightFrame]:
        return list(self._by_slot.get((issue, page), ()))


def build_index(frames: Sequence[FlightFrame]) -> FlightIndex:
    return FlightIndex(frames)


def frame_evidence(frame: FlightFrame, query_title: str) -> dict[str, Any]:
    """生成单帧命中依据，说明是精确命中还是宽字归并命中。"""
    query_key = title_key(query_title)
    record_key = title_key(frame.catalog_title)
    if query_title == frame.catalog_title:
        match = "exact"
    elif fold_width(query_title) == fold_width(frame.catalog_title) and query_title != frame.catalog_title:
        # 原始题名不同，但仅差全角/半角宽度形式（如 7 对 ７）。
        match = "width_fold"
    elif query_key == record_key:
        match = "casefold"
    elif query_key in record_key or record_key in query_key:
        match = "fragment"
    else:
        match = "none"
    return {
        "id": frame.frame_id,
        "frame_id": frame.frame_id,
        "issue": frame.issue,
        "page": frame.page,
        "edition": frame.edition,
        "variant": frame.variant,
        "edition_label": frame.edition_label,
        "reel": frame.reel,
        "volume_no": frame.volume_no,
        "frame": frame.frame_ref,
        "original_title": frame.original_title,
        "catalog_title": frame.catalog_title,
        "title_key": record_key,
        "title_match": match,
        "recording_batch": frame.batch,
        "state": frame.state,
    }


def query_titles(title: str, frames: Sequence[FlightFrame] | FlightIndex | None = None,
                 *, issue: str = DEFAULT_ISSUE, page: int | None = None,
                 edition: str | None = None) -> dict[str, Any]:
    """查题结果：返回命中帧及归一化依据（CLI/HTTP 与测试共用）。"""
    index = frames if isinstance(frames, FlightIndex) else build_index(
        frames if frames is not None else build_catalog(issue))
    hits = index.lookup(title, issue=issue, page=page, edition=edition)
    items = [frame_evidence(f, title) for f in hits if f.state != "withdrawn"]
    return {
        "paper": PAPER,
        "issue": issue,
        "query_title": title,
        "query_title_key": title_key(title),
        "page": page,
        "edition": edition,
        "count": len(items),
        "items": items,
        "circle_strict": True,
        "rule": "全角宽度数字归并为半角；带圈数字不参与归并，带圈原题只认增刊帧。",
    }


# ---------------------------------------------------------------------------
# 校样核对与并发性能
# ---------------------------------------------------------------------------


def verify_proof(index: FlightIndex, proof: Proof) -> dict[str, Any]:
    """核对单张校样：按原题 + 版面应唯一定位到期望帧。"""
    hits = index.lookup(proof.title, issue=proof.issue, page=proof.page)
    active = [f for f in hits if f.state != "withdrawn"]
    matched = next((f for f in active if f.frame_id == proof.expected_frame_id), None)
    if matched is None:
        if not active:
            reason = "按原题查不到任何帧（题名归并失败或目录缺帧）"
        elif len(active) != 1:
            reason = f"按原题命中 {len(active)} 帧，不能唯一查对"
        else:
            reason = f"命中 {active[0].frame_id}，与校样期望 {proof.expected_frame_id} 不一致"
        return {
            "proof_id": proof.proof_id, "issue": proof.issue, "page": proof.page,
            "variant": proof.variant, "edition_label": EDITION_LABELS[proof.edition],
            "original_title": proof.title, "ok": False, "frame_id": None, "reel": None,
            "matched_frame_ids": [f.frame_id for f in active],
            "matched_reels": [f.reel for f in active], "title_match": None, "reason": reason,
        }
    evidence = frame_evidence(matched, proof.title)
    return {
        "proof_id": proof.proof_id, "issue": proof.issue, "page": proof.page,
        "variant": proof.variant, "edition_label": EDITION_LABELS[proof.edition],
        "original_title": proof.title, "ok": True,
        "frame_id": matched.frame_id, "reel": matched.reel,
        "volume_no": matched.volume_no, "frame": matched.frame_ref,
        "matched_frame_ids": [matched.frame_id], "matched_reels": [matched.reel],
        "title_match": evidence["title_match"], "catalog_title": matched.catalog_title,
        "recording_batch": matched.batch, "reason": "查对一致",
    }


def percentile(values: Sequence[float], pct: float = 95.0) -> float:
    """线性插值百分位（与常见 p95 定义一致）；空序列返回 0.0。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    position = (len(ordered) - 1) * (pct / 100.0)
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    fraction = position - low
    return ordered[low] * (1 - fraction) + ordered[high] * fraction


def verify_proof_set(proofs: Sequence[Proof], index: FlightIndex,
                     workers: int = 4) -> dict[str, Any]:
    """四人并发核对一整期 48 张校样，返回逐张结果与整套耗时。

    索引只读且预先构建，工作线程只做字典查找，保证热路径无 IO/锁竞争。
    """
    if type(workers) is not int or workers < 1:
        raise ValueError("并发人数必须是正整数")
    started = time.perf_counter()
    if workers == 1 or len(proofs) <= 1:
        results = [verify_proof(index, proof) for proof in proofs]
    else:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="flight-proof") as pool:
            results = list(pool.map(lambda proof: verify_proof(index, proof), proofs))
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    return summarize_verification(results, elapsed_ms, workers)


def summarize_verification(results: Sequence[dict[str, Any]], elapsed_ms: float,
                          workers: int) -> dict[str, Any]:
    passed = [r for r in results if r["ok"]]
    failed = [r for r in results if not r["ok"]]
    regular = [r for r in results if r.get("variant") == "regular"]
    supplement = [r for r in results if r.get("variant") == "supplement"]
    return {
        "total": len(results),
        "passed": len(passed),
        "failed": len(failed),
        "regular_total": len(regular),
        "regular_passed": sum(1 for r in regular if r["ok"]),
        "supplement_total": len(supplement),
        "supplement_passed": sum(1 for r in supplement if r["ok"]),
        "workers": workers,
        "elapsed_ms": round(elapsed_ms, 6),
        "all_matched": not failed and len(results) > 0,
        "results": list(results),
        "failures": [{"proof_id": r["proof_id"], "reason": r["reason"]} for r in failed],
    }


def verify_all(issue: str = DEFAULT_ISSUE, *, workers: int = 4,
               frames: Sequence[FlightFrame] | None = None) -> dict[str, Any]:
    """便捷入口：构建本期目录+校样并并发核对。"""
    frames = list(frames) if frames is not None else build_catalog(issue)
    proofs = build_proofs(frames, issue)
    return verify_proof_set(proofs, build_index(frames), workers=workers)


def measure_set_latency(issue: str = DEFAULT_ISSUE, *, rounds: int = 101,
                        workers: int = 4) -> dict[str, Any]:
    """重复整套 48 张核对，统计整套耗时的 p50/p95/max（毫秒）。

    验收线：四人并发时整套校样耗时的 95 分位不超过 60 毫秒。
    """
    if type(rounds) is not int or rounds < 1:
        raise ValueError("轮数必须是正整数")
    frames = build_catalog(issue)
    proofs = build_proofs(frames, issue)
    index = build_index(frames)  # 目录固定，索引只建一次
    durations: list[float] = []
    last = None
    for _ in range(rounds):
        last = verify_proof_set(proofs, index, workers=workers)
        durations.append(last["elapsed_ms"])
    p95 = percentile(durations, 95)
    return {
        "issue": issue, "rounds": rounds, "workers": workers, "proofs": len(proofs),
        "p50_ms": round(percentile(durations, 50), 6),
        "p95_ms": round(p95, 6),
        "max_ms": round(max(durations), 6),
        "min_ms": round(min(durations), 6),
        "limit_ms": 60.0,
        "within_limit": p95 <= 60.0,
        "last_report": {k: v for k, v in last.items() if k != "results"},
        "durations_ms": [round(d, 6) for d in durations],
    }


# ---------------------------------------------------------------------------
# 旧（错误）匹配基线与四批改录的查对数量演进
# ---------------------------------------------------------------------------


def naive_title_match(needle: str, title: str) -> bool:
    """修复前的裸子串 + casefold 匹配（不做宽度归并），仅用于对照演示。"""
    return needle.strip().casefold() in title.casefold()


def match_progression(pages: int = PAGE_COUNT, batches: int = BATCH_COUNT) -> list[dict[str, Any]]:
    """复现“48 张原题校样能查对的从 48 一路减到 24”的全过程。

    第 b 批改录完成后，前 b 批对应的正刊帧题名变为宽字；分别用旧匹配与
    修复后的匹配核对全部 48 张校样。
    """
    batch_size = pages // batches
    base_frames = build_catalog(DEFAULT_ISSUE, pages=pages, batches=batches,
                                rerecorded=False)
    stages: list[dict[str, Any]] = []
    for done in range(batches + 1):
        # 第 done 批已完成：批次号 <= done 的正刊帧改录为宽字，其余保持原题。
        frames = [
            replace(frame, catalog_title=WIDE_REGULAR_TITLE)
            if frame.variant == "regular" and frame.batch is not None and frame.batch <= done
            else frame
            for frame in base_frames
        ]
        proofs = build_proofs(frames)
        index = build_index(frames)
        naive_ok = fixed_ok = 0
        for proof in proofs:
            row = index.get(proof.expected_frame_id)
            assert row is not None
            if naive_title_match(proof.title, row.catalog_title):
                naive_ok += 1
            if verify_proof(index, proof)["ok"]:
                fixed_ok += 1
        rerecorded = done * batch_size
        stages.append({
            "batch_done": done,
            "rerecorded_regular_frames": rerecorded,
            "naive_matched": naive_ok,
            "fixed_matched": fixed_ok,
            "naive_shortfall": len(proofs) - naive_ok,
        })
    return stages


# ---------------------------------------------------------------------------
# 借阅签调卷裁决
# ---------------------------------------------------------------------------

PENDING_STATUS = "pending_verification"   # 库员见到该状态即暂缓
READY_STATUS = "ready"                    # 有明确卷号，库员照单开卷


def resolve_borrow_slip(payload: Any, frames: Sequence[FlightFrame] | FlightIndex | None = None,
                       *, issue: str | None = None) -> dict[str, Any]:
    """把一张借阅签的查题结果翻译成库员今天可执行的调卷单。

    裁决规则（与馆内作业约定一致）：

    * 查询结果带具体卷号且状态为 ``ready`` → 库员开列出的卷；
    * 状态为 ``pending_verification`` → 库员暂缓；
    * 本签签面原题是 ``航班7``，经宽度归并唯一落到**正刊**卷；括号里的
      “外圈不清”是当晚才能鉴定的圈痕备注，只作风险提示，既不把结果标待核
      （否则错过今天唯一班车），也不把带圈增刊卷列入调卷单（否则多开一卷
      磨损脆片）。
    """
    raw, page, parsed_issue, slip_id = parse_slip_request(payload)
    issue = issue or parsed_issue
    parsed = parse_slip_text(raw)
    index = frames if isinstance(frames, FlightIndex) else build_index(
        frames if frames is not None else build_catalog(issue))

    hits = index.lookup(parsed.base_title, issue=issue, page=page)
    hits = [f for f in hits if f.state != "withdrawn"]

    warnings: list[str] = []
    if parsed.circle_unclear:
        warnings.append(
            "借阅签注记“外圈不清”：带圈痕迹当晚才能鉴定；本次按签面著录原题"
            f"“{parsed.base_title}”调对应正刊卷，圈痕鉴定如为增刊题名再按流程换卷。")

    if not hits:
        return {
            "slip_id": slip_id, "raw_slip": raw, "issue": issue, "page": page,
            "parsed_title": parsed.base_title, "annotation": parsed.annotation,
            "circle_unclear": parsed.circle_unclear,
            "circle_authentication": {"state": "unclear" if parsed.circle_unclear else "none",
                                      "verifiable_after": "tonight" if parsed.circle_unclear else None,
                                      "blocks_today": False},
            "status": "not_found", "decision": "manual_search", "defer": False,
            "pending": False, "volumes": [], "pull": [], "candidates": [],
            "warnings": warnings + ["按签面原题未查到在架卷，请改人工查题。"],
            "action_hint": "查无对应卷，需人工处理。",
        }

    pull = [frame_evidence(f, parsed.base_title) for f in hits]
    volumes = [item["reel"] for item in pull]

    # 同版（同版面）的另一卷作为“备选但今天不调”显式列出，供圈痕当晚鉴定后核对。
    alternatives: list[dict[str, Any]] = []
    if page is not None:
        for sibling in index.slot(issue, page):
            if sibling.frame_id not in {f.frame_id for f in hits}:
                sibling_query = (SUPPLEMENT_TITLE if sibling.variant == "supplement"
                                   else REGULAR_TITLE)
                evidence = frame_evidence(sibling, sibling_query)
                if sibling.variant == "supplement":
                    reason = (f"签面原题为“{parsed.base_title}”（不带圈），该卷是增刊，"
                              f"原题作“{SUPPLEMENT_TITLE}”；带圈原题只认增刊帧，"
                              "故本签不调此卷，避免多开一卷磨损脆片。")
                else:
                    reason = (f"该卷为正刊（目录题名“{sibling.catalog_title}”），"
                              f"本签原题“{parsed.base_title}”的查题结果已唯一列出对应正刊卷，"
                              "同版无需重复开卷。")
                evidence["not_pulled_reason"] = reason
                alternatives.append(evidence)

    if page is not None and len(volumes) == 1:
        action_hint = f"今天调 {volumes[0]}（{pull[0]['edition_label']}，第{page}版，1 卷），照卷号开卷即可；不标待核、不增调增刊卷。"
    elif page is None:
        action_hint = (f"签未注版面：按原题“{parsed.base_title}”在 {issue} 期共定位 "
                       f"{len(volumes)} 个正刊卷，需按借阅签版面逐版开卷。")
    else:
        action_hint = f"今天需开 {len(volumes)} 卷：{', '.join(volumes)}。"

    return {
        "slip_id": slip_id,
        "raw_slip": raw,
        "issue": issue,
        "page": page,
        "parsed_title": parsed.base_title,
        "annotation": parsed.annotation,
        "circle_unclear": parsed.circle_unclear,
        "circle_authentication": {
            "state": "unclear" if parsed.circle_unclear else "clear",
            "verifiable_after": "tonight" if parsed.circle_unclear else None,
            "blocks_today": False,
        },
        "status": READY_STATUS,
        "decision": "pull",
        "defer": False,
        "pending": False,
        "volumes": volumes,
        "volume_count": len(volumes),
        "pull": pull,
        "candidates": pull,
        "alternatives_not_pulled": alternatives,
        "warnings": warnings,
        "action_hint": action_hint,
        "librarian_rule": "结果有卷号且 status=ready：开列出的卷；status=pending_verification：暂缓。",
    }


# 便于不同调用习惯引用的别名
normalize_title = title_key
canonicalize_title = title_key
lookup = query_titles
check_proof = verify_proof
check_all_proofs = verify_all
concurrent_verify = verify_proof_set
resolve_slip = resolve_borrow_slip
