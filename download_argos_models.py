"""自动从 Argos Translate 官方模型库下载并安装简体中文 <-> 英文互译离线包。

说明：
- 仅下载简体中文（语言代码 zh）与英文（en）互译的两个模型包，不包含繁体中文（zt）。
- 下载后的 .argosmodel 文件会自动保存到项目目录 models/argos/（与程序源码中的配置路径一致），
  并同时安装到 Argos Translate，安装完成后即可在程序里直接启用「方案 A」。
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

# PyTorch 2.6+ 默认开启 torch.load(weights_only=True)，会拦截 Argos 内置旧格式 Stanza 权重 (gsdsimp.pt)
os.environ.setdefault("TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD", "1")

import argostranslate.package
import argostranslate.translate


APP_ROOT = Path(__file__).resolve().parent
TARGET_DIR = APP_ROOT / "models" / "argos"

# 严格使用 "zh"（简体中文）与 "en"（英文），排除 "zt"（Traditional Chinese 繁体中文）
TARGET_PAIRS: list[tuple[str, str, str]] = [
    ("zh", "en", "简体中文 → 英文"),
    ("en", "zh", "英文 → 简体中文"),
]


def _pick_latest_package(available_packages: list, from_code: str, to_code: str):
    """Find the latest official package strictly matching from_code -> to_code."""
    matches = [
        pkg
        for pkg in available_packages
        if pkg.from_code == from_code and pkg.to_code == to_code
    ]
    if not matches:
        return None
    matches.sort(key=lambda p: str(getattr(p, "package_version", "0")), reverse=True)
    return matches[0]


def download_and_install() -> int:
    TARGET_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[1/4] 目标模型存放目录：{TARGET_DIR}")

    print("[2/4] 正在连接 Argos Translate 官方模型库更新索引…")
    argostranslate.package.update_package_index()
    available = argostranslate.package.get_available_packages()
    print(f"      已获取到 {len(available)} 个官方语言包索引。")

    print("[3/4] 正在筛选并下载简体中文 (zh) <-> 英文 (en) 互译包…")
    for from_code, to_code, label in TARGET_PAIRS:
        pkg = _pick_latest_package(available, from_code, to_code)
        if pkg is None:
            print(f"  [错误] 未在官方索引中找到 {label} ({from_code} -> {to_code}) 语言包。")
            return 1

        version = getattr(pkg, "package_version", "unknown")
        print(f"  -> 开始下载 {label} ({from_code}->{to_code}, v{version})，请耐心等待…")
        downloaded_path = Path(pkg.download())

        # 保存一份到源码指定的 models/argos 目录，便于查看与离线备份
        filename = downloaded_path.name
        if not filename.endswith(".argosmodel"):
            filename = f"translate-{from_code}_{to_code}-{str(version).replace('.', '_')}.argosmodel"
        saved_path = TARGET_DIR / filename
        if downloaded_path.resolve() != saved_path.resolve():
            shutil.copy2(downloaded_path, saved_path)

        print(f"     已保存至：{saved_path}")
        print(f"     正在安装 {label} 到本地 Argos 环境…")
        argostranslate.package.install_from_path(str(saved_path))
        print(f"     安装完成：{label}")

    print("\n[4/4] 正在进行离线互译自检…")
    try:
        from app.offline_engine import _patch_argos_strictly_offline

        _patch_argos_strictly_offline()
    except Exception:
        pass

    zh_sample = "你好，这个翻译工具现在支持完全离线使用。"
    en_sample = "This translator now works completely offline."

    en_result = argostranslate.translate.translate(zh_sample, "zh", "en")
    zh_result = argostranslate.translate.translate(en_sample, "en", "zh")

    print(f"  中 → 英 测试：{zh_sample}")
    print(f"  输出结果    ：{en_result}")
    print(f"  英 → 中 测试：{en_sample}")
    print(f"  输出结果    ：{zh_result}")
    print("\n全部完成！现在可以在翻译软件「设置 → 方案 A」中点击「检测 Argos 语言包」直接使用了。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(download_and_install())
    except KeyboardInterrupt:
        print("\n已取消下载。")
        sys.exit(130)
    except Exception as exc:
        print(f"\n下载或安装过程中出错：{exc}")
        print("提示：如果下载缓慢或连接超时，请确认网络代理正常后重试。")
        sys.exit(1)
