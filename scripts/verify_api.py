"""API 连通性验证：文字 -> 视觉。对应 api-access.md 建议的验证顺序。

用法: python scripts/verify_api.py
"""

from __future__ import annotations

import sys
import zlib
import struct
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.llm import chat


def _make_test_png(path: Path) -> None:
    """生成 64x64 纯红色 PNG，避免外部图片依赖。"""
    w = h = 64
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * w for _ in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        c = tag + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c))

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )
    path.write_bytes(png)


def main() -> None:
    print("[1/2] 文字推理 ...", end=" ", flush=True)
    out = chat("用中文回复：连接正常", max_tokens=2048)
    print(f"OK -> {out.strip()[:50]}")

    print("[2/2] 图片理解 ...", end=" ", flush=True)
    png = Path("/tmp/ozon-vision-check.png")
    _make_test_png(png)
    out = chat(
        "这张图片的主体颜色是什么？只回答颜色名称。",
        images=[png],
        max_tokens=2048,
    )
    ok = "红" in out
    print(f"{'OK' if ok else 'UNEXPECTED'} -> {out.strip()[:50]}")
    if not ok:
        sys.exit(1)

    print("全部通过")


if __name__ == "__main__":
    main()
