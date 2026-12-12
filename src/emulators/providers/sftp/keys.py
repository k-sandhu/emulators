"""Deterministic SSH host/user keys, OpenSSH key codecs, and RFC 4251 binary framing."""

from __future__ import annotations

import base64
import hashlib
import struct
import threading
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

# Cache RSA 2048 keys per (seed, generation) so repeated hub resets and tests stay fast.
_RSA_CACHE: dict[tuple[str, int], rsa.RSAPrivateKey] = {}
_RSA_LOCK = threading.Lock()


# -- RFC 4251 binary primitives ------------------------------------------------


def ssh_pack_string(data: bytes | str) -> bytes:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return struct.pack("!I", len(raw)) + raw


def ssh_pack_bool(value: bool) -> bytes:
    return b"\x01" if value else b"\x00"


def ssh_pack_uint32(value: int) -> bytes:
    return struct.pack("!I", value & 0xFFFFFFFF)


def ssh_pack_uint64(value: int) -> bytes:
    return struct.pack("!Q", value & 0xFFFFFFFFFFFFFFFF)


def ssh_pack_namelist(names: list[str] | tuple[str, ...]) -> bytes:
    return ssh_pack_string(",".join(names).encode("ascii"))


def ssh_pack_mpint(value: int) -> bytes:
    """Encode an integer as an RFC 4251 Section 5 mpint."""
    if value == 0:
        return struct.pack("!I", 0)
    if value < 0:
        raise ValueError("Negative mpint values are not used in SSH2 key exchange.")
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    if raw[0] & 0x80:
        raw = b"\x00" + raw
    return struct.pack("!I", len(raw)) + raw


class SshBuffer:
    """Sequential binary reader for RFC 4251 SSH2 and SFTP v3 payloads."""

    __slots__ = ("_buf", "_pos")

    def __init__(self, data: bytes) -> None:
        self._buf = memoryview(data)
        self._pos = 0

    def remaining(self) -> int:
        return len(self._buf) - self._pos

    def read_bytes(self, n: int) -> bytes:
        if n < 0 or self._pos + n > len(self._buf):
            raise ValueError("Unexpected end of SSH packet buffer.")
        out = bytes(self._buf[self._pos : self._pos + n])
        self._pos += n
        return out

    def read_byte(self) -> int:
        return self.read_bytes(1)[0]

    def read_bool(self) -> bool:
        return self.read_byte() != 0

    def read_uint32(self) -> int:
        return int(struct.unpack("!I", self.read_bytes(4))[0])

    def read_uint64(self) -> int:
        return int(struct.unpack("!Q", self.read_bytes(8))[0])

    def read_string(self) -> bytes:
        length = self.read_uint32()
        return self.read_bytes(length)

    def read_utf8(self) -> str:
        return self.read_string().decode("utf-8", errors="replace")

    def read_namelist(self) -> list[str]:
        raw = self.read_string().decode("ascii")
        return [item for item in raw.split(",") if item] if raw else []

    def read_mpint(self) -> int:
        raw = self.read_string()
        if not raw:
            return 0
        return int.from_bytes(raw, "big", signed=True)


# -- Deterministic key generation ----------------------------------------------


def deterministic_ed25519(seed: str, purpose: str, generation: int = 0) -> ed25519.Ed25519PrivateKey:
    """Derive a deterministic Ed25519 private key from ``seed``, ``purpose`` and ``generation``."""
    digest = hashlib.sha256(f"{seed}:sftp:{purpose}:{generation}".encode()).digest()
    return ed25519.Ed25519PrivateKey.from_private_bytes(digest)


def host_ed25519_key(seed: str, generation: int = 0) -> ed25519.Ed25519PrivateKey:
    return deterministic_ed25519(seed, "host:ed25519", generation)


def host_rsa_key(seed: str, generation: int = 0) -> rsa.RSAPrivateKey:
    """Return a cached 2048-bit RSA host key for ``(seed, generation)``."""
    cache_key = (seed, generation)
    with _RSA_LOCK:
        key = _RSA_CACHE.get(cache_key)
        if key is None:
            key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            _RSA_CACHE[cache_key] = key
        return key


def maya_test_ed25519_key(seed: str = "emulators") -> ed25519.Ed25519PrivateKey:
    """Deterministic Ed25519 test keypair seeded onto ``maya.chen``."""
    return deterministic_ed25519(seed, "user:maya.chen:ed25519", 0)


# -- OpenSSH public key & signature codecs -------------------------------------


def public_key_to_ssh_blob(
    pub_key: ed25519.Ed25519PublicKey | rsa.RSAPublicKey,
) -> tuple[str, bytes]:
    """Encode an Ed25519 or RSA public key to its SSH wire key blob."""
    if isinstance(pub_key, ed25519.Ed25519PublicKey):
        raw = pub_key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        return "ssh-ed25519", ssh_pack_string("ssh-ed25519") + ssh_pack_string(raw)
    if isinstance(pub_key, rsa.RSAPublicKey):
        nums = pub_key.public_numbers()
        blob = ssh_pack_string("ssh-rsa") + ssh_pack_mpint(nums.e) + ssh_pack_mpint(nums.n)
        return "ssh-rsa", blob
    raise ValueError(f"Unsupported SSH public key type: {type(pub_key).__name__}")


