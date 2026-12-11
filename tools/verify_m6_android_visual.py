"""Capture Android chat screenshots against an isolated fixture."""

import argparse
import hashlib
import io
import json
import logging
from pathlib import Path
import re
import socket
import subprocess
from threading import Thread
from time import monotonic, sleep
import xml.etree.ElementTree as ET

import httpx
from PIL import Image, ImageChops
import uvicorn

from server.app import create_app
from server.database import connect


PACKAGE = "local.priestess.app"
PREFS = "shared_prefs/device_session.xml"
FONTS = ("1.0", "1.3")
VIEWPORT = (1080, 1920)
CROP = (0, 72, 1080, 1848)


class SetupCode(logging.Handler):
    def emit(self, record):
        if record.msg == "Priestess setup code: %s":
            self.code = record.args[0]


def get_fixture(endpoint, admin, database, setup_code):
    admin.post(f"{endpoint}/api/setup", json={"code": setup_code, "name": "Visual fixture"}).raise_for_status()
    conversation = admin.post(f"{endpoint}/api/conversations/default").raise_for_status().json()["conversation_id"]
    with connect(database, write=True) as db:
        db.executemany(
            """INSERT INTO messages (conversation_id, sequence, client_message_id, body, status, role, source, created_at)
               VALUES (?, ?, ?, ?, 'completed', ?, ?, 1796781600)""",
            [
                (conversation, 1, "visual-1", "看看今天的星图。", "user", "chat"),
                (conversation, 2, "visual-2", "要继续看青檀星图吗？", "assistant", "proactive"),
            ],
        )


