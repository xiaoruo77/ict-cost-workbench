"""Playwright acceptance on an isolated, ephemeral V2 loopback service."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
from threading import Thread
from time import monotonic, sleep
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
import uvicorn

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from server.app import app  # noqa: E402
from cost_workbench_v2.registry import PluginRegistry  # noqa: E402

VENUE = SOURCE / "plugin-examples" / "venue-operations"
API = "/api/v2/costing"


@contextmanager
def loopback(app):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        try:
            thread.start()
            deadline = monotonic() + 10
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(0.03)
            if not server.started:
                raise RuntimeError("Isolated V2 loopback failed to start")
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(timeout=10)


def register(page, origin, username):
    page.goto(origin + "/#plugins")
    expect(page.get_by_text("登录后进入插件工作区", exact=True)).to_be_visible()
    page.get_by_role("button", name="注册", exact=True).click()
    password = secrets.token_urlsafe(27)
    page.get_by_label("用户名", exact=True).fill(username)
    page.get_by_label("密码", exact=True).fill(password)
    page.get_by_label("确认密码", exact=True).fill(password)
    page.get_by_role("button", name="注册并登录", exact=True).click()
    expect(page.get_by_role("heading", name="插件工作区", exact=True)).to_be_visible()


def browser_acceptance(origin, output, browser, oracle):
    problems = []
    owner = browser.new_page(accept_downloads=True, viewport={"width": 1440, "height": 900})
    owner.on("pageerror", lambda error: problems.append(str(error)))
    owner.set_default_timeout(20000)
    register(owner, origin, "browser_owner")
    expect(owner.get_by_label("插件", exact=True).locator('option[value="venue-operations"]')).to_have_count(1)
    owner.get_by_label("插件", exact=True).select_option("venue-operations")
    owner.get_by_label("核算期间", exact=True).fill(oracle["period"])
    owner.get_by_label("数据集名称", exact=True).fill("演出场馆合成验收")
    owner.get_by_label("来源 CSV", exact=True).set_input_files(str(VENUE / "ledger.csv"))
    owner.get_by_role("button", name="校验数据", exact=True).click()
    expect(owner.get_by_role("status").get_by_text("数据校验通过", exact=True)).to_be_visible()
    owner.get_by_role("button", name="导入个人工作区", exact=True).click()
    expect(owner.get_by_role("status").get_by_text("已将数据导入个人工作区", exact=True)).to_be_visible()
    owner.get_by_role("button", name="执行核算", exact=True).click()
    expect(owner.get_by_role("heading", name="核算快照")).to_be_visible()
    expect(owner.get_by_text(oracle["total"], exact=True)).to_be_visible()
    expect(owner.get_by_role("heading", name="成本构成")).to_be_visible()
    owner.screenshot(path=str(output / "01-cost-analysis.png"), full_page=True)

    headers = owner.locator(".v2-revision code").all_text_contents()
    analysis_id, revision = headers
    endpoint = f"{origin}{API}/analyses/{analysis_id}?revision={revision}"
    response = owner.request.get(endpoint)
    assert response.ok
    snapshot = response.json()
    assert snapshot["revision"] == revision
    assert snapshot["result"]["totals"]["total_cost"] == oracle["total"]

    owner.get_by_role("button", name="预算与标准差异", exact=True).click()
    expect(owner.get_by_role("heading", name="预算与标准差异", exact=True)).to_be_visible()
    owner.get_by_role("button", name="异常与数据质量", exact=True).click()
    expect(owner.get_by_role("heading", name="异常与数据质量", exact=True)).to_be_visible()
    original = next(row for row in snapshot["evidence"] if row.get("sha256"))
    owner.get_by_label("原始凭证", exact=True).select_option(original["evidence_id"])
    owner.get_by_role("button", name="查看凭证", exact=True).click()
    expect(owner.get_by_role("heading", name="原始凭证", exact=True)).to_be_visible()
    owner.screenshot(path=str(output / "02-evidence-trace.png"), full_page=True)

    reports = {}
    for format in ("json", "xlsx", "docx", "pdf"):
        with owner.expect_download(timeout=40000) as capture:
            owner.get_by_role("link", name=f"导出 {format.upper()}", exact=True).click()
        download = capture.value
        report = output / f"report.{format}"
        download.save_as(str(report))
        raw = report.read_bytes()
        assert raw
        reports[format] = {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        if format == "pdf":
            assert raw.startswith(b"%PDF")
        if format in ("docx", "xlsx"):
            assert raw.startswith(b"PK")

    owner.reload()
    expect(owner.get_by_role("heading", name="插件工作区", exact=True)).to_be_visible()
    owner.get_by_label("历史快照编号", exact=True).fill(analysis_id)
    owner.get_by_role("button", name="打开快照", exact=True).click()
    expect(owner.get_by_text(oracle["total"], exact=True)).to_be_visible()
    assert owner.locator(".v2-revision code").all_text_contents() == headers

    next_period = "2026-12"
    next_csv = (VENUE / "ledger.csv").read_bytes().replace(b"2026-11", b"2026-12")
    next_csv = next_csv.replace(b",90.00,rights,", b",100.00,rights,")
    owner.get_by_label("插件", exact=True).select_option("venue-operations")
    owner.get_by_label("核算期间", exact=True).fill(next_period)
    owner.get_by_label("数据集名称", exact=True).fill("演出场馆次月合成验收")
    owner.get_by_label("来源 CSV", exact=True).set_input_files({
        "name": "ledger.csv", "mimeType": "text/csv", "buffer": next_csv,
    })
    owner.get_by_role("button", name="导入个人工作区", exact=True).click()
    expect(owner.get_by_role("status").get_by_text("已将数据导入个人工作区", exact=True)).to_be_visible()
    owner.get_by_role("button", name="执行核算", exact=True).click()
    expect(owner.get_by_text("4051.01", exact=True)).to_be_visible()
    owner.get_by_text("对比多个核算期间", exact=True).click()
    owner.get_by_label("其他期间的快照编号", exact=True).fill(analysis_id)
    owner.get_by_role("button", name="对比期间", exact=True).click()
    trend = owner.locator("section").filter(has=owner.get_by_role("heading", name="核算期间对比", exact=True))
    expect(trend.get_by_role("cell", name="10.00", exact=True)).to_be_visible()
    owner.screenshot(path=str(output / "04-period-comparison.png"), full_page=True)

    other = browser.new_page(viewport={"width": 1440, "height": 900})
    other.on("pageerror", lambda error: problems.append(str(error)))
    register(other, origin, "browser_other")
    other.get_by_label("历史快照编号", exact=True).fill(analysis_id)
    other.get_by_role("button", name="打开快照", exact=True).click()
    expect(other.get_by_role("alert").get_by_text("资源不存在或当前账户无权访问", exact=True)).to_be_visible()
    assert other.request.get(endpoint).status == 404
    other.screenshot(path=str(output / "03-isolation.png"), full_page=True)
    assert not problems, problems
    return {"ok": True, "browser": browser.version, "analysis_id": analysis_id, "revision": revision,
            "total_cost": oracle["total"], "independent_fixture": "venue-operations",
            "owner_snapshot_reopened": True, "cross_user_status": 404, "page_errors": problems,
            "comparative_periods": [oracle["period"], next_period], "cost_change": "10.00",
            "browser_downloads": reports, "created_at": datetime.now(timezone.utc).isoformat()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    output = args.evidence.resolve()
    output.mkdir(parents=True, exist_ok=False)
    manifest = json.loads((VENUE / "manifest.json").read_text(encoding="utf-8"))
    oracle = json.loads((VENUE / "oracle.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="ict_v2_edge_") as local_data:
        root = Path(local_data)
        plugin_root = root / "plugins"
        registry = PluginRegistry(plugin_root)
        registry.install(manifest)
        registry.enable(manifest["id"], manifest["version"])
        env = {"LLM_WIKI_DATA": str(root / "data"), "COST_V2_PLUGIN_ROOT": str(plugin_root),
               "MPLCONFIGDIR": str(root / "matplotlib")}
        with patch.dict(os.environ, env), loopback(app) as origin, sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="msedge", headless=True)
            try:
                record = browser_acceptance(origin, output, browser, oracle)
            finally:
                browser.close()
    (output / "result.json").write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(record, ensure_ascii=False))


if __name__ == "__main__":
    main()
