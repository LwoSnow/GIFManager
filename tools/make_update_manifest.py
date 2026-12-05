"""Build the update manifest published beside a release.

The updater reads a small JSON document instead of scraping the release page: it
is stable, cheap and can carry a SHA-256 and an MD5 per platform. GitHub's API
already exposes a `digest` for uploaded assets, but only SHA-256, only after the
release exists, and only through the rate-limited API - so the manifest is built
here, from the files this run actually produced, and uploaded with them.

Usage:

    python tools/make_update_manifest.py --version 2.0.0 \
        --repo LwoSnow/GIFManager --out latest.json dist/*.exe dist/*.zip ...

The output is written atomically (temporary file + replace), so a half-written
manifest can never be published by a later step.

在发布旁构建更新清单。

更新器读取一个小型 JSON 文档，而不是抓取发布页面：它稳定、廉价，并且可为每个平台携带
SHA-256 与 MD5。GitHub 的 API 确实为上传的资产暴露 `digest`，但只有 SHA-256、只在发布
创建之后、且只能经受限流的 API——因此清单在此由本次构建实际产出的文件生成，并与它们一起
上传。

用法：

    python tools/make_update_manifest.py --version 2.0.0 \
        --repo LwoSnow/GIFManager --out latest.json dist/*.exe dist/*.zip ...

输出以原子方式写入（临时文件 + 替换），因此后续步骤绝不可能发布一份写了一半的清单。
"""
import argparse
import base64
import hashlib
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gifmanager.core import updater as updater_core  # noqa: E402

# The SAME table the running updater uses, imported rather than copied. Two hand-kept
# copies drifted once already (this file did not list `.zip` for Linux while the updater
# did), so a release that only provided a format one of them knew about produced a
# manifest missing that platform while the GitHub fallback would have offered it.
# 与运行中的更新器使用"同一张"表：直接导入而不是复制。两份手工维护的副本已经漂移过一次
#（本文件的 Linux 没有 `.zip`，而更新器有），于是只提供其中一方认识的格式的发布会生成一份
# 缺少该平台的清单，而 GitHub 回退本会提供它。
PLATFORM_PREFERENCES = updater_core.ASSET_PREFERENCES

CHUNK = 1024 * 1024


def digest_file(path):
    # SHA-256 and MD5 of one file, read once in large chunks.
    # 一个文件的 SHA-256 与 MD5，以大块读取一次完成。
    sha = hashlib.sha256()
    md5 = hashlib.md5()
    size = 0
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(CHUNK)
            if not chunk:
                break
            sha.update(chunk)
            md5.update(chunk)
            size += len(chunk)
    return {"sha256": sha.hexdigest(), "md5": md5.hexdigest(), "size": size}


def choose_asset(paths, platform):
    # The first path whose lowercase name matches a preferred fragment.
    # 名字（小写）命中优先片段的第一个路径。
    for fragments in PLATFORM_PREFERENCES.get(platform, ()):
        for path in paths:
            name = os.path.basename(path).lower()
            if any(fragment in name for fragment in fragments):
                return path
    return None


def sign_asset(entry, private_key):
    # Sign the canonical asset payload with an Ed25519 key.
    # 用 Ed25519 私钥签名规范的资产载荷。
    from gifmanager.core import updater

    signature = private_key.sign(updater.canonical_asset_payload(entry))
    return base64.b64encode(signature).decode("ascii")


def load_private_key(path):
    # Read a PEM Ed25519 private key, or explain why it cannot be used.
    # 读取 PEM Ed25519 私钥，或说明为何无法使用。
    from cryptography.hazmat.primitives import serialization

    with open(path, "rb") as handle:
        return serialization.load_pem_private_key(handle.read(), password=None)


def build_manifest(paths, version, repo, published="", private_key=None):
    # The manifest dict: version, date, and one asset entry per platform found.
    # 清单字典：版本、日期，以及每个找到的资产对应的平台条目。
    assets = {}
    for platform in PLATFORM_PREFERENCES:
        chosen = choose_asset(paths, platform)
        if chosen is None:
            continue
        info = digest_file(chosen)
        name = os.path.basename(chosen)
        entry = {
            "url": (f"https://github.com/{repo}/releases/download/"
                    f"v{version}/{name}"),
            "sha256": info["sha256"],
            "md5": info["md5"],
            "size": info["size"],
            # Cover the release identity too: without these the signature can be
            # replayed under a downgraded `version` or another platform key.
            # 同时覆盖发布身份：缺少它们时，签名可被换到降级后的 `version` 或另一个平台键下
            # 重放。
            "version": version,
            "platform": platform,
        }
        if private_key is not None:
            entry["signature"] = sign_asset(entry, private_key)
        assets[platform] = entry
    return {
        "version": version,
        "published": published,
        "assets": assets,
    }


def write_manifest(manifest, destination):
    # Atomic write, so a crash cannot leave a truncated JSON file behind.
    # 原子写入，崩溃不会留下被截断的 JSON 文件。
    directory = os.path.dirname(os.path.abspath(destination)) or "."
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=directory, delete=False,
        prefix=".manifest-", suffix=".json")
    try:
        json.dump(manifest, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        os.replace(handle.name, destination)
    except BaseException:
        handle.close()
        try:
            os.remove(handle.name)
        except OSError:
            pass
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build the update manifest")
    parser.add_argument("--version", required=True)
    parser.add_argument("--repo", required=True,
                        help="owner/name, used to build release asset URLs")
    parser.add_argument("--out", required=True)
    parser.add_argument("--published", default="")
    parser.add_argument("--signing-key", default="",
                        help="PEM Ed25519 private key; omit for an unsigned manifest")
    parser.add_argument("files", nargs="+")
    args = parser.parse_args(argv)
    existing = [path for path in args.files if os.path.isfile(path)]
    private_key = load_private_key(args.signing_key) if args.signing_key else None
    manifest = build_manifest(existing, args.version, args.repo,
                              published=args.published,
                              private_key=private_key)
    if not manifest["assets"]:
        print("no release asset matched a known platform", file=sys.stderr)
        return 2
    write_manifest(manifest, args.out)
    print(f"wrote {args.out}: " + ", ".join(sorted(manifest["assets"])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