def public_key_to_openssh(
    pub_key: ed25519.Ed25519PublicKey | rsa.RSAPublicKey,
    *,
    comment: str = "",
) -> str:
    """Format a public key as an OpenSSH authorized_keys line."""
    key_type, blob = public_key_to_ssh_blob(pub_key)
    b64 = base64.b64encode(blob).decode("ascii")
    return f"{key_type} {b64} {comment}".strip()


def ssh_fingerprint_sha256(key_blob: bytes) -> str:
    """Compute an OpenSSH-style ``SHA256:<base64>`` fingerprint."""
    digest = hashlib.sha256(key_blob).digest()
    return "SHA256:" + base64.b64encode(digest).rstrip(b"=").decode("ascii")


def parse_ssh_public_key_blob(
    blob: bytes,
) -> tuple[str, ed25519.Ed25519PublicKey | rsa.RSAPublicKey]:
    """Decode an SSH wire key blob into ``(key_type, public_key)``."""
    buf = SshBuffer(blob)
    key_type = buf.read_utf8()
    if key_type == "ssh-ed25519":
        raw = buf.read_string()
        if len(raw) != 32:
            raise ValueError("Invalid Ed25519 public key length.")
        return key_type, ed25519.Ed25519PublicKey.from_public_bytes(raw)
    if key_type == "ssh-rsa":
        e = buf.read_mpint()
        n = buf.read_mpint()
        return key_type, rsa.RSAPublicNumbers(e=e, n=n).public_key()
    raise ValueError(f"Unsupported SSH key type '{key_type}'.")


def parse_openssh_public_key(
    line: str,
) -> tuple[str, bytes, ed25519.Ed25519PublicKey | rsa.RSAPublicKey]:
    """Parse an OpenSSH authorized_keys line into ``(key_type, key_blob, public_key)``."""
    parts = line.strip().split()
    if len(parts) < 2:
        raise ValueError("Invalid OpenSSH public key format.")
    blob = base64.b64decode(parts[1])
    key_type, pub = parse_ssh_public_key_blob(blob)
    return key_type, blob, pub


def ssh_sign(
    priv_key: ed25519.Ed25519PrivateKey | rsa.RSAPrivateKey,
    algorithm: str,
    data: bytes,
) -> bytes:
    """Produce an SSH signature blob ``string(algorithm) || string(raw_signature)``."""
    if algorithm == "ssh-ed25519" and isinstance(priv_key, ed25519.Ed25519PrivateKey):
        sig = priv_key.sign(data)
        return ssh_pack_string("ssh-ed25519") + ssh_pack_string(sig)
    if isinstance(priv_key, rsa.RSAPrivateKey):
        hash_alg: Any
        if algorithm == "rsa-sha2-256":
            hash_alg = hashes.SHA256()
        elif algorithm == "rsa-sha2-512":
            hash_alg = hashes.SHA512()
        elif algorithm == "ssh-rsa":
            hash_alg = hashes.SHA1()
        else:
            raise ValueError(f"Unsupported RSA signature algorithm '{algorithm}'.")
        sig = priv_key.sign(data, padding.PKCS1v15(), hash_alg)
        return ssh_pack_string(algorithm) + ssh_pack_string(sig)
    raise ValueError(f"Key type {type(priv_key).__name__} cannot sign with '{algorithm}'.")


def ssh_verify(
    pub_key: ed25519.Ed25519PublicKey | rsa.RSAPublicKey,
    sig_blob: bytes,
    data: bytes,
    *,
    expected_algorithm: str | None = None,
) -> bool:
    """Verify an SSH signature blob against ``pub_key`` and ``data``."""
    try:
        buf = SshBuffer(sig_blob)
        alg = buf.read_utf8()
        raw_sig = buf.read_string()
    except ValueError:
        return False
    if expected_algorithm is not None and alg != expected_algorithm:
        return False
    try:
        if alg == "ssh-ed25519" and isinstance(pub_key, ed25519.Ed25519PublicKey):
            pub_key.verify(raw_sig, data)
            return True
        if isinstance(pub_key, rsa.RSAPublicKey):
            hash_alg: Any
            if alg == "rsa-sha2-256":
                hash_alg = hashes.SHA256()
            elif alg == "rsa-sha2-512":
                hash_alg = hashes.SHA512()
            elif alg == "ssh-rsa":
                hash_alg = hashes.SHA1()
            else:
                return False
            pub_key.verify(raw_sig, data, padding.PKCS1v15(), hash_alg)
            return True
    except InvalidSignature:
        return False
    return False
