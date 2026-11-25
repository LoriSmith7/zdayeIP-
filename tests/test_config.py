from __future__ import annotations

import proxy_pool.main as main_module
from proxy_pool.config import PROJECT_ROOT, Settings
from proxy_pool.main import build_parser


def test_default_proxy_file_is_in_project_root(monkeypatch) -> None:
    monkeypatch.delenv("PROXY_FILE", raising=False)
    settings = Settings.from_env(env_file=None)

    assert settings.proxy_file == (PROJECT_ROOT / "proxies.txt").resolve()


def test_relative_proxy_file_is_anchored_to_project_root(monkeypatch) -> None:
    monkeypatch.setenv("PROXY_FILE", "output/my-proxies.txt")
    settings = Settings.from_env(env_file=None)

    assert settings.proxy_file == (PROJECT_ROOT / "output" / "my-proxies.txt").resolve()


def test_no_subcommand_defaults_to_crawl_without_preexisting_args() -> None:
    args = build_parser().parse_args([])

    assert args.command is None
    assert getattr(args, "file", None) is None
    assert getattr(args, "replace", False) is False


def test_main_without_subcommand_runs_crawl(monkeypatch) -> None:
    calls: list[tuple[object, bool]] = []

    async def fake_crawl(settings, file_path, replace):
        calls.append((file_path, replace))
        return 0

    monkeypatch.setattr(
        main_module.Settings,
        "from_env",
        classmethod(lambda cls, env_file=None: Settings()),
    )
    monkeypatch.setattr(main_module, "_configure_logging", lambda settings: None)
    monkeypatch.setattr(main_module, "_crawl", fake_crawl)

    assert main_module.main([]) == 0
    assert calls == [(None, False)]
