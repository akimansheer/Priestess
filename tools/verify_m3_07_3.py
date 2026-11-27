import asyncio
import logging
import os
import socket
import subprocess
from datetime import datetime, time, timedelta
from pathlib import Path
from threading import Thread
from time import sleep
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import uvicorn
from fastapi.responses import JSONResponse
from playwright.sync_api import expect, sync_playwright
from server.app import create_app
from server.database import connect
from server.event_store import replay
from server.proactive import process_proactive

marker = "Priestess-M3073-K4Q2"
evidence = Path("data/m3-07-3")
evidence.mkdir(parents=True, exist_ok=True)
database = evidence / f"proactive-{uuid4().hex[:8]}.sqlite3"
local = ZoneInfo("Asia/Shanghai")
test_date = datetime.now(local).date() + timedelta(days=1)
requests_for_audio = []
app = create_app(database)


class SetupCode(logging.Handler):
    def emit(self, record):
        if record.msg == "Priestess setup code: %s":
            self.code = record.args[0]


capture = SetupCode()
logger = logging.getLogger("uvicorn.error")
logger.addHandler(capture)
logger.setLevel(logging.INFO)


@app.middleware("http")
async def test_controls(request, next_handler):
    path = request.url.path
    if path.endswith("/synthesis/audio"):
        requests_for_audio.append(path)
    if not path.startswith("/__proactive_test/"):
        return await next_handler(request)
    action, value = path.split("/")[-2:]
    events = app.state.events
    if action == "select":
        async with httpx.AsyncClient(base_url=url, cookies=admin_cookies) as admin:
            (await admin.put("/api/proactive/settings", json={
                "enabled": True, "quiet_start": "23:00", "quiet_end": "07:00",
                "daily_limit": 2, "cooldown_minutes": 120, "target_device_id": int(value),
            })).raise_for_status()
        assert events.is_online(1, int(value))
        return JSONResponse({})
    if action == "presence":
        return JSONResponse({"online": events.is_online(1, int(value))})
    sample_time = datetime.combine(test_date, time(0, 30) if value == "quiet" else time(12), local)
    processed = await asyncio.to_thread(
        process_proactive, database, lambda _: marker, events.is_online, events.wake,
        clock=lambda: sample_time,
    )
    return JSONResponse({"processed": processed})


def adb(*args, **options):
    return subprocess.run(["adb", *args], check=True, timeout=80, **options)


with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    runner = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False))
    thread = Thread(target=runner.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if runner.started:
                break
            sleep(.05)
        assert runner.started
        with httpx.Client(base_url=url) as admin, httpx.Client(base_url=url) as peer:
            admin.post("/api/setup", json={"code": capture.code, "name": "Proactive fixture"}).raise_for_status()
            admin_cookies = dict(admin.cookies)
            admin.put("/api/role-state", json={
                "mood": "calm", "timezone": "Asia/Shanghai", "rest_start": None, "rest_end": None,
            }).raise_for_status()
            admin.post("/api/proactive/notes", json={"body": "Proactive fixture", "due_in_minutes": 0}).raise_for_status()
            edge_code = admin.post("/api/pairing-codes").raise_for_status().json()["code"]
            android_code = admin.post("/api/pairing-codes").raise_for_status().json()["code"]
            edge_id = peer.post("/api/devices/pair", json={
                "name": "Edge proactive comparison", "code": edge_code,
            }).raise_for_status().json()["id"]
            edge_token = peer.cookies["priestess_device"]

        edge = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft/Edge/Application/msedge.exe"
        adb("install", "-r", "android/app/build/outputs/apk/debug/app-debug.apk")
        adb("install", "-r", "android/app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk")
        adb("reverse", f"tcp:{port}", f"tcp:{port}")
        try:
            with sync_playwright() as tool:
                browser = tool.chromium.launch(executable_path=str(edge), headless=True)
                context = browser.new_context()
                context.add_cookies([{"name": "priestess_device", "value": edge_token, "url": url}])
                page = context.new_page()
                page.goto(url)
                expect(page.locator("#sync-status")).to_have_text("实时同步已连接", timeout=8000)
                row = page.locator("li").filter(has_text=marker)
                expect(row).to_have_count(0)
                result = adb(
                    "shell", "am", "instrument", "-w", "-e", "class", "local.priestess.app.ProactiveDeliveryTest",
                    "-e", "proactiveServer", url, "-e", "proactiveCode", android_code,
                    "local.priestess.app.test/androidx.test.runner.AndroidJUnitRunner",
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                )
                print(result.stdout, flush=True)
                assert "OK (1 test)" in result.stdout
                expect(page.locator("#sync-status")).to_have_text("实时同步已连接")
                expect(row).to_have_count(0)
                page.locator("#refresh-history").click()
                expect(row).to_have_count(1)
                expect(row.locator("small")).to_have_text("Priestess · 主动搭话")
                assert not requests_for_audio
                with connect(database) as conn:
                    message, = conn.execute("SELECT id, body FROM messages WHERE source='proactive'").fetchall()
                    event, = conn.execute("SELECT id, target_device_id FROM events WHERE kind='message.created'").fetchall()
                    publication, = conn.execute("SELECT status FROM proactive_runs").fetchall()
                    assert message["body"] == marker and publication["status"] == "published"
                    assert row.get_attribute("data-message-id") == str(message["id"])
                    assert event["target_device_id"] != edge_id
                    assert conn.execute("SELECT COUNT(*) FROM synthesis_jobs").fetchone()[0] == 0
                    assert conn.execute("SELECT COUNT(*) FROM events WHERE kind='voice.ready'").fetchone()[0] == 0
                _, targeted = replay(database, 1, event["target_device_id"], event["id"] - 1)
                _, untargeted = replay(database, 1, edge_id, event["id"] - 1)
                assert [item["id"] for item in targeted] == [event["id"]] and not untargeted
                browser.close()
                print(f"Android and connected Edge verified message {message['id']} and target event {event['id']}.")
                print(f"Evidence: {database}")
        finally:
            adb("reverse", "--remove", f"tcp:{port}")
    finally:
        runner.should_exit = True
        thread.join(10)
