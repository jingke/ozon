"""验证 Astra 的文字与图片输入。对应 api-access.md 建议的验证顺序。

用法: python scripts/verify_api.py
"""

from __future__ import annotations

import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image
from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.llm import chat, model_name


def main() -> None:
    load_dotenv()
    print(f"[1/2] {model_name()} 文字输入", flush=True)
    if chat("只回答 ASTRA_READY", max_tokens=2048).strip() != "ASTRA_READY":
        raise SystemExit("文字答复与预期不符")
    print("ASTRA_READY")
    print(f"[2/2] {model_name()} 图片输入", flush=True)
    with TemporaryDirectory() as directory:
        png = Path(directory) / "swatch.png"
        Image.new("RGB", (96, 96), "red").save(png)
        color = chat("这张图片的主体颜色是什么？只用中文回答颜色名称。", images=[png], max_tokens=2048)
    if "红" not in color:
        raise SystemExit("图片颜色与预期不符")
    print(color.strip())


if __name__ == "__main__":
    main()
