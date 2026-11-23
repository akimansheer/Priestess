import io
import json
import sys

import pytest

from server import __main__ as cli, deepseek
from server.database import migrate
from server.replies import ReplyInput


@pytest.fixture
def startup(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    database = tmp_path / "test.db"
    monkeypatch.setattr(sys, "argv", ["priestess", str(config)])
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")

    def configure(version=None):
        settings = (
            '[server]\nhost = "127.0.0.1"\nport = 8000\n'
            '[database]\npath = "test.db"\n[model]\nprovider = "deepseek"\n'
        )
        if version is not None:
            settings += f'persona_version = "{version}"\n'
        config.write_text(settings, encoding="utf-8")
        return database

    return configure


@pytest.mark.parametrize("version", [None, "priestess-v1", "priestess-v2"])
def test_startup_selects_persona_in_model_request(startup, monkeypatch, version):
    database = startup(version)
    migrate(database)
    expected_version = version or "priestess-v1"
    expected = (deepseek.PERSONA_DIRECTORY / f"{expected_version}.md").read_text(encoding="utf-8").strip()
    create_app = cli.create_app
    requests = []

    def capture_request(request, *, timeout):
        requests.append(json.loads(request.data))
        return io.BytesIO(b'{"choices":[{"message":{"content":"ok"}}]}')

    def build_app(database, generate, **options):
        async def serve(*_):
            assert generate(ReplyInput(database, 1, 1, "Hello")) == "ok"

        monkeypatch.setattr(cli, "serve", serve)
        return create_app(database, generate, **options)

    monkeypatch.setattr(deepseek, "urlopen", capture_request)
    monkeypatch.setattr(cli, "create_app", build_app)
    monkeypatch.setattr(cli.uvicorn.Config, "configure_logging", lambda self: None)
    cli.main()
    assert requests[0]["messages"][0] == {"role": "system", "content": expected}


@pytest.mark.parametrize(("version", "contents", "error"), [
    ("unknown", None, "Unknown model.persona_version"),
    ("priestess-v2", None, "Cannot read persona card"),
    ("priestess-v2", b"\xff", "must be UTF-8"),
    ("priestess-v2", b" \n\t", "Persona card is empty"),
    ("priestess-v2", b"x" * 2001, "exceeds 2000 characters"),
])
def test_invalid_persona_stops_before_app_creation(startup, tmp_path, monkeypatch, capsys, version, contents, error):
    startup(version)
    monkeypatch.setattr(deepseek, "PERSONA_DIRECTORY", tmp_path)
    if contents is not None:
        (tmp_path / "priestess-v2.md").write_bytes(contents)

    def unexpected_app(*args, **kwargs):
        pytest.fail("Invalid persona reached app creation")

    monkeypatch.setattr(cli, "create_app", unexpected_app)
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    assert error in capsys.readouterr().err


def test_persona_at_limit_is_kept_for_the_process(tmp_path, monkeypatch):
    monkeypatch.setattr(deepseek, "PERSONA_DIRECTORY", tmp_path)
    card = tmp_path / "priestess-v2.md"
    contents = "字" * 2000
    card.write_text(contents, encoding="utf-8")
    generate = deepseek.DeepSeek("test-key", persona_version="priestess-v2")
    card.write_text("revised", encoding="utf-8")
    database = tmp_path / "test.db"
    migrate(database)
    turn = ReplyInput(database, 1, 1, "Hello")
    assert generate.messages(turn)[0]["content"] == contents
    assert deepseek.DeepSeek("test-key", persona_version="priestess-v2").messages(turn)[0]["content"] == "revised"
