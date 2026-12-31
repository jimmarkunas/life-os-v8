"""The words of a PDF that holds real text. The parsing is done by pypdf (vendor/, pinned in gateway/packages.txt) in a
short process of its own: it gets the bytes on its input, no environment and so no login, and writes no file. Its time and
memory are capped, so a damaged or hostile file ends that process and nothing else. No picture is read."""

import io
import json
import resource
import signal
import subprocess
import sys
import types
from pathlib import Path

BYTES, PAGES, CHARS = 5_000_000, 200, 200_000
SECONDS = 15
MEMORY = 80_000_000  # the whole gateway may hold 512 MB: over it the server swaps, and only when that fails is all of it stopped


def read(data, seconds=SECONDS):
    """-> (text, None), or (None, why): too_large (also in time, memory or pages), scan_no_text, unreadable (damaged, or it
    needs a password), failed when the reader itself could not run, or late when the caller had less than SECONDS left."""
    if len(data) > BYTES:
        return None, "too_large"
    if seconds <= 0:
        return None, "late"
    command = [sys.executable, "-I", "-B", str(Path(__file__).resolve())]
    try:
        done = subprocess.run(
            command, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=min(SECONDS, seconds), env={}, check=False
        )
        if done.returncode == -signal.SIGXCPU:
            return None, "too_large"
        text, why = json.loads(done.stdout)
        return text, why
    except subprocess.TimeoutExpired:
        return None, "too_large" if seconds >= SECONDS else "late"
    except (OSError, ValueError):
        return None, "failed"


def _cap():
    limits = [(resource.RLIMIT_CPU, SECONDS, SECONDS + 1), (resource.RLIMIT_FSIZE, 0, 0)]  # equal CPU limits: Linux sends SIGKILL
    if sys.platform == "linux":  # macOS does not hold a process to it
        limits.append((resource.RLIMIT_DATA, MEMORY, MEMORY))
    for what, soft, hard in limits:
        resource.setrlimit(what, (soft, hard))


def _pypdf():
    sys.path.append(str(Path(__file__).resolve().parents[2] / "vendor"))
    try:  # pypdf looks for RC4 where cryptography 43 put it; the server has 41, and without this AES files stay shut
        from cryptography.hazmat.primitives.ciphers import algorithms

        name = "cryptography.hazmat.decrepit"
        if hasattr(algorithms, "ARC4"):
            for part in (name, f"{name}.ciphers"):
                sys.modules.setdefault(part, types.ModuleType(part))
            sys.modules.setdefault(f"{name}.ciphers.algorithms", algorithms)
    except ImportError:
        pass  # only AES files need it
    import pypdf

    return pypdf


def _words(pypdf, data):
    pages, out, size = pypdf.PdfReader(io.BytesIO(data)).pages, [], 0
    if len(pages) > PAGES:
        return None, "too_large"
    if not len(pages):
        return None, "unreadable"
    for page in pages:
        out.append(page.extract_text())
        size += len(out[-1])
        if size >= CHARS:
            break
    text = "\n".join(out)[:CHARS].replace("\0", "").encode("utf-8", "replace").decode()
    return (text, None) if text.strip() else (None, "scan_no_text")


def _main():
    _cap()
    pypdf = _pypdf()
    try:
        answer = _words(pypdf, sys.stdin.buffer.read(BYTES + 1))
    except MemoryError:
        answer = None, "too_large"
    except Exception:  # noqa: BLE001  whatever a broken file does to the parser
        answer = None, "unreadable"
    print(json.dumps(answer))


if __name__ == "__main__":
    _main()
