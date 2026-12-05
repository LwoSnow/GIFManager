"""In-place updater: check, download, verify, install.

# The three decisions this module makes

**1. Where the release list comes from.** A single JSON manifest at a fixed URL,
overridable by environment variable so a fork or an internal mirror works without a
code change. The manifest is the primary source because it is small, stable and can
carry a SHA-256 per asset.

**1a. And when that manifest does not exist.** It was never published: the repository
has no `releases/latest.json`, and the URL pointed at an account that does not exist.
A check that can only 404 is not a check, so an unreachable or invalid manifest falls
back to the GitHub Releases API. That fallback costs the unauthenticated rate limit
(60 requests per hour, one per application start at most) and nothing else; the
manifest stays authoritative when it is present, and an explicit URL never falls back,
so a mirror or a test is never silently bypassed.

**2. How the download is verified.** SHA-256 against a digest published IN the
manifest, plus a size check before hashing so a truncated transfer fails fast. This is
integrity, NOT authenticity: an attacker who can rewrite the manifest can rewrite the
digest. Saying so matters, because "we check the hash" is easy to read as "we verify
the publisher". Real authenticity needs a signature whose key ships with the
application, which is a key-management problem rather than a code problem and is
therefore left as a documented gap rather than half-done. A release that carries
NEITHER a digest NOR a size is refused: an unverifiable installer is not an update.

**3. What "install" means per platform.** This is where an in-place updater stops
being portable. Windows can hand an installer to the shell and exit; macOS replaces a
bundle and needs a relaunch; Linux has a package manager the user owns, so the honest
answer is "download and tell the user", not "silently replace files the package
manager will overwrite on the next upgrade".

# 原地更新器：检查、下载、校验、安装。

# 本模块做的三个决定

**1. 发布列表从哪来。** 一个固定在某个 URL 的 JSON 清单，可由环境变量覆盖，使分支或内部
镜像无需改代码即可工作。清单是"主要"来源，因为它小、稳定，并且可以为每个资产携带 SHA-256。

**1a. 而那份清单不存在时。** 它从未被发布过：仓库里没有 `releases/latest.json`，而原来的
URL 还指向一个不存在的账号。一个只能 404 的检查不算检查，因此清单不可达或无效时回退到
GitHub Releases API。该回退只花掉未认证的限流额度（每小时 60 次，每次启动至多一次），别无
其它代价；清单存在时仍是权威来源，而显式传入的 URL 永不回退，所以镜像与测试不会被悄悄绕过。

**2. 下载如何校验。** 用清单里"发布"的摘要做 SHA-256，并在哈希前先查大小，使被截断的传输
快速失败。这是"完整性"而非"真实性"：能改写清单的攻击者也能改写摘要。说明这一点很重要，因为
"我们检查了哈希"很容易被读成"我们验证了发布者"。真正的真实性需要一个随应用发布的密钥签名，
那是密钥管理问题而非代码问题，因此作为已记录的缺口保留，而不是做一半。既没有摘要、也没有
大小的发布会被拒绝：一个无法校验的安装包不是更新。

**3. 各平台上"安装"意味着什么。** 这正是原地更新器不再可移植的地方。Windows 可以把安装包
交给外壳并退出；macOS 替换 bundle 且需要重启；Linux 有属于用户的包管理器，因此诚实的答案是
"下载并告知用户"，而不是"静默替换那些包管理器下次升级会覆盖的文件"。
"""
import base64
import hashlib
import json
import logging
import os
import re
import shutil
import ssl
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from gifmanager import __version__
from gifmanager.core import paths, version as version_core

log = logging.getLogger("GIFManager")

# Where the release manifest lives. Overridable because a fork, an internal mirror or
# an air-gapped deployment must not require a code change to point somewhere else.
# The owner is the project's real account: it used to say `GIFManager/GIFManager`,
# an account that does not exist, so every check ended in HTTP 404.
# 发布清单所在位置。可覆盖，因为分支、内部镜像或隔离部署不应为了指向别处而改代码。
# owner 是项目真实的账号：它曾写成 `GIFManager/GIFManager`，一个不存在的账号，因此每次
# 检查都以 HTTP 404 结束。
MANIFEST_ENV = "GIFMANAGER_UPDATE_MANIFEST"
DEFAULT_MANIFEST_URL = (
    "https://github.com/LwoSnow/GIFManager/releases/latest/download/latest.json")

