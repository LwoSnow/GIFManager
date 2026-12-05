"""Generate the Ed25519 key pair that signs update manifests.

The PUBLIC key is written into `resources/` and ships with the application: it is
what makes the signature verifiable offline, without a network round-trip and
without trusting the same server that serves the download. The PRIVATE key must
NEVER be committed; it belongs in the release system's secret store
(`UPDATE_SIGNING_KEY` in GitHub Actions).

Usage:

    python tools/generate_update_key.py
    python tools/generate_update_key.py --private-key D:\\secret.pem

生成用于签名更新清单的 Ed25519 密钥对。

"公钥"写入 `resources/` 并随应用发布：它正是让签名可以离线校验、无需网络往返、也无需信任
提供下载的同一台服务器的东西。"私钥"绝不能提交；它属于发布系统的密钥库（GitHub Actions 的
`UPDATE_SIGNING_KEY`）。

用法：

    python tools/generate_update_key.py
    python tools/generate_update_key.py --private-key D:\\secret.pem
"""
import argparse
import os
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def main(argv=None):
    parser = argparse.ArgumentParser(description="Generate the update signing key")
    parser.add_argument("--public-key", default="resources/update_signing_key.pem")
    parser.add_argument("--private-key",
                        default="packaging/update_signing_key.private.pem")
    parser.add_argument("--force", action="store_true",
                        help="overwrite an existing key pair (breaks every installed copy)")
    args = parser.parse_args(argv)

    # Refuse to overwrite by default. The public key in `resources/` is the trust anchor
    # every installed copy already has: regenerating it silently would make every future
    # signed manifest fail verification on those copies. An accidental run used to destroy
    # it without a word.
    # 默认拒绝覆盖。`resources/` 里的公钥是每个已安装副本已经持有的信任锚：静默重新生成它会让
    # 之后每一份签名清单在所有那些副本上校验失败。一次误运行过去会一声不响地毁掉它。
    if not args.force:
        for path in (args.public_key, args.private_key):
            if os.path.exists(path):
                print(f"refusing to overwrite {os.path.abspath(path)}; "
                      f"pass --force only if you intend to invalidate the old key")
                return 2

    private = Ed25519PrivateKey.generate()
    private_pem = private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption())
    public_pem = private.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo)

    for path, payload in ((args.public_key, public_pem),
                          (args.private_key, private_pem)):
        folder = os.path.dirname(os.path.abspath(path))
        os.makedirs(folder, exist_ok=True)
        if path == args.private_key:
            # The private key is a credential: create it 0600 (and fix the mode if it
            # already existed with --force), so other local users cannot read it.
            # 私钥是凭据：以 0600 创建（带 --force 且已存在时也修正权限），使同机其他用户读不到。
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(payload)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        else:
            with open(path, "wb") as handle:
                handle.write(payload)
    print(f"public key : {os.path.abspath(args.public_key)}")
    print(f"private key: {os.path.abspath(args.private_key)}")
    print("Keep the private key out of git; set it as the UPDATE_SIGNING_KEY "
          "secret in the release system, then delete the local file.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
