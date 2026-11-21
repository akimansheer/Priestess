import argparse
import tomllib
from pathlib import Path

import uvicorn

from .app import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="Start Priestess")
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    config_path = args.config.resolve()
    with config_path.open("rb") as config_file:
        config = tomllib.load(config_file)

    database = config_path.parent / config["database"]["path"]
    app = create_app(database)
    uvicorn.run(app, host=config["server"]["host"], port=config["server"]["port"])


if __name__ == "__main__":
    main()