# The fallback release list: GitHub's "latest release" endpoint for the same
# repository. Used only when the manifest is unreachable or unusable, and never when
# the caller passed an explicit URL. See decision 1a in the module docstring.
# 回退的发布列表：同一仓库的 GitHub "latest release" 端点。仅在清单不可达或不可用时使用，
# 调用方显式传入 URL 时绝不使用。见模块文档里的决定 1a。
GITHUB_API_LATEST = (
    "https://api.github.com/repos/LwoSnow/GIFManager/releases/latest")

# Asset name fragments to prefer per platform, most specific first. A release carries
# every package format, so "the first asset" would offer a Windows installer to a Linux
# user; matching by the platform's own formats is what keeps the fallback honest.
# 各平台优先的资产名片段，最具体的在前。一次发布会带上所有包格式，因此"第一个资产"会把
# Windows 安装包提供给 Linux 用户；按平台自身格式匹配才是让回退保持诚实的东西。
ASSET_PREFERENCES = {
    "windows": (("-setup-",), (".exe",), (".zip",)),
    "linux": ((".appimage",), (".deb",), (".pkg.tar.zst",), (".bin",),
              (".zip",)),
    "macos": ((".dmg",), (".zip",)),
}

# Largest manifest the updater will read. A manifest is a small JSON document; without
# a cap a hostile (or broken) server could stream until memory runs out.
# 更新器愿意读取的最大清单大小。清单是一份小 JSON 文档；没有上限时，恶意（或损坏的）服务器
# 可以一直推流直到内存耗尽。
MAX_MANIFEST_BYTES = 2 * 1024 * 1024

# Extension whitelist for a staged installer. A path suffix is taken from the manifest's
# URL, so it must never be able to name an arbitrary file.
# 暂存安装包的扩展名白名单。后缀取自清单里的 URL，因此它绝不能用来命名任意文件。
SAFE_SUFFIXES = (".exe", ".msi", ".zip", ".dmg", ".pkg", ".appimage", ".deb",
                 ".rpm", ".zst", ".bin", ".flatpak")


def normalize_platform_key(platform_key=""):
    # Map a `sys.platform`-style key onto the manifest's asset keys.
    #
    # `platform.current().key` is `sys.platform` ("win32"/"darwin"/"linux"), while a
    # manifest names its entries "windows"/"macos"/"linux". The mismatch made every
    # check on Windows and macOS answer "the manifest carries no package for win32" -
    # i.e. the update feature was completely dead on the two platforms that ship an
    # installer, and the error pointed at the manifest instead of at the key.
    # 把 `sys.platform` 风格的键映射到清单的资产键上。
    #
    # `platform.current().key` 是 `sys.platform`（"win32"/"darwin"/"linux"），而清单的条目标
    # 为 "windows"/"macos"/"linux"。这一不一致使 Windows 与 macOS 上的每次检查都回答
    # "the manifest carries no package for win32"——也就是说，在两个提供安装包的平台上更新
    # 功能完全失效，而错误指向的是清单而不是键。
    key = str(platform_key or "").strip().lower()
    if not key:
        # No fallback to `sys.platform` here: this module is in `core`, which may not
        # inspect the OS (the layering check enforces it). The front-end always passes
        # `platform.current().key`; an empty key is reported honestly instead of guessed.
        # 此处"不"回退到 `sys.platform`：本模块位于 `core`，不得探测操作系统（分层检查强制
        # 这一点）。前端总是传入 `platform.current().key`；空键被如实报告，而不是猜一个。
        return ""
    if key.startswith("win") or key in ("cygwin", "msys"):
        return "windows"
    if key in ("darwin", "mac", "macos", "osx"):
        return "macos"
    if key.startswith("linux"):
        return "linux"
    return key

