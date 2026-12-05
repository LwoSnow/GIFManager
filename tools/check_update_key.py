"""Check that a signing key matches the public key shipped in `resources/`.

A release signed with a private key whose public half is NOT the bundled one
produces manifests every installed copy rejects. That is fail-closed, but it is
better to catch it in CI than after publishing a draft.

Usage:

    python tools/check_update_key.py path/to/private.pem
    python tools/check_update_key.py --public resources/update_signing_key.pem key.pem

校验签名私钥与 `resources/` 中随包公钥是否成对。

用一对不匹配的密钥签名，会产出所有已安装副本都拒绝的清单。这虽然会"失败关闭"，但最好在
CI 里抓住，而不是在发布草稿之后。

用法：

    python tools/check_update_key.py path/to/private.pem
    python tools/check_update_key.py --public resources/update_signing_key.pem key.pem
"""
import argparse
import sys

from cryptography.hazmat.primitives import serialization


def public_bytes_of(private_path):
    with open(private_path, "rb") as handle:
        private = serialization.load_pem_private_key(handle.read(), password=None)
    return private.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Compare an update signing key pair")
    parser.add_argument("--public", default="resources/update_signing_key.pem")
    parser.add_argument("private")
    args = parser.parse_args(argv)
    try:
        derived = public_bytes_of(args.private)
    except Exception as exc:
        print(f"cannot read the private key: {exc}", file=sys.stderr)
        return 2
    with open(args.public, "rb") as handle:
        bundled = handle.read()
    if derived.strip() != bundled.strip():
        print("the private key does not match the bundled public key", file=sys.stderr)
        return 1
    print("update signing key pair matches")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
