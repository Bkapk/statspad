# SPDX-License-Identifier: AGPL-3.0-or-later
"""Verify a Tauri updater signature the way the installed app does (tauri-plugin-updater with requireSignedVersion,
minisign-verify underneath), with the Python standard library only, so the release workflow's plain python3 can run
it: the key ID matches, the Ed25519 signature covers the file (BLAKE2b-512 prehashed, "ED", or the file itself,
"Ed"), the global signature covers the trusted comment, and the trusted comment's version: is the one announced.

Verification only: nothing here makes or reads a secret key. Ed25519 per RFC 8032 section 5.1.7 (the reference
arithmetic, slow but plenty for one signature per release).

    python3 tools/minisign_check.py FILE SIGNATURE_FILE PUBKEY VERSION    # exit 0 when it verifies
"""
import base64
import hashlib
import sys

P = 2 ** 255 - 19
L = 2 ** 252 + 27742317777372353535851937790883648493
D = -121665 * pow(121666, P - 2, P) % P
SQRT_M1 = pow(2, (P - 1) // 4, P)


class Bad(ValueError):
    """The signature, the key or the file doesn't check out; the text says which part."""


def _recover_x(y, sign):
    if y >= P:
        return None
    x2 = (y * y - 1) * pow(D * y * y + 1, P - 2, P) % P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (P + 3) // 8, P)
    if (x * x - x2) % P:
        x = x * SQRT_M1 % P
    if (x * x - x2) % P:
        return None
    if (x & 1) != sign:
        x = P - x
    return x


def _add(a, b):
    A = (a[1] - a[0]) * (b[1] - b[0]) % P
    B = (a[1] + a[0]) * (b[1] + b[0]) % P
    C = 2 * a[3] * b[3] * D % P
    Dd = 2 * a[2] * b[2] % P
    E, F, G, H = B - A, Dd - C, Dd + C, B + A
    return (E * F % P, G * H % P, F * G % P, E * H % P)


def _mul(s, pt):
    q = (0, 1, 1, 0)
    while s:
        if s & 1:
            q = _add(q, pt)
        pt = _add(pt, pt)
        s >>= 1
    return q


def _equal(a, b):
    return (a[0] * b[2] - b[0] * a[2]) % P == 0 and (a[1] * b[2] - b[1] * a[2]) % P == 0


def _point(s):
    if len(s) != 32:
        return None
    y = int.from_bytes(s, "little")
    sign, y = y >> 255, y & ((1 << 255) - 1)
    x = _recover_x(y, sign)
    return None if x is None else (x, y, 1, x * y % P)


_GY = 4 * pow(5, P - 2, P) % P
_G = (_recover_x(_GY, 0), _GY, 1, _recover_x(_GY, 0) * _GY % P)


def ed25519_verify(public, msg, sig):
    """True when sig (64 bytes) is public's (32 bytes) Ed25519 signature of msg."""
    if len(public) != 32 or len(sig) != 64:
        return False
    a, r = _point(public), _point(sig[:32])
    if a is None or r is None:
        return False
    s = int.from_bytes(sig[32:], "little")
    if s >= L:
        return False
    h = int.from_bytes(hashlib.sha512(sig[:32] + public + msg).digest(), "little") % L
    return _equal(_mul(s, _G), _add(r, _mul(h, a)))


def _b64(text, what):
    try:
        return base64.b64decode(text.strip(), validate=True)
    except ValueError:
        raise Bad("%s isn't base64" % what)


def public_key(pubkey):
    """A Tauri updater pubkey (base64 of minisign's .pub file): (key id bytes, 32-byte Ed25519 key)."""
    try:
        lines = _b64(pubkey, "the public key").decode("utf-8").splitlines()
    except UnicodeDecodeError:
        raise Bad("the public key isn't a minisign .pub file")
    if len(lines) < 2:
        raise Bad("the public key isn't a minisign .pub file")
    raw = _b64(lines[1], "the public key")
    if len(raw) != 42 or raw[:2] not in (b"Ed", b"ED"):
        raise Bad("the public key isn't an Ed25519 minisign key")
    return raw[2:10], raw[10:]


def signature(sig):
    """A Tauri updater signature (base64 of minisign's .sig file): its parts."""
    try:
        lines = _b64(sig, "the signature").decode("utf-8").splitlines()
    except UnicodeDecodeError:
        raise Bad("the signature isn't a minisign .sig file")
    if len(lines) < 4 or not lines[2].startswith("trusted comment: "):
        raise Bad("the signature isn't a minisign .sig file")
    raw, glob = _b64(lines[1], "the signature"), _b64(lines[3], "the signature")
    if len(raw) != 74 or len(glob) != 64:
        raise Bad("the signature has the wrong length")
    if raw[:2] not in (b"Ed", b"ED"):
        raise Bad("the signature uses an unknown algorithm")
    return {"prehashed": raw[:2] == b"ED", "key_id": raw[2:10], "sig": raw[10:],
            "comment": lines[2][len("trusted comment: "):], "global": glob}


def key_hex(key_id):
    return key_id[::-1].hex().upper()                   # how minisign prints a key ID


def check(data, sig, pubkey, version):
    """Raise Bad unless sig is pubkey's signature of data, bound to version (the trusted comment's version:).
    Returns the trusted comment."""
    kid, key = public_key(pubkey)
    s = signature(sig)
    if s["key_id"] != kid:
        raise Bad("signed with key %s, the app trusts %s" % (key_hex(s["key_id"]), key_hex(kid)))
    msg = hashlib.blake2b(data, digest_size=64).digest() if s["prehashed"] else data
    if not ed25519_verify(key, msg, s["sig"]):
        raise Bad("the signature doesn't match the file")
    if not ed25519_verify(key, s["sig"] + s["comment"].encode("utf-8"), s["global"]):
        raise Bad("the trusted comment isn't covered by the signature")
    signed = [f[len("version:"):] for f in s["comment"].split("\t") if f.startswith("version:")]
    if not signed:
        raise Bad("the signature isn't bound to a version (the app requires one: requireSignedVersion)")
    if signed[0].lstrip("v") != str(version).lstrip("v"):
        raise Bad("signed for version %s, announced as %s" % (signed[0], version))
    return s["comment"]


def main(argv):
    if len(argv) != 4:
        print(__doc__.strip().splitlines()[-1].strip(), file=sys.stderr)
        return 2
    try:
        with open(argv[0], "rb") as f:
            data = f.read()
        with open(argv[1], encoding="utf-8") as f:
            sig = f.read()
        comment = check(data, sig, argv[2], argv[3])
    except (OSError, Bad) as e:
        print("minisign check: %s" % e, file=sys.stderr)
        return 1
    print("verified: %s" % comment)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