# Timeouts. A metadata fetch is small and should be fast; an installer is large and
# legwork is expected, so the two are separate rather than one compromise value.
# 超时。元数据获取很小且应当很快；安装包很大且预期要花时间，因此两者分开，而不是取一个折中值。
MANIFEST_TIMEOUT_S = 10
DOWNLOAD_TIMEOUT_S = 120

# Read in chunks so a large download does not sit in memory and progress can be
# reported per chunk rather than only at the end.
# 分块读取，使大文件不会常驻内存，且进度可按块报告而不是只在结束时。
CHUNK_BYTES = 64 * 1024

# How the download ended. Strings rather than an enum because they are compared
# against dict values that cross into QML.
# 下载的结局。用字符串而非枚举，因为它们要与跨入 QML 的字典取值比较。
STATE_OK = "ok"
STATE_NO_UPDATE = "no-update"
STATE_UNREACHABLE = "unreachable"
STATE_INVALID = "invalid"
STATE_CORRUPT = "corrupt"
STATE_DISABLED = "disabled"


def manifest_url():
    return (os.environ.get(MANIFEST_ENV) or "").strip() or DEFAULT_MANIFEST_URL


def current_version():
    return __version__


PUBLIC_KEY_FILE = "update_signing_key.pem"


def public_key_path():
    # The bundled Ed25519 public key. It ships in `resources/`, so verifying a
    # signature needs no network and no trust in the server that served the file.
    # 随包的 Ed25519 公钥。它位于 `resources/`，因此校验签名既无需网络，也无需信任提供文件的
    # 服务器。
    from gifmanager.core import paths

    return os.path.join(paths.resources_dir(), PUBLIC_KEY_FILE)


def canonical_asset_payload(asset):
    # The exact bytes a signature covers: the download fields PLUS the version
    # and platform they belong to. Without the latter two, a valid signature for
    # one release's asset could be replayed under a different `version` (a
    # downgrade) or pasted under a different platform key.
    # 签名覆盖的确切字节：下载字段，外加它们所属的版本与平台。缺少后两者时，某次发布的
    # 合法资产签名可以被换到另一个 `version` 下重放（降级），或被贴到另一个平台键下。
    fields = {key: asset.get(key) for key in
              ("url", "sha256", "md5", "size", "version", "platform")
              if asset.get(key) not in (None, "")}
    return json.dumps(fields, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def verify_asset_signature(asset, signature):
    # True when `signature` (base64 Ed25519) verifies against the bundled key.
    # A missing key or a malformed signature is False, never an exception.
    # `signature`（base64 Ed25519）对随包公钥校验通过时为 True。公钥缺失或签名格式错误都
    # 返回 False，绝不抛异常。
    if not signature:
        return False
    try:
        from cryptography.hazmat.primitives import serialization

        with open(public_key_path(), "rb") as handle:
            key = serialization.load_pem_public_key(handle.read())
        key.verify(base64.b64decode(signature, validate=True),
                   canonical_asset_payload(asset))
        return True
    except Exception as exc:
        log.warning("updater: signature verification failed: %s", exc)
        return False


def _coerce_size(value):
    # A manifest is network input: `size` may be a string, a float, a list or absent.
    # `int("not-a-number")` used to raise out of `parse_manifest`, violating the
    # "check_for_update never raises" contract.
    # 清单是网络输入：`size` 可能是字符串、浮点、列表或缺失。`int("not-a-number")` 过去会
    # 从 `parse_manifest` 抛出异常，违反"check_for_update 绝不抛错"的契约。
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, number)


