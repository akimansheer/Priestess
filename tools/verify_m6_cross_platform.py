"""Run Web and Android role checks against the same isolated Priestess instance."""

import argparse
import json
from pathlib import Path
import socket
import subprocess
from threading import Event, Thread
from time import monotonic, sleep
from zipfile import ZipFile
import logging

import httpx
from playwright.sync_api import sync_playwright
import uvicorn

from server.app import create_app
from tools.verify_m6_android_visual import SetupCode


PACKAGE = "local.priestess.app"
RUNNER = PACKAGE + ".test/androidx.test.runner.AndroidJUnitRunner"
CASE = PACKAGE + ".CrossPlatformRoleTest"
MOODS = {"calm": "平静", "happy": "愉快", "quiet": "安静", "tired": "疲倦"}


def wait_for(condition, description, timeout=20):
    until = monotonic() + timeout
    while not condition():
        if monotonic() >= until:
            raise RuntimeError(f"Timed out: {description}")
        sleep(0.15)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--apks", required=True, type=Path, help="layered.apk, static.apk, canvas.apk and test.apk")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if not args.serial.startswith("emulator-"):
        parser.error("Use a test emulator")
    manifest = json.loads(Path("assets/priestess/manifest.json").read_text(encoding="utf-8"))
    fallback_name = manifest["assets"][manifest["fallback"]]["webp"]["path"]
    for variant in ("static", "canvas"):
        with ZipFile(args.apks / f"{variant}.apk") as apk:
            files = {name.removeprefix("assets/role-artwork/") for name in apk.namelist()
                     if name.startswith("assets/role-artwork/")}
            expected = {"manifest.json", fallback_name} if variant == "static" else {"manifest.json"}
            if files != expected:
                raise RuntimeError(f"{variant} APK has unexpected artwork assets: {sorted(files)}")
    args.output.mkdir(parents=True)

    runner = ["adb", "-s", args.serial]

    def adb(*command):
        return subprocess.check_output([*runner, *command], timeout=45)

    def install(variant):
        adb("install", "-r", str(args.apks / f"{variant}.apk"))

    def snap_android(name):
        (args.output / f"{name}-android.png").write_bytes(adb("exec-out", "screencap", "-p"))

    release_reply = Event()

    def reply(_):
        if not release_reply.wait(35):
            raise RuntimeError("Visual fixture never released the pending reply")
        return "M6 双端同一条回复"

    step = {"index": 0}
    acknowledged = set()
    result = []
    database = args.output / "fixture.sqlite3"
    app = create_app(database, generate=reply)
    setup = SetupCode()
    logger = logging.getLogger("uvicorn.error")
    logger.addHandler(setup)
    logger.setLevel(logging.INFO)

    @app.get("/__m6_visual/step")
    def read_step():
        return step

    @app.post("/__m6_visual/ack/{index}")
    def acknowledge(index: int):
        acknowledged.add(index)
        return {}

    app.router.routes.sort(key=lambda route: not getattr(route, "path", "").startswith("/__m6_visual"))

    install("layered")
    install("test")
    original = adb("shell", "settings", "get", "global", "animator_duration_scale").decode().strip()
    adb("shell", "settings", "put", "global", "animator_duration_scale", "0")
    with socket.socket() as listener, httpx.Client(trust_env=False) as admin, sync_playwright() as playwright:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False))
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        mirrored = False
        instrumentation = None
        try:
            wait_for(lambda: server.started, "isolated HTTP service")
            adb("reverse", f"tcp:{port}", f"tcp:{port}")
            mirrored = True
            admin.post(f"{base}/api/setup", json={"code": setup.code, "name": "Visual admin"}).raise_for_status()
            admin.post(f"{base}/api/conversations/default").raise_for_status()
            browser = playwright.chromium.launch(channel="msedge", headless=True, args=["--no-proxy-server"])
            web = browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce",
                                      locale="zh-CN", timezone_id="Asia/Shanghai")

            def pairing_code():
                return admin.post(f"{base}/api/pairing-codes").raise_for_status().json()["code"]

            paired = web.request.post(f"{base}/api/devices/pair", data={"code": pairing_code(), "name": "Web M6 visual"})
            if not paired.ok:
                raise RuntimeError(f"Web pairing failed ({paired.status})")
            web_id = web.request.get(f"{base}/api/devices/me").json()["id"]
            page = web.new_page()
            page.goto(base)
            page.get_by_text("实时同步已连接").wait_for()
            stage = page.locator("#role-expression")

            def action(device, kind):
                action_id = admin.post(f"{base}/api/devices/{device}/actions", json={"kind": kind}).raise_for_status().json()["action_id"]
                wait_for(lambda: admin.get(f"{base}/api/actions/{action_id}").raise_for_status().json()["status"] == "executed",
                         f"device {device} {kind} acknowledgement")

            def start_android(variant):
                if variant != "layered":
                    install(variant)
                acknowledged.clear()
                step.clear()
                step.update(index=0)
                with (args.output / f"{variant}-android.txt").open("w", encoding="utf-8") as log:
                    return subprocess.Popen(
                        [*runner, "shell", "am", "instrument", "-w", "-e", "class", CASE,
                         "-e", "visualServer", base, "-e", "visualCode", pairing_code(), RUNNER],
                        stdout=log, stderr=subprocess.STDOUT,
                    )

            def device_id():
                devices = admin.get(f"{base}/api/devices").raise_for_status().json()
                return max(device["id"] for device in devices if device["name"] == "Android M6 visual")

            def observe(name, mood, expression, *, web_visible=True, android_visible=True,
                        web_mode="layered", bitmap=True):
                if web_visible:
                    stage.and_(page.locator(f'[data-artwork-mode="{web_mode}"][aria-label="{expression}"]')).wait_for(
                        timeout=15_000,
                    )
                    assert stage.get_attribute("aria-label") == expression
                else:
                    page.locator("#avatar").wait_for(state="hidden", timeout=15_000)
                index = step["index"] + 1
                step.update(
                    index=index,
                    caption=f'角色{"登场" if android_visible else "隐藏"} · {MOODS[mood]} · 活动中',
                    expression=expression if android_visible else "",
                    artwork=android_visible and bitmap,
                )
                wait_for(lambda: index in acknowledged, "Android " + name)
                page.screenshot(path=args.output / f"{name}-web.png", animations="disabled")
                snap_android(name)
                result.append({"case": name, "web": web_visible, "android": android_visible,
                               "expression": expression, "webMode": web_mode, "androidBitmap": android_visible and bitmap})
                print(name, flush=True)

            def finish_android(variant, process, device):
                step["finished"] = True
                process.wait(timeout=20)
                log = (args.output / f"{variant}-android.txt").read_text(encoding="utf-8", errors="replace")
                if process.returncode or "OK (1 test)" not in log:
                    raise RuntimeError(f"Android {variant} assertions failed")
                admin.delete(f"{base}/api/devices/{device}").raise_for_status()
                adb("shell", "am", "force-stop", PACKAGE)

            instrumentation = start_android("layered")
            wait_for(lambda: 0 in acknowledged, "Android connected")
            android_id = device_id()
            action(web_id, "show")
            action(android_id, "show")
            for mood, label in MOODS.items():
                admin.put(f"{base}/api/role-state", json={"mood": mood, "timezone": "Asia/Shanghai",
                                                          "rest_start": None, "rest_end": None}).raise_for_status()
                observe(mood, mood, label + "表情")

            page.get_by_label("消息", exact=True).fill("检查双端等待")
            page.get_by_role("button", name="发送", exact=True).click()
            observe("waiting", "tired", "等待表情")
            release_reply.set()
            page.get_by_text("M6 双端同一条回复", exact=True).wait_for(timeout=15_000)
            page.locator("#role-expression[data-artwork-state$='.idle']").wait_for()
            settled = stage.get_attribute("data-artwork-state").split(".")[0]
            observe("after-reply", settled, MOODS[settled] + "表情")

            action(android_id, "hide")
            observe("android-hidden", settled, MOODS[settled] + "表情", android_visible=False)
            action(android_id, "show")
            action(web_id, "hide")
            observe("web-hidden", settled, MOODS[settled] + "表情", web_visible=False)
            action(web_id, "show")
            finish_android("layered", instrumentation, android_id)

            def broken_layer(route):
                if "/base.shared.webp" in route.request.url:
                    route.abort()
                else:
                    route.continue_()

            page.route("**/role-assets/**", broken_layer)
            page.reload()
            instrumentation = start_android("static")
            wait_for(lambda: 0 in acknowledged, "Android static connected")
            android_id = device_id()
            action(android_id, "show")
            observe("static-fallback", settled, MOODS[settled] + "表情", web_mode="fallback")
            assert stage.locator("img").get_attribute("src").endswith("/fallback.webp")
            finish_android("static", instrumentation, android_id)

            page.route("**/role-assets/**", lambda route: route.abort())
            page.reload()
            instrumentation = start_android("canvas")
            wait_for(lambda: 0 in acknowledged, "Android Canvas connected")
            android_id = device_id()
            action(android_id, "show")
            observe("placeholder", settled, MOODS[settled] + "表情", web_mode="placeholder", bitmap=False)
            finish_android("canvas", instrumentation, android_id)
            browser.close()
            (args.output / "report.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        finally:
            release_reply.set()
            step["finished"] = True
            if instrumentation is not None and instrumentation.poll() is None:
                try:
                    instrumentation.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    instrumentation.terminate()
            server.should_exit = True
            worker.join(10)
            if mirrored:
                adb("reverse", "--remove", f"tcp:{port}")
            if original == "null":
                adb("shell", "settings", "delete", "global", "animator_duration_scale")
            else:
                adb("shell", "settings", "put", "global", "animator_duration_scale", original)
            install("layered")


if __name__ == "__main__":
    main()
