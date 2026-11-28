"""Spike task-66.1: the entry module of the test agent (bound at /code).

``handle`` dispatches on ``invocation["op"]``. Each op is one measurement.
"""

import os
import threading
import time
from pathlib import Path

CHANNEL = None  # the bootstrap sets it
_KEEP = []


def _burn(ms):
    end = time.thread_time() + ms / 1000
    x = 0
    while time.thread_time() < end:
        x += 1
    return x


def _writer(path, mib, seconds):
    """Write ``mib`` MiB to unlinked files over ``seconds``, then keep them.

    Each file stays under the file size rlimit (64 MiB), so only the free
    space of the disk limits the total.
    """
    block = b"x" * (1024 * 1024)
    pause = seconds / max(mib, 1)
    fd = None
    for i in range(mib):
        if i % 48 == 0:
            fd = os.open(f"{path}{i}", os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
            Path(f"{path}{i}").unlink()
            _KEEP.append(fd)  # hold the blocks: no walk sees them
        try:
            os.write(fd, block)
        except OSError:
            break
        time.sleep(pause)


def handle(inv):  # noqa: PLR0911 - one branch per op
    op = inv.get("op", "echo")
    if op == "echo":
        return {"outputs": {"n": len(inv.get("data", ""))}}
    if op == "burn":
        _burn(inv["ms"])
        return {}
    if op == "calls":
        for i in range(inv["n"]):
            CHANNEL.call("ha.get_state", entity_id=f"sensor.x{i}")
        return {}
    if op == "alloc":
        data = bytearray(inv["mib"] * 1024 * 1024)
        return {"len": len(data)}
    if op == "pandas":
        import pandas as pd  # noqa: PLC0415

        df = pd.DataFrame({"a": range(1000), "b": range(1000)})
        return {"sum": int(df.sum().sum())}
    if op == "polars":
        import polars as pl  # noqa: PLC0415

        df = pl.DataFrame({"a": range(100000), "b": range(100000)})
        out = df.lazy().group_by(pl.col("a") % 10).agg(pl.col("b").sum()).collect()
        return {"rows": out.height, "threads": threading.active_count()}
    if op == "pyarrow":
        import pyarrow as pa  # noqa: PLC0415
        import pyarrow.compute as pc  # noqa: PLC0415

        arr = pa.array(range(1_000_000))
        return {"sum": pc.sum(arr).as_py(), "cpus": pa.cpu_count()}
    if op == "numpy":
        import numpy as np  # noqa: PLC0415

        a = np.random.default_rng(1).random((300, 300))
        return {"det": float(np.linalg.det(a @ a.T) > 0)}
    if op == "bg_write":
        t = threading.Thread(
            target=_writer,
            args=("/workspace/.bg", inv["mib"], inv["seconds"]),
            daemon=True,
        )
        t.start()
        return {"started": True}
    if op == "bg_burn":
        threading.Thread(target=_burn, args=(inv["ms"],), daemon=True).start()
        return {}
    if op == "threads":
        return {"threads": threading.active_count()}
    msg = f"unknown op {op}"
    raise ValueError(msg)
