import argparse
import asyncio
import logging
import os
import secrets
import sqlite3
import tomllib
from contextlib import ExitStack
from pathlib import Path

import uvicorn

from .app import create_app
from .deepseek import DEFAULT_CONTEXT_WINDOW, DEFAULT_PERSONA_VERSION, DeepSeek
from .maintenance import DatabaseInUse, database_lock, maintenance_path, promote_device
from .qq import QQSettings
from .sherpa_asr import SherpaTranscriber
from .synthesis import DEFAULT_TIMEOUT_SECONDS, fixed_synthesis
from .voice import MAX_FRAMES, fixed_transcript
from .webhook import WebhookSettings, is_loopback


async def serve(server: uvicorn.Server, database: Path) -> None:
    run_file = maintenance_path(database, "run")
    stop_file = maintenance_path(database, "stop")
    token = secrets.token_hex(16)
    stop_file.unlink(missing_ok=True)
    run_file.write_text(token, encoding="ascii")

    async def stop_on_request() -> None:
        while True:
            try:
                if stop_file.read_text(encoding="ascii") == token:
                    server.should_exit = True
                    dispatcher = getattr(server.config.app.state, "events", None)
                    if dispatcher is not None:
                        dispatcher.stop()
                    return
            except (OSError, UnicodeError):
                pass
            await asyncio.sleep(0.25)

    watcher = asyncio.create_task(stop_on_request())
    try:
        await server.serve()
    finally:
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)
        run_file.unlink(missing_ok=True)
        stop_file.unlink(missing_ok=True)


def request_stop(database: Path) -> None:
    try:
        with database_lock(database):
            raise ValueError("Priestess is not running for this database.")
    except DatabaseInUse:
        run_file = maintenance_path(database, "run")
        if not run_file.is_file():
            raise ValueError("No active Priestess instance is ready to receive a stop request.") from None
        maintenance_path(database, "stop").write_text(run_file.read_text(encoding="ascii"), encoding="ascii")
    print("Graceful stop requested. Wait for the service to exit before restarting.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Start Priestess")
    parser.add_argument("config", type=Path, nargs="?", default=Path("config.toml"))
    operations = parser.add_mutually_exclusive_group()
    operations.add_argument("--reset-admin", metavar="DEVICE_NAME")
    operations.add_argument("--stop", action="store_true")
    args = parser.parse_args()
    config_path = args.config.resolve()
    with config_path.open("rb") as config_file:
        config = tomllib.load(config_file)

    database = (config_path.parent / config["database"]["path"]).resolve()
    if args.reset_admin is not None or args.stop:
        try:
            if args.stop:
                request_stop(database)
            else:
                promote_device(database, args.reset_admin)
                print("Management permissions restored for the named device.")
        except (DatabaseInUse, ValueError, OSError, EOFError, sqlite3.Error) as exc:
            parser.exit(1, f"{exc}\n")
        return

    backup = config.get("backup", {})
    backup_directory = (
        config_path.parent / backup["directory"]
        if "directory" in backup else database.parent / "backups"
    )
    model = config.get("model", {})
    limits = config.get("limits", {})
    app_options = {
        "backup_directory": backup_directory,
        "messages_per_minute": limits.get("messages_per_minute", 30),
        "max_user_messages": limits.get("max_user_messages", 5000),
    }
    voice = config.get("voice", {})
    voice_provider = voice.get("provider", "disabled")
    asr = None
    if voice_provider == "fixed":
        app_options["transcribe"] = fixed_transcript
    elif voice_provider == "sherpa":
        try:
            asr = SherpaTranscriber(
                (config_path.parent / voice["model_dir"]).resolve(), max_pcm_bytes=MAX_FRAMES * 2,
                threads=voice.get("threads", 4), timeout_seconds=voice.get("timeout_seconds", 10),
            )
        except (KeyError, TypeError, ValueError) as exc:
            parser.error(f"Invalid voice configuration: {exc}")
        app_options["transcribe"] = asr
    elif voice_provider != "disabled":
        parser.error("voice.provider must be disabled, fixed or sherpa")
    tts = config.get("tts", {})
    tts_provider = tts.get("provider", "disabled")
    if tts_provider == "fixed":
        timeout = tts.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
        if type(timeout) not in (int, float) or not 0 < timeout <= 60:
            parser.error("tts.timeout_seconds must be greater than 0 and at most 60")
        app_options.update(synthesize=fixed_synthesis, synthesis_timeout=timeout)
    elif tts_provider != "disabled":
        parser.error("tts.provider must be disabled or fixed")
    webhook = config.get("webhook", {})
    if webhook.get("enabled", False):
        if not is_loopback(config["server"]["host"]):
            parser.error("The test webhook requires a loopback listen address (127.0.0.1 or ::1).")
        try:
            app_options["webhook"] = WebhookSettings(
                os.environ.get("PRIESTESS_WEBHOOK_SECRET", "").encode("utf-8"),
                webhook.get("bot_account_id", "local-test"),
            )
        except ValueError as exc:
            parser.error(str(exc))
    provider = model.get("provider", "fixed")
    qq = config.get("qq", {})
    if qq.get("enabled", False):
        try:
            app_options["qq"] = QQSettings(
                qq.get("bot_account_id", ""),
                os.environ.get("PRIESTESS_ONEBOT_TOKEN", ""),
                qq.get("url", "ws://127.0.0.1:3001"),
            )
        except (TypeError, ValueError) as exc:
            parser.error(str(exc))
    if provider == "deepseek":
        try:
            generate = DeepSeek(
                api_key=os.environ.get("DEEPSEEK_API_KEY", "").strip(),
                model=model.get("name", "deepseek-flash"),
                timeout=model.get("timeout_seconds", 30),
                context_chars=model.get("context_chars", 16000),
                recent_turns=model.get("recent_turns", 8),
                max_tokens=model.get("max_tokens", 512),
                persona_version=model.get("persona_version", DEFAULT_PERSONA_VERSION),
                context_window_tokens=model.get("context_window_tokens", DEFAULT_CONTEXT_WINDOW),
            )
        except (TypeError, ValueError) as exc:
            parser.error(str(exc))
        # Both provider attempts share generate.timeout. Keep time for the database commit.
        app = create_app(database, generate, lease_seconds=generate.timeout + 30,
                         generate_diary=generate.generate_diary, generate_proactive=generate.generate_proactive,
                         **app_options)
    elif provider == "fixed":
        app = create_app(database, **app_options)
    else:
        parser.error("model.provider must be fixed or deepseek")
    server = uvicorn.Server(uvicorn.Config(
        app, host=config["server"]["host"], port=config["server"]["port"], timeout_graceful_shutdown=5,
        access_log=False,
        proxy_headers=False,
    ))
    try:
        with database_lock(database), ExitStack() as stack:
            if asr is not None:
                stack.callback(asr.close)
                try:
                    asr.start()
                except (OSError, RuntimeError) as exc:
                    parser.exit(1, f"Could not start local ASR: {exc}\n")
                logging.getLogger("uvicorn.error").info("Local SenseVoice ASR ready")
            if provider == "deepseek":
                logging.getLogger("uvicorn.error").info("DeepSeek persona version: %s", generate.persona_version)
            asyncio.run(serve(server, database))
    except DatabaseInUse as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
