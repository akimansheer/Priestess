import argparse
import os
import tomllib
from pathlib import Path

import uvicorn

from .app import create_app
from .deepseek import DeepSeek


def main() -> None:
    parser = argparse.ArgumentParser(description="Start Priestess")
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    config_path = args.config.resolve()
    with config_path.open("rb") as config_file:
        config = tomllib.load(config_file)

    database = config_path.parent / config["database"]["path"]
    model = config.get("model", {})
    provider = model.get("provider", "fixed")
    if provider == "deepseek":
        generate = DeepSeek(
            api_key=os.environ.get("DEEPSEEK_API_KEY", "").strip(),
            model=model.get("name", "deepseek-flash"),
            timeout=model.get("timeout_seconds", 30),
            context_chars=model.get("context_chars", 16000),
            recent_turns=model.get("recent_turns", 8),
            max_tokens=model.get("max_tokens", 512),
            persona_version=model.get("persona_version", "priestess-v1"),
        )
        app = create_app(database, generate, lease_seconds=generate.timeout + 30)
    elif provider == "fixed":
        app = create_app(database)
    else:
        parser.error("model.provider must be fixed or deepseek")
    uvicorn.run(app, host=config["server"]["host"], port=config["server"]["port"])


if __name__ == "__main__":
    main()
