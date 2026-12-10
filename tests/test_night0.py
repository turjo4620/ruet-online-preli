from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.main import app


def _find_night0_path() -> Path:
    candidates = [
        ROOT / "Night_Watch_Night_0.json",
        ROOT / "tests" / "Night_Watch_Night_0.json",
        Path("/working_dir/c_ff763b49bfc0e973/user_uploaded_files/ttl=63d/user_uploaded/Night_Watch_Night_0.json"),
    ]
    for p in candidates:
        if p.exists():
            return p
    raise FileNotFoundError("Night_Watch_Night_0.json not found")


async def run_night0(base_url: str | None = None) -> None:
    data = json.loads(_find_night0_path().read_text(encoding="utf-8"))
    deliveries = data["deliveries"]

    if base_url:
        client = httpx.AsyncClient(base_url=base_url, timeout=15.0)
    else:
        transport = httpx.ASGITransport(app=app)
        client = httpx.AsyncClient(transport=transport, base_url="http://test")

    async with client:
        # 1. Health check
        h = await client.get("/health")
        assert h.status_code == 200 and h.json() == {"status": "ok"}, f"Health failed: {h.status_code} {h.text}"

        # 2. Replay deliveries, sending OOO block [4, 3] concurrently (4 before 3 by 50ms)
        i = 0
        while i < len(deliveries):
            d = deliveries[i]
            if d.get("wave") == "ooo":
                block_id = d.get("block")
                block = []
                while i < len(deliveries) and deliveries[i].get("wave") == "ooo" and deliveries[i].get("block") == block_id:
                    block.append(deliveries[i])
                    i += 1
                # Order in Night 0 waves: [4, 3]
                ordered = sorted(block, key=lambda x: -x["event"]["seq"])

                async def _send_delayed(item, delay_s):
                    if delay_s:
                        await asyncio.sleep(delay_s)
                    resp = await client.post("/decide", json=item["event"])
                    return item, resp

                results = await asyncio.gather(
                    *(_send_delayed(item, idx * 0.05) for idx, item in enumerate(ordered))
                )
                for item, resp in results:
                    _assert_delivery(item, resp)
            else:
                resp = await client.post("/decide", json=d["event"])
                _assert_delivery(d, resp)
                i += 1


def _assert_delivery(expected: dict, resp: httpx.Response) -> None:
    seq = expected["event"]["seq"]
    assert resp.status_code == expected["status"], f"seq={seq} status {resp.status_code} != {expected['status']}: {resp.text}"
    got = resp.json()
    exp_body = expected["body"]
    for key in ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts"):
        if key in exp_body:
            assert got.get(key) == exp_body[key], f"seq={seq} mismatch on '{key}':\n  got={got.get(key)}\n  exp={exp_body[key]}"
    if "explanation" in exp_body:
        assert isinstance(got.get("explanation"), str) and len(got["explanation"]) > 0, f"seq={seq} missing explanation"


def test_night0() -> None:
    asyncio.run(run_night0(os.getenv("BASE_URL")))


if __name__ == "__main__":
    asyncio.run(run_night0(os.getenv("BASE_URL")))
    print("Night 0 PASSED 100%!")
