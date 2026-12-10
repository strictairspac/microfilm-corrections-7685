import argparse
import os

from app.domain.contracts import PROFILE
from app.domain.flight import DEFAULT_ISSUE


def parser():
    root = argparse.ArgumentParser(prog="python3 -m app", description=PROFILE["summary"])
    root.add_argument("--db", default=os.environ.get("CATALOG_DB", "data/catalog.sqlite3"),
                      help="SQLite state file")
    root.add_argument("--flight-db", default=os.environ.get("FLIGHT_DB", "data/flight.sqlite3"),
                      help="航班栏校样/换目录工作台 SQLite 状态文件")
    root.add_argument("--actor", default="local-operator")
    root.add_argument("--role", choices=("editor", "publisher", "viewer"), default="publisher")
    commands = root.add_subparsers(dest="command", required=True)
    for name, help_text in {
        "seed": "Load the local sample data", "profile": "Print fields and operation names",
        "demo": "Run the sample catalog and query cases", "status": "Check database and active generation",
        "releases": "Inspect release and policy history",
    }.items():
        commands.add_parser(name, help=help_text)
    search = commands.add_parser("search", help="Run a query from JSON")
    search.add_argument("input")
    search.add_argument("--observe", action="store_true")
    preview = commands.add_parser("preview", help="Preview a staged policy on a draft snapshot")
    preview.add_argument("input")
    for name in ("ingest", "stage", "publish", "rollback", "operate"):
        edit = commands.add_parser(name, help="Apply a versioned JSON change")
        edit.add_argument("input")
        edit.add_argument("--key", required=True, help="Retry key, unique per actor")
    responses = commands.add_parser("feedback", help="Record feedback on a visible result")
    responses.add_argument("input")
    metrics = commands.add_parser("measurements", help="Read indicators for a released version")
    metrics.add_argument("generation", type=int)
    changes = commands.add_parser("deltas", help="Page through staged change metadata")
    changes.add_argument("--after", type=int, default=0)
    changes.add_argument("--ceiling", type=int)
    changes.add_argument("--limit", type=int, default=25)
    events = commands.add_parser("audit", help="Read the mutation trail")
    events.add_argument("--after", type=int, default=0)
    flight = commands.add_parser("flight", help="航班栏校样查题、并发核校、借阅调卷与按期换目录")
    flight_sub = flight.add_subparsers(dest="flight_action", required=True)
    flight_issue = lambda parser: parser.add_argument("--issue", default=DEFAULT_ISSUE,
                                                        help="报期 YYYY-MM-DD")
    flight_sub.add_parser("demo", help="Running the full 航班7/航班⑦ narrative end to end")
    f_seed = flight_sub.add_parser("seed", help="建立/载入某期 48 帧航班目录")
    flight_issue(f_seed)
    f_issues = flight_sub.add_parser("issues", help="列出各报期目录版本与草稿状态")
    f_activate = flight_sub.add_parser("activate", help="切换当前按期目录")
    f_activate.add_argument("issue")
    f_catalog = flight_sub.add_parser("catalog", help="列出某期 48 张航班帧与卷号")
    flight_issue(f_catalog)
    f_proofs = flight_sub.add_parser("proofs", help="列出某期 48 张原题校样")
    flight_issue(f_proofs)
    f_verify = flight_sub.add_parser("verify", help="四人并发核对 48 张校样并统计 p95 耗时")
    flight_issue(f_verify)
    f_verify.add_argument("--workers", type=int, default=4)
    f_verify.add_argument("--rounds", type=int, default=51)
    f_query = flight_sub.add_parser("query", help="按原题 JSON 查询航班帧")
    f_query.add_argument("input")
    f_slip = flight_sub.add_parser("slip", help="解析借阅签并给出今天的调卷单")
    f_slip.add_argument("input")
    f_stage = flight_sub.add_parser("stage", help="把某期改题暂存为草稿")
    f_stage.add_argument("input")
    f_publish = flight_sub.add_parser("publish", help="凭回执号把某期草稿单独换上新版目录")
    f_publish.add_argument("input")
    f_receipts = flight_sub.add_parser("receipts", help="查看换目录回执（同号重试幂等）")
    f_receipts.add_argument("--issue", default=None)
    serve = commands.add_parser("serve", help="Start the standard-library HTTP service")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", default=8000, type=int)
    serve.add_argument("--seed", action="store_true")
    return root
