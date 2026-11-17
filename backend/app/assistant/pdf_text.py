"""Reading a PDF's text in a separate, short-lived process, so a hostile file can't take down the API.

A PDF is compressed, so a 20 MB file can unpack to gigabytes, and a crafted page can take minutes to read. The text
is extracted in a child process with a time limit and (on Linux, as in Docker) a memory limit, and capped in length.
If the child runs out of time or memory it is killed and the upload is refused; the API is unaffected. This module
imports only pypdf, so the child starts quickly.
"""
import io
import multiprocessing
import time

from pypdf import PdfReader
from pypdf.errors import PdfReadError

MEMORY_BYTES = 1_000_000_000  # the child's address space, where the system enforces it (Linux)


class Unreadable(Exception):
    """The reason, written for the user."""


def extract(data: bytes, max_pages: int, max_chars: int) -> tuple[int, list[tuple[int, str]]]:
    """The page count, and each page's text as (page number from 1, text). Runs in the child."""
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise Unreadable("That PDF is password-protected. Remove the password and attach it again.")
        if len(reader.pages) > max_pages:
            raise Unreadable(f"That PDF has {len(reader.pages)} pages; the limit is {max_pages}.")
        pages, total = [], 0
        for number, page in enumerate(reader.pages, 1):
            text = page.extract_text() or ""
            total += len(text)
            if total > max_chars:
                raise Unreadable(f"That PDF has more text than can be read (over {max_chars:,} characters).")
            pages.append((number, text))
    except PdfReadError:
        raise Unreadable("That PDF couldn't be read. It may be damaged.")
    return len(reader.pages), pages


def _child(data, max_pages, max_chars, pipe):
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))
    except (ImportError, ValueError, OSError):  # not enforced on macOS or Windows; the time limit still applies
        pass
    try:
        pipe.send(("ok", extract(data, max_pages, max_chars)))
    except Unreadable as exc:
        pipe.send(("refused", str(exc)))
    except Exception:  # MemoryError, or pypdf failing on a malformed file
        pipe.send(("refused", "That PDF couldn't be read. It may be damaged."))


def read(data: bytes, max_pages: int, max_chars: int, seconds: float) -> tuple[int, list[tuple[int, str]]]:
    """`extract` in a child process; Unreadable if it refuses the file, fails, or takes longer than `seconds`."""
    context = multiprocessing.get_context("spawn")  # a fresh interpreter, not a copy of the API's memory
    receive, send = context.Pipe(duplex=False)
    child = context.Process(target=_child, args=(data, max_pages, max_chars, send), daemon=True)
    child.start()
    send.close()
    deadline = time.monotonic() + seconds
    try:
        # Waits for the answer, but also notices a child that died (usually at the memory limit) without one: its end
        # of the pipe doesn't always close in time to wake a plain wait.
        while not receive.poll(0.1):
            if not child.is_alive() and not receive.poll(0):
                raise EOFError
            if time.monotonic() > deadline:
                raise Unreadable("That PDF took too long to read.")
        outcome, value = receive.recv()
    except EOFError:
        raise Unreadable("That PDF couldn't be read. It may be damaged or too large once unpacked.")
    finally:
        child.kill()
        child.join()
        receive.close()
    if outcome == "refused":
        raise Unreadable(value)
    return value
