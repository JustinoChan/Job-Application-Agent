from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.openclaw_adapter import (
    OpenClawError,
    ask_openclaw,
    extract_job_posting_with_openclaw,
    is_openclaw_available,
)


def _mock_process(stdout: str = "", stderr: str = "", returncode: int = 0):
    proc = AsyncMock()
    proc.communicate = AsyncMock(
        return_value=(stdout.encode(), stderr.encode())
    )
    proc.returncode = returncode
    proc.kill = MagicMock()
    return proc


def _openclaw_json(text: str) -> str:
    return json.dumps({
        "ok": True,
        "capability": "model.run",
        "transport": "gateway",
        "provider": "openai-codex",
        "model": "gpt-5.4-mini",
        "outputs": [{"text": text, "mediaUrl": None}],
    })


class TestIsOpenclawAvailable:
    def test_available(self):
        with patch("src.openclaw_adapter.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="openclaw v2026.5.4\n", stderr="")
            available, reason = is_openclaw_available()
            assert available is True
            assert "2026.5.4" in reason

    def test_uses_current_env_command(self, monkeypatch):
        monkeypatch.setenv("OPENCLAW_COMMAND", "C:/custom/openclaw.exe")
        with patch("src.openclaw_adapter.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="OpenClaw test\n", stderr="")
            available, _ = is_openclaw_available()
        assert available is True
        assert mock_run.call_args.args[0][0] == "C:/custom/openclaw.exe"

    def test_npm_install_on_windows_is_found_and_run_with_node(self, monkeypatch, tmp_path):
        """npm on Windows installs openclaw.cmd, which subprocess does not find by its bare name."""
        entry = tmp_path / "node_modules" / "openclaw" / "openclaw.mjs"
        entry.parent.mkdir(parents=True)
        entry.touch()
        monkeypatch.setenv("OPENCLAW_COMMAND", "openclaw")
        monkeypatch.setattr(shutil, "which", lambda name: os.path.join(tmp_path, f"{name}.CMD"))
        with patch("src.openclaw_adapter.os.name", "nt"), patch("src.openclaw_adapter.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="OpenClaw test\n", stderr="")
            available, _ = is_openclaw_available()
        assert available is True
        assert mock_run.call_args.args[0] == ["node", str(entry), "--version"]

    def test_other_cmd_file_on_windows_is_unavailable(self, monkeypatch):
        monkeypatch.setenv("OPENCLAW_COMMAND", "C:/pnpm/openclaw.CMD")
        with patch("src.openclaw_adapter.os.name", "nt"), patch("src.openclaw_adapter.subprocess.run") as mock_run:
            available, reason = is_openclaw_available()
        assert available is False
        assert "npm" in reason
        mock_run.assert_not_called()

    def test_cli_reads_the_command_from_env_file(self, tmp_path):
        """The command line must see the same .env as the server."""
        shutil.copytree(Path(__file__).resolve().parent.parent / "src", tmp_path / "src")
        (tmp_path / ".env").write_text("OPENCLAW_COMMAND=from-env-file\n", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k != "OPENCLAW_COMMAND"}
        result = subprocess.run(
            [sys.executable, "-c", "import src.main, src.openclaw_adapter as a; print(a.get_openclaw_command())"],
            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60,
        )
        assert result.stdout.strip() == "from-env-file", result.stderr

    def test_not_found(self):
        with patch("src.openclaw_adapter.subprocess.run", side_effect=FileNotFoundError):
            available, reason = is_openclaw_available()
            assert available is False
            assert "not found" in reason

    def test_nonzero_exit(self):
        with patch("src.openclaw_adapter.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=1, stdout="", stderr="error")
            available, reason = is_openclaw_available()
            assert available is False
            assert "code 1" in reason

    def test_timeout(self):
        with patch("src.openclaw_adapter.subprocess.run", side_effect=__import__("subprocess").TimeoutExpired("openclaw", 10)):
            available, reason = is_openclaw_available()
            assert available is False
            assert "timed out" in reason


class TestAskOpenclaw:
    @pytest.mark.asyncio
    async def test_success(self):
        proc = _mock_process(stdout=_openclaw_json("Hello world"))
        with patch("src.openclaw_adapter.asyncio.create_subprocess_exec", return_value=proc):
            result = await ask_openclaw("say hello")
            assert result == "Hello world"

    @pytest.mark.asyncio
    async def test_uses_current_env_command_and_model(self, monkeypatch):
        monkeypatch.setenv("OPENCLAW_COMMAND", "C:/custom/openclaw.exe")
        monkeypatch.setenv("OPENCLAW_MODEL", "openai-codex/test-model")
        proc = _mock_process(stdout=_openclaw_json("Hello world"))
        with patch("src.openclaw_adapter.asyncio.create_subprocess_exec", return_value=proc) as mock_exec:
            result = await ask_openclaw("say hello")

        assert result == "Hello world"
        args = mock_exec.call_args.args
        assert args[0] == "C:/custom/openclaw.exe"
        assert args[args.index("--model") + 1] == "openai-codex/test-model"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("command", ["C:/pnpm/openclaw.CMD", "C:/custom/openclaw.bat"])
    async def test_prompt_never_goes_through_a_cmd_file(self, monkeypatch, command):
        """cmd.exe would run text after an '&' in the job posting as a command."""
        monkeypatch.setenv("OPENCLAW_COMMAND", command)
        with patch("src.openclaw_adapter.os.name", "nt"), patch(
            "src.openclaw_adapter.asyncio.create_subprocess_exec"
        ) as mock_exec:
            with pytest.raises(OpenClawError, match="install OpenClaw with npm"):
                await ask_openclaw("Python & echo injected")
        mock_exec.assert_not_called()

    @pytest.mark.asyncio
    async def test_nonzero_exit(self):
        proc = _mock_process(stdout="", stderr="gateway error", returncode=1)
        with patch("src.openclaw_adapter.asyncio.create_subprocess_exec", return_value=proc):
            with pytest.raises(OpenClawError, match="exited with code 1"):
                await ask_openclaw("test")

    @pytest.mark.asyncio
    async def test_invalid_json(self):
        proc = _mock_process(stdout="not json at all")
        with patch("src.openclaw_adapter.asyncio.create_subprocess_exec", return_value=proc):
            with pytest.raises(OpenClawError, match="invalid JSON"):
                await ask_openclaw("test")

    @pytest.mark.asyncio
    async def test_ok_false(self):
        proc = _mock_process(stdout=json.dumps({"ok": False, "error": "bad"}))
        with patch("src.openclaw_adapter.asyncio.create_subprocess_exec", return_value=proc):
            with pytest.raises(OpenClawError, match="ok=false"):
                await ask_openclaw("test")

    @pytest.mark.asyncio
    async def test_missing_outputs(self):
        proc = _mock_process(stdout=json.dumps({"ok": True}))
        with patch("src.openclaw_adapter.asyncio.create_subprocess_exec", return_value=proc):
            with pytest.raises(OpenClawError, match="missing outputs"):
                await ask_openclaw("test")

    @pytest.mark.asyncio
    async def test_empty_text(self):
        data = json.dumps({"ok": True, "outputs": [{"text": ""}]})
        proc = _mock_process(stdout=data)
        with patch("src.openclaw_adapter.asyncio.create_subprocess_exec", return_value=proc):
            with pytest.raises(OpenClawError, match="empty text"):
                await ask_openclaw("test")

    @pytest.mark.asyncio
    async def test_timeout(self):
        async def slow_create(*args, **kwargs):
            proc = AsyncMock()
            proc.communicate = AsyncMock(side_effect=asyncio.TimeoutError)
            proc.kill = MagicMock()
            proc.returncode = -1
            return proc

        with patch("src.openclaw_adapter.asyncio.create_subprocess_exec", side_effect=slow_create):
            with pytest.raises(OpenClawError, match="timed out"):
                await ask_openclaw("test", timeout=0.01)

    @pytest.mark.asyncio
    async def test_command_not_found(self):
        with patch("src.openclaw_adapter.asyncio.create_subprocess_exec", side_effect=FileNotFoundError):
            with pytest.raises(OpenClawError, match="not found"):
                await ask_openclaw("test")


class TestExtractJobPosting:
    @pytest.mark.asyncio
    async def test_extracts_job_text(self):
        extracted = "Job Title: Software Engineer\nCompany: TestCo"
        proc = _mock_process(stdout=_openclaw_json(extracted))
        with patch("src.openclaw_adapter.asyncio.create_subprocess_exec", return_value=proc):
            result = await extract_job_posting_with_openclaw("raw html content here")
            assert result == extracted

    @pytest.mark.asyncio
    async def test_prompt_includes_source_url(self):
        extracted = "Job Title: Software Engineer\nCompany: TestCo"
        proc = _mock_process(stdout=_openclaw_json(extracted))
        with patch("src.openclaw_adapter.asyncio.create_subprocess_exec", return_value=proc) as mock_exec:
            result = await extract_job_posting_with_openclaw(
                "raw html content here",
                source_url="https://example.com/jobs/123",
            )

        assert result == extracted
        args = mock_exec.call_args.args
        prompt = args[args.index("--prompt") + 1]
        assert prompt.startswith("Source URL: https://example.com/jobs/123")
        assert "raw html content here" in prompt
