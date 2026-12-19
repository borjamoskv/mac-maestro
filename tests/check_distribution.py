"""Check both archives and the installed console script without using any UI actions."""

import asyncio
import json
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from importlib.metadata import version
from importlib.resources import files
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import mac_maestro
from mac_maestro.diagnostics import source_fingerprint

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src" / "mac_maestro"
EXPECTED = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]


def check_archives(folder: Path) -> None:
    (wheel,) = folder.glob("*.whl")
    (source,) = folder.glob("*.tar.gz")
    with tarfile.open(source) as sdist, zipfile.ZipFile(wheel) as binary:
        assert binary.testzip() is None
        assert not any(m.issym() or m.islnk() for m in sdist.getmembers())
        for name in sdist.getnames() + binary.namelist():
            path = PurePosixPath(name)
            assert not path.is_absolute() and ".." not in path.parts
            assert not name.endswith((".bak", ".pyc", ".DS_Store")), name
            assert not {".git", ".venv", "__pycache__"}.intersection(path.parts)
        (top,) = {PurePosixPath(p).parts[0] for p in sdist.getnames()}
        assert sdist.getmember(f"{top}/CHANGELOG.md").isfile()
        for path in PACKAGE.rglob("*"):
            if path.suffix not in {".swift", ".py", ".typed"}:
                continue
            rel = path.relative_to(PACKAGE).as_posix()
            stream = sdist.extractfile(f"{top}/src/mac_maestro/{rel}")
            assert stream is not None
            expected = path.read_bytes()
            assert stream.read() == expected, rel
            assert binary.read(f"mac_maestro/{rel}") == expected, rel
            assert files("mac_maestro").joinpath(rel).read_bytes() == expected, rel


def check_local_command() -> None:
    command = Path(sys.executable).with_name("mac-maestro-local")
    with TemporaryDirectory() as directory:
        for option, marker in (("--doctor", "Red bloqueada"), ("--demo", "verificados  2")):
            run = subprocess.run(
                [command, option], capture_output=True, timeout=30, cwd=directory
            )
            assert run.returncode == 0 and marker.encode() in run.stdout, run.stderr
        assert not list(Path(directory).iterdir())
    print("PASS mac-maestro-local, offline preflight and two verified simulated steps")


def check_trace_diff() -> None:
    with TemporaryDirectory() as directory:
        before, after = Path(directory) / "before.json", Path(directory) / "after.ndjson"
        trace = mac_maestro.RunTrace(
            ok=True, verification_status="verified", may_have_modified=True
        )
        before.write_text(trace.to_json(), encoding="utf-8")
        command = [Path(sys.executable).with_name("mac-maestro-diff"), before, after]
        for expected in (0, 1, 2):
            after.write_text(trace.to_ndjson() if expected != 2 else "{", encoding="utf-8")
            run = subprocess.run(command, capture_output=True, timeout=30, cwd=directory)
            assert run.returncode == expected, run.stderr
            if expected == 2:
                assert not run.stdout and b"Invalid or incomplete" in run.stderr
            else:
                result = json.loads(run.stdout)
                assert result["ok"] is (expected == 0)
                assert result["after"]["verification_status"] == trace.verification_status
                trace.verification_status = "unverified"
        print("PASS mac-maestro-diff, JSON/NDJSON, exit codes 0/1/2")


async def check_stdio() -> None:
    assert not Path(mac_maestro.__file__).resolve().is_relative_to(PACKAGE)
    assert version("mac-maestro") == EXPECTED
    params = StdioServerParameters(
        command=str(Path(sys.executable).with_name("mac-maestro-mcp")), args=[]
    )
    async with asyncio.timeout(60), stdio_client(params) as (r, w), ClientSession(r, w) as session:
        server = await session.initialize()
        assert server.serverInfo.name == "mac-maestro" and server.serverInfo.version == EXPECTED
        tools = {t.name: t for t in (await session.list_tools()).tools}
        assert len(tools) == 14
        for name in ("click_element", "click_visual_target"):
            assert "verify" in tools[name].inputSchema["properties"]
        result = await session.call_tool("get_runtime_status", {})
        info = result.structuredContent
        assert info and not result.isError and info == json.loads(result.content[0].text)
        assert (
            info["mode"] == "strict_background" and not info["visual"]["foreground_click_enabled"]
        )
        assert (
            info["source"]["matches_startup"] and info["source"]["current"] == source_fingerprint()
        )
        assert info["package_version"] == EXPECTED
        print(f"PASS mac-maestro {EXPECTED}, MCP {version('mcp')}, 14 tools, sources match")


if __name__ == "__main__":
    check_archives(Path(sys.argv[1]))
    check_trace_diff()
    check_local_command()
    asyncio.run(check_stdio())
