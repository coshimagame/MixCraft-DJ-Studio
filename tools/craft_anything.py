"""Optional developer check for MixAble screenshots. No DJ or hardware imports."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import zlib

VERSION = "0.7.0"
EXE_HASH = "50db0f3671f305c9b2fef771f9b95d7ea4ae8079330775caaf9a3756b43bb753"
PORTABLE_HASH = "e0218caac57a20e909ffba9a8dacc8ff81c112d341572f268531548ac55f2959"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def local_file(path):
    if path.drive.startswith("\\\\") or str(path).startswith("//"):
        raise ValueError("Use a local file.")
    resolved = path.resolve(strict=True)
    if resolved.drive.startswith("\\\\") or not resolved.is_file():
        raise ValueError("Use a local file.")
    return resolved


def checked_cli(path):
    exe = local_file(path)
    portable = exe.with_name("portable.txt")
    if (digest(exe) != EXE_HASH or portable.is_symlink()
            or digest(portable) != PORTABLE_HASH):
        raise ValueError("Unexpected CLI or portable mode hash. Stop and verify the release.")
    return exe


def run(exe, *args, stdin=""):
    # No inherited auth tokens or global Codex home. No user-provided switches.
    home = str(exe.parent)
    env = dict.fromkeys(("USERPROFILE", "HOME", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP"), home)
    env["SYSTEMROOT"] = env["WINDIR"] = os.environ["SYSTEMROOT"]
    env["PATH"] = str(Path(env["SYSTEMROOT"]) / "System32")
    result = subprocess.run(
        [str(exe), "--clean-room", *args], cwd=exe.parent, env=env,
        input=stdin.encode(), capture_output=True, timeout=25, check=False,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode:
        raise ValueError(f"Craft Anything {args[0]} failed ({result.returncode}).")
    return result.stdout.decode("utf-8")


def test_png(red):
    # One known pixel change, no desktop capture and no uploaded assets.
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    blob = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes([0, red] + [0] * 12))) + chunk(b"IEND", b""))
    return {"base64": base64.b64encode(blob).decode("ascii")}


def image_file(path):
    path = local_file(path)
    if path.suffix.lower() != ".png" or path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("Expected a local PNG up to 32 MiB.")
    with path.open("rb") as stream:
        header = stream.read(24)
    if not header.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR") or len(header) != 24:
        raise ValueError("Invalid PNG header.")
    width, height = struct.unpack(">II", header[16:])
    if not 0 < width * height <= 16_777_216:
        raise ValueError("Expected a PNG up to 16 megapixels.")
    return {"path": str(path)}


def compare(exe, before, after, tolerance):
    params = json.dumps(dict(before=before, after=after, tolerance=tolerance))
    row = json.loads(run(exe, "web-pixels-compare", "--json", params))
    if row.get("operation") != "web_pixels_compare" or not row["environment"]["clean_room"]:
        raise ValueError("Unexpected comparison response.")
    return row["result"]


def mcp_probe(exe):
    calls = [
        dict(id=1, method="initialize", params=dict(
            protocolVersion="2025-03-26", capabilities={},
            clientInfo=dict(name="mixable-check", version="1.0"))),
        dict(method="notifications/initialized"),
        dict(id=2, method="tools/list", params={}),
        dict(id=3, method="tools/call", params=dict(
            name="core_evidence_show", arguments=dict(detail="summary"))),
    ]
    message = "".join(json.dumps(dict(jsonrpc="2.0", **c)) + "\n" for c in calls)
    lines = run(exe, "mcp", "--restricted", stdin=message).splitlines()
    responses = {row["id"]: row["result"] for row in map(json.loads, lines) if "id" in row}
    names = {tool["name"] for tool in responses[2]["tools"]}
    if "core_evidence_show" not in names or responses[3].get("isError", True):
        raise ValueError("Missing read-only evidence response.")
    return dict(server=responses[1]["serverInfo"], protocol=responses[1]["protocolVersion"],
                restricted_tools=len(names), evidence_ok=True)


def default_path():
    # Works in work/repo/tools and in outputs/craft-anything-20261217.
    here = Path(__file__).resolve()
    workspace = here.parents[2]
    if here.parent.parent.name == "outputs":
        workspace /= "work"
    return workspace / "craft-anything-20261217" / ("cli-" + VERSION) / "craft-anything-cli.exe"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", type=Path, default=default_path())
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="Version, synthetic pixel comparison and restricted MCP probe")
    diff = commands.add_parser("compare", help="Compare two permitted local PNGs")
    diff.add_argument("before", type=Path)
    diff.add_argument("after", type=Path)
    diff.add_argument("--tolerance", type=int, default=0)
    args = parser.parse_args()
    if sys.platform != "win32" or sys.version_info < (3, 11):
        parser.error("Windows x64 and Python 3.11+ required for this pinned release")
    try:
        exe = checked_cli(args.cli)
        if args.command == "check":
            version = run(exe, "--version").strip()
            if version != "craft-anything-cli " + VERSION:
                raise ValueError("Wrong CLI version.")
            controls = json.loads(run(exe, "commands"))
            probe = compare(exe, test_png(0), test_png(255), 0)
            if probe["differing_pixels"] != 1 or probe["total_pixels"] != 4:
                raise ValueError("Pixel control failed.")
            data = dict(version=version, cli_commands=len(controls), comparison=probe, mcp=mcp_probe(exe))
        else:
            if not 0 <= args.tolerance <= 255:
                raise ValueError("Tolerance must be 0..255.")
            data = compare(exe, image_file(args.before), image_file(args.after), args.tolerance)
        print(json.dumps(data, indent=2))
        if not data.get("comparable", True):
            return 2
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as err:
        parser.error(str(err))
    return 0


if __name__ == "__main__":
    sys.exit(main())