def compare(baseline, actual, diff_path):
    with Image.open(baseline) as expected, Image.open(actual) as captured:
        if expected.size != captured.size:
            return {"status": "dimension-mismatch"}
        diff = ImageChops.difference(expected.convert("RGB"), captured.convert("RGB"))
        red, green, blue = diff.split()
        any_channel = ImageChops.lighter(ImageChops.lighter(red, green), blue)
        changed = expected.width * expected.height - any_channel.histogram()[0]
        if changed:
            diff.point(lambda value: min(255, value * 4)).save(diff_path)
        return {"status": "different" if changed else "match", "changedPixels": changed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True, help="ADB serial of an Android 35 emulator")
    parser.add_argument("--output", required=True, type=Path, help="New directory for captures")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--baseline", type=Path)
    mode.add_argument("--capture-only", action="store_true")
    parser.add_argument("--apk", type=Path, default=Path("android/app/build/outputs/apk/debug/app-debug.apk"))
    args = parser.parse_args()
    args.output.mkdir(parents=True)

    def adb(*command, binary=False):
        result = subprocess.check_output(["adb", "-s", args.serial, *command], timeout=45)
        return result if binary else result.decode("utf-8").strip()

    def shell(*command):
        return adb("shell", *command)

    def app(*command):
        return shell("run-as", PACKAGE, *command)

    def nodes():
        path = "/data/local/tmp/priestess-m6-visual.xml"
        shell("uiautomator", "dump", path)
        return list(ET.fromstring(shell("cat", path)).iter("node"))

    def wait_for(*labels):
        deadline = monotonic() + 20
        while monotonic() < deadline:
            current = nodes()
            text = {node.get(attr) for node in current for attr in ("text", "content-desc")}
            if all(label in text for label in labels):
                return current
            sleep(0.25)
        raise RuntimeError(f"Expected UI did not appear: {labels}")

    def tap(node):
        x1, y1, x2, y2 = map(int, re.findall(r"\d+", node.get("bounds")))
        shell("input", "tap", str((x1 + x2) // 2), str((y1 + y2) // 2))

    def show_latest_message():
        current = wait_for("角色登场 · 平静 · 活动中")
        chat_list = next((node for node in current if node.get("scrollable") == "true"), None)
        if chat_list is not None:
            left, top, right, bottom = map(int, re.findall(r"\d+", chat_list.get("bounds")))
            x = str((left + right) // 2)
            inset = (bottom - top) // 5
            shell("input", "swipe", x, str(bottom - inset), x, str(top + inset), "330")
        wait_for("角色登场 · 平静 · 活动中", "主动搭话", "要继续看青檀星图吗？")

    def capture(name):
        sleep(0.4)
        raw = adb("exec-out", "screencap", "-p", binary=True)
        with Image.open(io.BytesIO(raw)) as image:
            if image.size != VIEWPORT:
                raise RuntimeError(f"Unexpected viewport: {image.size}")
            image.convert("RGB").crop(CROP).save(args.output / name)
        print(name, flush=True)

    if not args.serial.startswith("emulator-") or shell("getprop", "ro.build.version.sdk") != "35":
        raise RuntimeError("Use an Android 35 emulator")
    if not shell("wm size").endswith("1080x1920") or not shell("wm density").endswith("480"):
        raise RuntimeError("Baseline requires 1080x1920 at 480 dpi")
    insets = shell("dumpsys", "window")
    for field in ("type=statusBars frame=[0,0][1080,72] visible=true",
                  "type=navigationBars frame=[0,1848][1080,1920] visible=true"):
        if field not in insets:
            raise RuntimeError("Unexpected status or navigation bar bounds")
    adb("install", "-r", str(args.apk))
    shell("am", "force-stop", PACKAGE)
    # Leave existing paired installations untouched.
    previous = app("ls", "shared_prefs").splitlines() if "shared_prefs" in app("ls").splitlines() else []
    if "device_session.xml" in previous and len(ET.fromstring(app("cat", PREFS))):
        raise RuntimeError("Use an unpaired test installation")

    original_font = shell("settings", "get", "system", "font_scale")
    original_animation = shell("settings", "get", "global", "animator_duration_scale")
    original_night = shell("cmd", "uimode", "night").split()[-1]
    capture_code = SetupCode()
    log = logging.getLogger("uvicorn.error")
    log.addHandler(capture_code)
    log.setLevel(logging.INFO)
    database = args.output / "fixture.sqlite3"
    application = create_app(database, generate=lambda _: "截图测试回复")
    with args.apk.open("rb") as apk:
        digest = hashlib.file_digest(apk, "sha256").hexdigest()
    report = {"device": shell("getprop", "ro.build.fingerprint"), "crop": CROP, "densityDpi": 480,
              "fonts": FONTS, "night": "yes", "apkSha256": digest,
              "captures": {}}
    with socket.socket() as listener, httpx.Client(trust_env=False) as admin:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        endpoint = f"http://127.0.0.1:{port}"
        server = uvicorn.Server(uvicorn.Config(application, log_config=None, access_log=False))
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        reversed_port = False
        try:
            deadline = monotonic() + 10
            while not server.started:
                if monotonic() >= deadline:
                    raise RuntimeError("Fixture service did not start")
                sleep(0.05)
            get_fixture(endpoint, admin, database, capture_code.code)
            adb("reverse", f"tcp:{port}", f"tcp:{port}")
            reversed_port = True
            shell("settings", "put", "global", "animator_duration_scale", "0")
            shell("cmd", "uimode", "night", "yes")
            for font in FONTS:
                shell("settings", "put", "system", "font_scale", font)
                shell("am", "force-stop", PACKAGE)
                app("rm", "-f", PREFS)
                shell("am", "start", "-W", "-n", PACKAGE + "/.MainActivity")
                wait_for("配对设备")
                capture(f"pairing-{font}.png")
                code = admin.post(f"{endpoint}/api/pairing-codes").raise_for_status().json()["code"]
                for index, value in ((0, endpoint), (2, code)):
                    fields = [node for node in nodes() if node.get("class") == "android.widget.EditText"]
                    tap(fields[index])
                    sleep(0.4)
                    shell("input", "text", value)
                    shell("input", "keyevent", "4")
                    sleep(0.4)
                button = next(node for node in wait_for("配对") if node.get("text") == "配对")
                if button.get("enabled") != "true":
                    raise RuntimeError("Pairing fields are incomplete")
                tap(button)
                wait_for("实时同步已连接")
                devices = admin.get(f"{endpoint}/api/devices").raise_for_status().json()
                peer = next(device["id"] for device in devices if not device["is_admin"])
                admin.post(f"{endpoint}/api/devices/{peer}/actions", json={"kind": "show"}).raise_for_status()
                show_latest_message()
                capture(f"chat-{font}.png")
                admin.delete(f"{endpoint}/api/devices/{peer}").raise_for_status()
        finally:
            server.should_exit = True
            worker.join(10)
            if reversed_port:
                adb("reverse", "--remove", f"tcp:{port}")
            shell("am", "force-stop", PACKAGE)
            app("rm", "-f", PREFS)
            shell("cmd", "uimode", "night", original_night)
            for namespace, key, original in (
                ("system", "font_scale", original_font),
                ("global", "animator_duration_scale", original_animation),
            ):
                args_for_restore = ("delete", namespace, key) if original == "null" else ("put", namespace, key, original)
                shell("settings", *args_for_restore)

    for image in sorted(args.output.glob("*.png")):
        report["captures"][image.name] = (
            compare(args.baseline / image.name, image, image.with_suffix(".diff.png"))
            if args.baseline else {"status": "captured"}
        )
    (args.output / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if args.baseline and any(result["status"] != "match" for result in report["captures"].values()):
        raise SystemExit("Android screenshot comparison failed. Review report.json and the diff images.")


if __name__ == "__main__":
    main()