def parse_manifest(payload, platform_key=""):
    # Extract the release information from a manifest, or explain what is wrong.
    #
    # A dict rather than a dataclass because the result crosses into QML, where a
    # mapping is what the bindings read.
    #
    # # One manifest, several platforms
    #
    # The document published beside a release carries an `assets` mapping
    # (`windows` / `linux` / `macos`), each with its own URL and hashes. Selecting by
    # `platform_key` is what stops a Linux updater from offering the Windows
    # installer. The older single-asset shape (`asset` + `url`) is still accepted so
    # an existing mirror keeps working.
    # 从清单中提取发布信息，或说明问题所在。
    #
    # 用字典而非数据类，因为结果要跨入 QML，而那里的绑定读取的是映射。
    #
    # # 一份清单，多个平台
    #
    # 发布旁公布的文档带有 `assets` 映射（`windows` / `linux` / `macos`），每个平台有
    # 自己的 URL 与哈希。按 `platform_key` 选择正是防止 Linux 更新器提供 Windows 安装包
    # 的东西。旧的单资产形状（`asset` + `url`）仍被接受，使现有镜像继续可用。
    if not isinstance(payload, dict):
        return {"ok": False, "reason": "the manifest is not a JSON object"}
    key = normalize_platform_key(platform_key)
    assets = payload.get("assets")
    if isinstance(assets, dict):
        entry = assets.get(key)
        if not isinstance(entry, dict):
            return {"ok": False,
                    "reason": (f"the manifest carries no package for "
                               f"{key or 'this platform'}")}
        payload = dict(payload)
        payload.update(entry)
    latest = payload.get("version") or payload.get("tag_name") or ""
    # Tags are hand-written ("Update-v1.0.6"), so the dotted version is searched for
    # instead of assuming the whole string is one.
    # 标签是手写的（"Update-v1.0.6"），因此搜索点分版本号，而不是假定整串就是版本号。
    parsed = version_core.parse_tag_version(str(latest))
    if parsed is None:
        return {"ok": False,
                "reason": f"the manifest has no usable version (got {latest!r})"}
    asset = payload.get("asset") or payload.get("url") or ""
    if not asset:
        return {"ok": False, "reason": "the manifest names no download"}
    size = _coerce_size(payload.get("size"))
    sha256 = str(payload.get("sha256") or "").lower()
    md5 = str(payload.get("md5") or "").lower()
    return {
        "ok": True,
        "version": version_core.format_version(parsed),
        "versionTuple": parsed,
        "url": str(asset),
        "sha256": sha256,
        "md5": md5,
        "size": size,
        "notes": str(payload.get("notes") or ""),
        "published": str(payload.get("published") or ""),
        # Absent on purpose in the default manifest, and reported when present so the
        # UI can show that the check is weaker than it looks.
        # 默认清单中刻意没有，存在时会上报，使界面能显示该校验比看上去更弱。
        "signature": str(payload.get("signature") or ""),
        "signaturePresent": bool(payload.get("signature")),
        "signatureValid": verify_asset_signature(
            {"url": str(asset), "sha256": sha256, "md5": md5, "size": size,
             "version": version_core.format_version(parsed), "platform": key},
            str(payload.get("signature") or "")),
    }


def choose_asset(assets, platform_key=""):
    # Pick the download that belongs to this platform from a GitHub release's asset
    # list, or None when the release carries nothing this platform can install.
    #
    # Returning None is the honest answer: a Windows installer offered on Linux would
    # download fine and then do nothing, which is worse than "no update available".
    # 从 GitHub 发布的资产列表中挑出属于本平台的下载；该发布不携带本平台可安装的内容时返回
    # None。
    #
    # 返回 None 才是诚实的答案：把 Windows 安装包提供给 Linux 会下载成功、然后什么也做不了，
    # 这比"没有可用更新"更糟。
    preferences = ASSET_PREFERENCES.get(normalize_platform_key(platform_key), ())
    usable = [asset for asset in assets or []
              if isinstance(asset, dict) and asset.get("browser_download_url")]
    for fragments in preferences:
        for asset in usable:
            name = str(asset.get("name") or "").lower()
            if any(fragment in name for fragment in fragments):
                return asset
    return None


