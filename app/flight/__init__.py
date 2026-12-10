"""航班栏校样查题工作台。

- ``app.domain.flight`` 是无状态的领域规则（题名归并、查题、并发核校、借阅签裁决）。
- ``app.flight.desk`` 在 SQLite(WAL) 上管理“按期换目录”的多报期目录：
  别期改题留在草稿、本期校样核好后可单独换版、本期题名一变旧校样即失效、
  换目录回执同号重试不新增版次。
- ``app.flight.cli`` 把这些能力接到 ``python3 -m app flight ...``。
"""

from app.domain.flight import (
    BATCH_COUNT,
    BATCH_SIZE,
    DEFAULT_ISSUE,
    EDITION_REGULAR,
    EDITION_SUPPLEMENT,
    PAGE_COUNT,
    REGULAR_TITLE,
    SUPPLEMENT_TITLE,
    WIDE_REGULAR_TITLE,
    FlightIndex,
    FlightFrame,
    Proof,
    build_catalog,
    build_index,
    build_proofs,
    fold_width,
    measure_set_latency,
    parse_slip_text,
    percentile,
    query_titles,
    resolve_borrow_slip,
    title_key,
    title_matches,
    verify_all,
    verify_proof,
    verify_proof_set,
)
from app.flight.desk import FlightDesk

__all__ = [
    "BATCH_COUNT", "BATCH_SIZE", "DEFAULT_ISSUE", "EDITION_REGULAR",
    "EDITION_SUPPLEMENT", "PAGE_COUNT", "REGULAR_TITLE", "SUPPLEMENT_TITLE",
    "WIDE_REGULAR_TITLE", "FlightDesk", "FlightIndex", "FlightFrame", "Proof",
    "build_catalog", "build_index", "build_proofs", "fold_width",
    "measure_set_latency", "parse_slip_text", "percentile", "query_titles",
    "resolve_borrow_slip", "title_key", "title_matches", "verify_all",
    "verify_proof", "verify_proof_set",
]