def release_from_github(payload, platform_key=""):
    # Turn a GitHub "latest release" response into the same release description a
    # manifest produces, or None when it names no install this platform can use.
    # 把 GitHub "latest release" 响应转成与清单同样的发布描述；当它没有点名本平台可用的
    # 安装包时返回 None。
    if not isinstance(payload, dict):
        return None
    tag = payload.get("tag_name") or payload.get("name") or ""
    parsed_version = version_core.parse_tag_version(str(tag))
    if parsed_version is None:
        return None
    asset = choose_asset(payload.get("assets") or [], platform_key)
    if asset is None:
        return None
    digest = str(asset.get("digest") or "").lower()
    if digest.startswith("sha256:"):
        digest = digest[len("sha256:"):]
    transformed = parse_manifest({
        "version": version_core.format_version(parsed_version),
        "url": asset.get("browser_download_url") or "",
        "size": asset.get("size") or 0,
        "sha256": digest,
        "notes": payload.get("body") or "",
        "published": payload.get("published_at") or "",
    })
    return transformed if transformed.get("ok") else None


def _fetch_json(target):
    # Fetch one JSON document. Returns `(payload, failure)`: exactly one is not None.
    # 获取一份 JSON 文档。返回 `(payload, failure)`：两者恰好一个不为 None。
    request = urllib.request.Request(
        target, headers={"User-Agent": f"GIFManager/{current_version()}",
                         "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request,
                                    timeout=MANIFEST_TIMEOUT_S) as response:
            # A manifest is a small JSON document. Reading without a limit lets a
            # hostile or broken server stream until the process runs out of memory.
            # 清单是一份小 JSON 文档。无上限地读取会让恶意或损坏的服务器一直推流直到进程耗尽内存。
            raw = response.read(MAX_MANIFEST_BYTES + 1)
    except urllib.error.HTTPError as exc:
        return None, {"state": STATE_UNREACHABLE,
                      "reason": f"the server answered {exc.code}"}
    except urllib.error.URLError as exc:
        return None, {"state": STATE_UNREACHABLE,
                      "reason": f"could not reach the server ({exc.reason})"}
    except (ssl.SSLError, OSError) as exc:
        return None, {"state": STATE_UNREACHABLE, "reason": str(exc)}

    if len(raw) > MAX_MANIFEST_BYTES:
        return None, {"state": STATE_INVALID,
                      "reason": "the manifest is too large to be a release manifest"}

    try:
        return json.loads(raw.decode("utf-8")), None
    except (UnicodeDecodeError, ValueError) as exc:
        return None, {"state": STATE_INVALID,
                      "reason": f"the manifest is not valid JSON ({exc})"}


def _compare(parsed):
    # Build the answer a front-end consumes from a parsed release description.
    # 根据已解析的发布描述构建前端使用的答复。
    newer = version_core.is_newer(parsed["version"], current_version())
    result = {
        "state": STATE_OK if newer else STATE_NO_UPDATE,
        "ok": newer,
        "current": current_version(),
        "latest": parsed["version"],
        "url": parsed["url"],
        "sha256": parsed["sha256"],
        "md5": parsed.get("md5", ""),
        "size": parsed["size"],
        "notes": parsed["notes"],
        "published": parsed["published"],
        "signed": bool(parsed.get("signatureValid")),
        "signatureValid": bool(parsed.get("signatureValid")),
        "signaturePresent": bool(parsed.get("signaturePresent")),
        "reason": "" if newer else "this is the newest version",
    }
    log.info("updater: current %s, latest %s, update available: %s",
             result["current"], result["latest"], newer)
    return result


def check_for_update(url=None, platform_key=""):
    # Fetch the release description and compare. Never raises: an update check that
    # throws turns a network blip into a crash on startup.
    #
    # An EXPLICIT `url` never falls back to GitHub: a mirror, an air-gapped deployment
    # and a test server must all fail as themselves rather than silently reach the
    # public API.
    # 获取发布描述并比较。绝不抛错：会抛异常的更新检查会把一次网络抖动变成启动崩溃。
    #
    # 显式传入的 `url` 永不回退到 GitHub：镜像、隔离部署与测试服务器都必须在自身范围内失败，
    # 而不是悄悄去访问公共 API。
    explicit = bool(url)
    payload, failure = _fetch_json(url or manifest_url())
    if payload is not None:
        parsed = parse_manifest(payload, platform_key)
        if parsed["ok"]:
            if (parsed["signaturePresent"]
                    and not parsed["signatureValid"]):
                # A signed release whose signature does not verify is not an update; it
                # is an attack or a build mistake. Returning here - instead of falling
                # through to the GitHub fallback - is what stops that failure from being
                # "laundered" into an UNSIGNED update from another source: the fallback
                # result carries no signature, so letting it through made a failed
                # signature check degrade silently into an unverified install.
                # 签名存在但校验失败的发布不是更新；它是攻击或构建错误。在此"直接返回"——而不是
                # 继续走 GitHub 回退——正是阻止该失败被"洗白"成来自另一来源的未签名更新：回退结果
                # 不带签名，放它过去会让一次失败的签名校验静默降级为未校验安装。
                return {"state": STATE_INVALID, "ok": False,
                        "current": current_version(),
                        "reason": ("the release signature does not verify against "
                                   "the bundled key")}
            return _compare(parsed)
        failure = {"state": STATE_INVALID, "reason": parsed["reason"]}

    if explicit:
        return {"state": failure["state"], "ok": False,
                "current": current_version(), "reason": failure["reason"]}

    fallback, fallback_failure = _fetch_json(GITHUB_API_LATEST)
    if fallback is not None:
        parsed = release_from_github(fallback, platform_key)
        if parsed is not None:
            log.info("updater: the manifest was unusable (%s), used the GitHub "
                     "release list", failure["reason"])
            return _compare(parsed)
        failure = {"state": STATE_INVALID,
                   "reason": "the release list names no package for this platform"}

    return {"state": failure["state"], "ok": False,
            "current": current_version(), "reason": failure["reason"]}


def download(url, destination, expected_sha256="", expected_size=0,
             on_progress=None, timeout=DOWNLOAD_TIMEOUT_S, expected_md5=""):
    # Download to `destination`, hashing as it goes.
    #
    # The digest is computed DURING the transfer rather than by re-reading the file:
    # a second pass over a 200 MB installer is wasted work, and the size check before
    # hashing catches truncation sooner.
    # 下载到 `destination`，边下边哈希。
    #
    # 摘要"在传输过程中"计算，而不是重新读取文件：对 200 MB 的安装包再走一遍是白费功夫，而
    # 哈希前的大小检查能更早发现截断。
    # A release with no DIGEST is not verifiable, and an unverifiable installer must
    # not be handed to the shell. A size alone is not a digest: a manifest (which an
    # attacker may control) can declare any size, and a same-length payload then passes
    # - so size is only used as an extra early-truncation check, never as the check.
    # This refuses BEFORE the transfer, so the user does not wait for 200 MB to be told
    # "no check was possible".
    # 没有"摘要"的发布无法校验，而无法校验的安装包不得交给外壳。仅大小不是摘要：清单（攻击者可能
    # 控制）可以声明任意大小，于是等长的恶意载荷就能通过——因此大小只作为额外的提前截断检查，
    # 绝不作为校验本身。这在传输"之前"就拒绝，使用户不必等 200 MB 下载完才被告知"无法做任何校验"。
    if not expected_sha256 and not expected_md5:
        return {"state": STATE_INVALID, "ok": False, "path": "",
                "reason": ("the release provides no checksum, so the download "
                           "cannot be verified")}
    scheme = urllib.parse.urlparse(str(url or "")).scheme.lower()
    if scheme not in ("http", "https", "file"):
        return {"state": STATE_INVALID, "ok": False, "path": "",
                "reason": f"unsupported download URL scheme: {scheme or '(none)'}"}

    digest = hashlib.sha256()
    md5_digest = hashlib.md5() if expected_md5 else None
    written = 0
    # Write to a `.part` file and rename on success: a truncated or wrong download must
    # never sit at the staged path where an installer could be run from it, and a
    # retry must not overwrite a previously VERIFIED file with a failed transfer.
    # 写入 `.part` 文件、成功后再改名：截断或错误的下载绝不能停在暂存路径上（安装器可能从那里被
    # 运行），重试也不能用一次失败的传输覆盖上一份"已校验"的文件。
    part = f"{destination}.part"
    request = urllib.request.Request(
        url, headers={"User-Agent": f"GIFManager/{current_version()}"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            declared = _coerce_size(response.headers.get("Content-Length"))
            total = expected_size or declared
            with open(part, "wb") as handle:
                while True:
                    chunk = response.read(CHUNK_BYTES)
                    if not chunk:
                        break
                    written += len(chunk)
                    if expected_size and written > expected_size:
                        # The server is sending more than the manifest declares; stop
                        # rather than filling the disk for a payload that cannot pass.
                        # 服务器发送的比清单声明的多；停止，而不是为一个不可能通过的载荷填满磁盘。
                        raise OSError("the transfer exceeded the declared size")
                    handle.write(chunk)
                    digest.update(chunk)
                    if md5_digest is not None:
                        md5_digest.update(chunk)
                    if on_progress is not None:
                        on_progress(written, total)
    except (urllib.error.URLError, OSError, ssl.SSLError) as exc:
        _remove_part(part)
        return {"state": STATE_UNREACHABLE, "ok": False,
                "reason": f"the download failed ({exc})", "path": ""}

    if expected_size and written != expected_size:
        _remove_part(part)
        return {"state": STATE_CORRUPT, "ok": False, "path": "",
                "reason": (f"the download is {written} bytes but the manifest says "
                           f"{expected_size}")}

    actual = digest.hexdigest().lower()
    if expected_sha256 and actual != expected_sha256:
        _remove_part(part)
        return {"state": STATE_CORRUPT, "ok": False, "path": "",
                "reason": (f"the download's SHA-256 is {actual[:16]}... but the "
                           f"manifest says {expected_sha256[:16]}..."),
                "actualSha256": actual}
    if md5_digest is not None:
        actual_md5 = md5_digest.hexdigest().lower()
        if expected_md5 and actual_md5 != expected_md5:
            _remove_part(part)
            return {"state": STATE_CORRUPT, "ok": False, "path": "",
                    "reason": (f"the download's MD5 is {actual_md5[:12]}... but the "
                               f"manifest says {expected_md5[:12]}..."),
                    "actualMd5": actual_md5}
    else:
        actual_md5 = ""
    try:
        os.replace(part, destination)
    except OSError as exc:
        _remove_part(part)
        return {"state": STATE_CORRUPT, "ok": False, "path": "",
                "reason": f"the verified download could not be moved into place ({exc})"}
    return {"state": STATE_OK, "ok": True, "path": destination,
            "bytes": written, "sha256": actual, "md5": actual_md5, "reason": ""}


def _remove_part(path):
    # Best-effort removal of a partial download; never raises.
    # 尽力删除未完成的下载；绝不抛异常。
    try:
        os.remove(path)
    except OSError:
        pass


def download_dir():
    # A staging directory that is NOT the application's data directory: an installer or
    # a bundle is not user data, and mixing them means a data backup carries a 200 MB
    # installer around forever.
    # 一个"不是"应用数据目录的暂存目录：安装包或 bundle 不是用户数据，混在一起会让数据备份
    # 永远带着一个 200 MB 的安装包。
    base = os.environ.get("TEMP") or os.environ.get("TMPDIR") or tempfile.gettempdir()
    target = os.path.join(base, "GIFManager", "updates")
    try:
        os.makedirs(target, exist_ok=True)
    except OSError:
        log.exception("updater: cannot create %s", target)
        return tempfile.gettempdir()
    return target


def staged_path(version_text, url=""):
    # Where a given version will be staged.
    #
    # Named after the VERSION and the URL's basename so a second download of a different
    # release cannot silently overwrite the first while it is being installed.
    #
    # # Everything that becomes part of a file name is sanitised
    #
    # The version comes from the manifest and the suffix from the manifest's URL, so both
    # are attacker-influenced. The previous version only replaced `/`, which on Windows
    # let a version string containing `\..\` escape the staging directory; the suffix was
    # used verbatim. Now the version is reduced to `[0-9A-Za-z._-]`, the suffix must be on
    # a whitelist (else `.bin`), and the result is asserted to stay inside the directory.
    # 指定版本将被暂存的位置。
    #
    # 以"版本号"与 URL 的基名命名，使对另一个发布的第二次下载不会在第一个正在安装时静默覆盖它。
    #
    # # 一切会进入文件名的东西都被清洗
    #
    # 版本号来自清单、后缀来自清单中的 URL，两者都受攻击者影响。旧版本只替换 `/`，在 Windows 上
    # 含 `\..\` 的版本串因此可以逃出暂存目录；后缀则被原样使用。现在版本号被归约为
    # `[0-9A-Za-z._-]`，后缀必须命中白名单（否则用 `.bin`），并断言结果留在目录之内。
    raw_path = urllib.parse.urlparse(str(url or "")).path
    suffix = os.path.splitext(raw_path)[1].lower()
    if suffix not in SAFE_SUFFIXES:
        suffix = ".bin"
    safe = re.sub(r"[^0-9A-Za-z._-]", "_",
                  version_core.format_version(str(version_text)))[:64]
    safe = safe.strip("._-") or "unknown"
    directory = os.path.abspath(download_dir())
    target = os.path.abspath(os.path.join(directory, f"GIFManager-{safe}{suffix}"))
    try:
        inside = os.path.commonpath([directory, target]) == directory
    except ValueError:
        inside = False
    if not inside:
        target = os.path.join(directory, f"GIFManager-unknown{suffix}")
    return target


# NOTE ON WHAT IS DELIBERATELY ABSENT / 关于刻意缺失部分的说明
#
# There is no `install()` here. Installing cannot be portable — Windows hands a file to
# an installer, macOS opens a package, and Linux must not replace files its package
# manager owns — so it lives in `gifmanager/platform/installer.py`. `core` may not
# import the platform layer, so the DECISION of when to install belongs to the service
# that orchestrates the update (`frontend/qml/updates.py`).
#
# 此处没有 `install()`。安装无法可移植——Windows 把文件交给安装器，macOS 打开包，而 Linux
# 不得替换其包管理器拥有的文件——因此它位于 `gifmanager/platform/installer.py`。`core`
# 不得导入平台层，因此"何时安装"的决定属于编排更新的服务（`frontend/qml/updates.py`）。


def purge_staged(keep=""):
    # Delete staged downloads, optionally keeping one.
    #
    # A verified installer is worth caching between checks, but an old one is 200 MB of
    # nothing, so this is called after a successful install and on demand.
    # 删除已暂存的下载，可选择保留一个。
    #
    # 已校验的安装包值得在两次检查之间缓存，但旧的那份是 200 MB 的废物，因此在成功安装后与按需
    # 调用本函数。
    removed = 0
    directory = download_dir()
    keep_name = os.path.basename(keep) if keep else ""
    try:
        for name in os.listdir(directory):
            if name == keep_name:
                continue
            path = os.path.join(directory, name)
            try:
                if os.path.isfile(path):
                    os.remove(path)
                    removed += 1
                elif os.path.isdir(path):
                    shutil.rmtree(path, ignore_errors=True)
                    removed += 1
            except OSError:
                log.exception("updater: cannot remove %s", path)
    except OSError:
        log.exception("updater: cannot list %s", directory)
    return removed


__all__ = [
    "ASSET_PREFERENCES",
    "CHUNK_BYTES",
    "DEFAULT_MANIFEST_URL",
    "DOWNLOAD_TIMEOUT_S",
    "GITHUB_API_LATEST",
    "MANIFEST_ENV",
    "MANIFEST_TIMEOUT_S",
    "STATE_CORRUPT",
    "STATE_DISABLED",
    "STATE_INVALID",
    "STATE_NO_UPDATE",
    "STATE_OK",
    "STATE_UNREACHABLE",
    "check_for_update",
    "choose_asset",
    "current_version",
    "download",
    "download_dir",
    "manifest_url",
    "parse_manifest",
    "purge_staged",
    "release_from_github",
    "staged_path",
]
