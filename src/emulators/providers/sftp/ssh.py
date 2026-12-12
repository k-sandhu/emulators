"""Pure-Python RFC 4251–4254 SSH-2.0 binary transport, KEX, userauth, and SFTP channel server."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import struct
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import x25519
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .fs import emit_sftp_event, find_matching_user_pubkey, verify_user_password
from .keys import (
    SshBuffer,
    host_ed25519_key,
    host_rsa_key,
    public_key_to_ssh_blob,
    ssh_pack_bool,
    ssh_pack_mpint,
    ssh_pack_namelist,
    ssh_pack_string,
    ssh_pack_uint32,
    ssh_sign,
    ssh_verify,
)
from .sftp_proto import SftpSubsystem

if TYPE_CHECKING:
    from emulators.core.provider import ProviderContext

SERVER_BANNER = b"SSH-2.0-EmulatorsSFTP_1.0"

# SSH2 message numbers (RFC 4250–4254)
SSH_MSG_DISCONNECT = 1
SSH_MSG_IGNORE = 2
SSH_MSG_UNIMPLEMENTED = 3
SSH_MSG_DEBUG = 4
SSH_MSG_SERVICE_REQUEST = 5
SSH_MSG_SERVICE_ACCEPT = 6
SSH_MSG_EXT_INFO = 7
SSH_MSG_KEXINIT = 20
SSH_MSG_NEWKEYS = 21
SSH_MSG_KEXDH_INIT = 30  # Also SSH_MSG_KEX_ECDH_INIT
SSH_MSG_KEXDH_REPLY = 31  # Also SSH_MSG_KEX_ECDH_REPLY
SSH_MSG_USERAUTH_REQUEST = 50
SSH_MSG_USERAUTH_FAILURE = 51
SSH_MSG_USERAUTH_SUCCESS = 52
SSH_MSG_USERAUTH_BANNER = 53
SSH_MSG_USERAUTH_PK_OK = 60
SSH_MSG_GLOBAL_REQUEST = 80
SSH_MSG_REQUEST_SUCCESS = 81
SSH_MSG_REQUEST_FAILURE = 82
SSH_MSG_CHANNEL_OPEN = 90
SSH_MSG_CHANNEL_OPEN_CONFIRMATION = 91
SSH_MSG_CHANNEL_OPEN_FAILURE = 92
SSH_MSG_CHANNEL_WINDOW_ADJUST = 93
SSH_MSG_CHANNEL_DATA = 94
SSH_MSG_CHANNEL_EXTENDED_DATA = 95
SSH_MSG_CHANNEL_EOF = 96
SSH_MSG_CHANNEL_CLOSE = 97
SSH_MSG_CHANNEL_REQUEST = 98
SSH_MSG_CHANNEL_SUCCESS = 99
SSH_MSG_CHANNEL_FAILURE = 100

# Disconnect reason codes
SSH_DISCONNECT_PROTOCOL_ERROR = 2
SSH_DISCONNECT_KEY_EXCHANGE_FAILED = 3
SSH_DISCONNECT_BY_APPLICATION = 11

# Supported algorithm suites
SERVER_KEX_ALGS: tuple[str, ...] = (
    "curve25519-sha256",
    "curve25519-sha256@libssh.org",
    "diffie-hellman-group14-sha256",
)
SERVER_HOST_KEY_ALGS: tuple[str, ...] = ("ssh-ed25519", "rsa-sha2-256")
SERVER_CIPHER_ALGS: tuple[str, ...] = ("aes256-ctr", "aes128-ctr")
SERVER_MAC_ALGS: tuple[str, ...] = ("hmac-sha2-256", "hmac-sha1")
SERVER_COMP_ALGS: tuple[str, ...] = ("none",)

CIPHER_SPECS: dict[str, tuple[int, int]] = {
    # name -> (key_bytes, iv_bytes)
    "aes256-ctr": (32, 16),
    "aes128-ctr": (16, 16),
}
MAC_SPECS: dict[str, tuple[Any, int]] = {
    # name -> (hashlib constructor, digest_and_key_bytes)
    "hmac-sha2-256": (hashlib.sha256, 32),
    "hmac-sha1": (hashlib.sha1, 20),
}

# RFC 3526 Section 3 — 2048-bit MODP Group 14 prime and generator.
DH_GROUP14_P = int(
    "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD1"
    "29024E088A67CC74020BBEA63B139B22514A08798E3404DD"
    "EF9519B3CD3A431B302B0A6DF25F14374FE1356D6D51C245"
    "E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED"
    "EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3D"
    "C2007CB8A163BF0598DA48361C55D39A69163FA8FD24CF5F"
    "83655D23DCA3AD961C62F356208552BB9ED529077096966D"
    "670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B"
    "E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9"
    "DE2BCBF6955817183995497CEA956AE515D2261898FA0510"
    "15728E5A8AACAA68FFFFFFFFFFFFFFFF",
    16,
)
DH_GROUP14_G = 2


class SshProtocolError(Exception):
    """Raised on SSH2 transport or handshake protocol errors."""


class SshAuthError(Exception):
    """Raised when SSH2 authentication fails."""


@dataclass(slots=True)
class NegotiatedAlgorithms:
    kex: str
    host_key: str
    cipher_c2s: str
    cipher_s2c: str
    mac_c2s: str
    mac_s2c: str
    comp_c2s: str
    comp_s2c: str


def build_kexinit_payload(
    *,
    kex_algs: tuple[str, ...] | list[str] = SERVER_KEX_ALGS,
    host_key_algs: tuple[str, ...] | list[str] = SERVER_HOST_KEY_ALGS,
    cipher_algs: tuple[str, ...] | list[str] = SERVER_CIPHER_ALGS,
    mac_algs: tuple[str, ...] | list[str] = SERVER_MAC_ALGS,
    comp_algs: tuple[str, ...] | list[str] = SERVER_COMP_ALGS,
) -> bytes:
    """Build an ``SSH_MSG_KEXINIT`` payload (RFC 4253 Section 7.1)."""
    return b"".join(
        [
            bytes([SSH_MSG_KEXINIT]),
            secrets.token_bytes(16),
            ssh_pack_namelist(kex_algs),
            ssh_pack_namelist(host_key_algs),
            ssh_pack_namelist(cipher_algs),
            ssh_pack_namelist(cipher_algs),
            ssh_pack_namelist(mac_algs),
            ssh_pack_namelist(mac_algs),
            ssh_pack_namelist(comp_algs),
            ssh_pack_namelist(comp_algs),
            ssh_pack_namelist([]),
            ssh_pack_namelist([]),
            ssh_pack_bool(False),
            ssh_pack_uint32(0),
        ]
    )


def parse_kexinit_payload(payload: bytes) -> dict[str, list[str]]:
    buf = SshBuffer(payload)
    msg_type = buf.read_byte()
    if msg_type != SSH_MSG_KEXINIT:
        raise SshProtocolError(f"Expected SSH_MSG_KEXINIT (20), got {msg_type}.")
    _cookie = buf.read_bytes(16)
    return {
        "kex": buf.read_namelist(),
        "host_key": buf.read_namelist(),
        "cipher_c2s": buf.read_namelist(),
        "cipher_s2c": buf.read_namelist(),
        "mac_c2s": buf.read_namelist(),
        "mac_s2c": buf.read_namelist(),
        "comp_c2s": buf.read_namelist(),
        "comp_s2c": buf.read_namelist(),
        "lang_c2s": buf.read_namelist(),
        "lang_s2c": buf.read_namelist(),
    }


def _first_match(client_list: list[str], server_list: list[str], label: str) -> str:
    server_set = set(server_list)
    for alg in client_list:
        if alg in server_set:
            return alg
    raise SshProtocolError(f"No common {label} algorithm (client={client_list}, server={server_list}).")


def negotiate_algorithms(
    client_kex: dict[str, list[str]],
    server_kex: dict[str, list[str]],
) -> NegotiatedAlgorithms:
    return NegotiatedAlgorithms(
        kex=_first_match(client_kex["kex"], server_kex["kex"], "KEX"),
        host_key=_first_match(client_kex["host_key"], server_kex["host_key"], "host key"),
        cipher_c2s=_first_match(client_kex["cipher_c2s"], server_kex["cipher_c2s"], "c2s cipher"),
        cipher_s2c=_first_match(client_kex["cipher_s2c"], server_kex["cipher_s2c"], "s2c cipher"),
        mac_c2s=_first_match(client_kex["mac_c2s"], server_kex["mac_c2s"], "c2s MAC"),
        mac_s2c=_first_match(client_kex["mac_s2c"], server_kex["mac_s2c"], "s2c MAC"),
        comp_c2s=_first_match(client_kex["comp_c2s"], server_kex["comp_c2s"], "c2s compression"),
        comp_s2c=_first_match(client_kex["comp_s2c"], server_kex["comp_s2c"], "s2c compression"),
    )


def derive_ssh_key(
    shared_secret_mpint: bytes,
    exchange_hash: bytes,
    letter: bytes,
    session_id: bytes,
    length: int,
) -> bytes:
    """RFC 4253 Section 7.2 key derivation using SHA-256."""
    out = hashlib.sha256(shared_secret_mpint + exchange_hash + letter + session_id).digest()
    while len(out) < length:
        out += hashlib.sha256(shared_secret_mpint + exchange_hash + out).digest()
    return out[:length]


class SshTransport:
    """Bidirectional RFC 4253 SSH-2.0 binary packet stream with AES-CTR + HMAC."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer
        self.send_seq = 0
        self.recv_seq = 0
        self._enc: Any | None = None
        self._dec: Any | None = None
        self._enc_block = 8
        self._dec_block = 8
        self._send_mac_alg: Any | None = None
        self._send_mac_key: bytes = b""
        self._recv_mac_alg: Any | None = None
        self._recv_mac_key: bytes = b""
        self._recv_mac_len: int = 0
        self._send_lock = asyncio.Lock()

    def activate_send_keys(
        self, cipher_name: str, key: bytes, iv: bytes, mac_name: str, mac_key: bytes
    ) -> None:
        self._enc = Cipher(algorithms.AES(key), modes.CTR(iv)).encryptor()
        self._enc_block = 16
        mac_alg, _ = MAC_SPECS[mac_name]
        self._send_mac_alg = mac_alg
        self._send_mac_key = mac_key

    def activate_recv_keys(
        self, cipher_name: str, key: bytes, iv: bytes, mac_name: str, mac_key: bytes
    ) -> None:
        self._dec = Cipher(algorithms.AES(key), modes.CTR(iv)).decryptor()
        self._dec_block = 16
        mac_alg, mac_len = MAC_SPECS[mac_name]
        self._recv_mac_alg = mac_alg
        self._recv_mac_key = mac_key
        self._recv_mac_len = mac_len

    async def send_packet(self, payload: bytes) -> None:
        async with self._send_lock:
            block = self._enc_block
            pad_len = block - ((5 + len(payload)) % block)
            if pad_len < 4:
                pad_len += block
            packet_len = 1 + len(payload) + pad_len
            plain = struct.pack("!IB", packet_len, pad_len) + payload + secrets.token_bytes(pad_len)

            if self._enc is not None:
                mac = hmac.new(
                    self._send_mac_key,
                    struct.pack("!I", self.send_seq) + plain,
                    self._send_mac_alg,
                ).digest()
                wire = self._enc.update(plain) + mac
            else:
                wire = plain

            self.send_seq = (self.send_seq + 1) & 0xFFFFFFFF
            self.writer.write(wire)
            await self.writer.drain()

    async def recv_packet(self, *, skip_ignored: bool = True) -> bytes:
        while True:
            head_raw = await self.reader.readexactly(4)
            head_plain = self._dec.update(head_raw) if self._dec is not None else head_raw
            packet_len = int(struct.unpack("!I", head_plain)[0])
            if packet_len < 2 or packet_len > 512 * 1024:
                raise SshProtocolError(f"Invalid SSH packet length {packet_len}.")
            body_raw = await self.reader.readexactly(packet_len)
            body_plain = self._dec.update(body_raw) if self._dec is not None else body_raw

            if self._dec is not None:
                mac_raw = await self.reader.readexactly(self._recv_mac_len)
                expected_mac = hmac.new(
                    self._recv_mac_key,
                    struct.pack("!I", self.recv_seq) + head_plain + body_plain,
                    self._recv_mac_alg,
                ).digest()
                if not hmac.compare_digest(mac_raw, expected_mac):
                    raise SshProtocolError("SSH packet MAC verification failed.")

            self.recv_seq = (self.recv_seq + 1) & 0xFFFFFFFF
            pad_len = body_plain[0]
            if pad_len < 4 or pad_len >= packet_len:
                raise SshProtocolError(f"Invalid SSH padding length {pad_len}.")
            payload = body_plain[1 : packet_len - pad_len]
            if not payload:
                raise SshProtocolError("Empty SSH packet payload.")
            if skip_ignored and payload[0] in (SSH_MSG_IGNORE, SSH_MSG_DEBUG, SSH_MSG_EXT_INFO):
                continue
            return payload

    async def send_disconnect(self, reason: int = SSH_DISCONNECT_BY_APPLICATION, message: str = "") -> None:
        payload = (
            bytes([SSH_MSG_DISCONNECT])
            + ssh_pack_uint32(reason)
            + ssh_pack_string(message)
            + ssh_pack_string("en")
        )
        try:
            await self.send_packet(payload)
        except ConnectionError:
            pass


async def read_ssh_banner(reader: asyncio.StreamReader) -> bytes:
    """Read an RFC 4253 Section 4.2 identification string (skipping pre-banner lines)."""
    for _ in range(32):
        line = await reader.readline()
        if not line:
            raise SshProtocolError("Peer closed connection during version exchange.")
        if line.startswith(b"SSH-"):
            return line.rstrip(b"\r\n")
    raise SshProtocolError("Peer did not send an SSH-2.0 identification string.")


@dataclass(slots=True)
class _ServerChannel:
    local_id: int
    remote_id: int
    remote_window: int
    remote_max_packet: int
    local_window: int = 2 * 1024 * 1024
    sftp: SftpSubsystem | None = None


class SshServerSession:
    """Handles one inbound SSH-2.0 TCP connection through KEX, userauth, and SFTP channel."""

    def __init__(
        self,
        ctx: ProviderContext,
        session_id_label: str,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        remote_addr: str = "127.0.0.1",
    ) -> None:
        self.ctx = ctx
        self.id = session_id_label
        self.reader = reader
        self.writer = writer
        self.remote_addr = remote_addr
        self.remote_ip = remote_addr.split(":")[0]
        self.transport = SshTransport(reader, writer)
        self.connected_at = ctx.clock.now().isoformat()
        self.username: str | None = None
        self.user_record: dict[str, Any] | None = None
        self.negotiated: NegotiatedAlgorithms | None = None
        self.session_id: bytes = b""
        self.protocol: str = "SSH"
        self._channels: dict[int, _ServerChannel] = {}
        self._next_channel_id = 0
        self._closed = False

    def summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "username": self.username or "",
            "protocol": self.protocol,
            "remote_addr": self.remote_addr,
            "connected_at": self.connected_at,
            "kex": self.negotiated.kex if self.negotiated else "",
            "cipher": self.negotiated.cipher_s2c if self.negotiated else "",
            "active_channels": len(self._channels),
        }

    async def force_close(self, reason: str = "Disconnected by administrator") -> None:
        if self._closed:
            return
        self._closed = True
        await self.transport.send_disconnect(SSH_DISCONNECT_BY_APPLICATION, reason)
        self.writer.close()

    def _host_key_for(self, alg: str) -> tuple[Any, bytes]:
        gen = int(self.ctx.store.meta.get("sftp_host_key_gen", 0))
        if alg == "ssh-ed25519":
            priv = host_ed25519_key(self.ctx.hub.seed, gen)
            _, blob = public_key_to_ssh_blob(priv.public_key())
            return priv, blob
        if alg in ("rsa-sha2-256", "rsa-sha2-512", "ssh-rsa"):
            priv = host_rsa_key(self.ctx.hub.seed, gen)
            _, blob = public_key_to_ssh_blob(priv.public_key())
            return priv, blob
        raise SshProtocolError(f"Unsupported host key algorithm '{alg}'.")

    async def run(self) -> None:
        try:
            # 1. Version exchange (RFC 4253 Section 4.2)
            self.writer.write(SERVER_BANNER + b"\r\n")
            await self.writer.drain()
            client_banner = await read_ssh_banner(self.reader)
            if not client_banner.startswith(b"SSH-2.0-"):
                raise SshProtocolError(f"Unsupported SSH version: {client_banner!r}")

            # 2. Key Exchange (RFC 4253 Section 7 & 8 / RFC 8731 / RFC 8268)
            await self._do_kex(client_banner)

            # 3. User Authentication (RFC 4252)
            await self._do_userauth()

            # 4. Connection Protocol (RFC 4254)
            await self._connection_loop()
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.CancelledError):
            pass
        except SshProtocolError as exc:
            await self.transport.send_disconnect(SSH_DISCONNECT_PROTOCOL_ERROR, str(exc))
        finally:
            self._closed = True
            self.writer.close()
            try:
                await self.writer.wait_closed()
            except Exception:
                pass

    async def _do_kex(self, client_banner: bytes) -> None:
        server_kexinit = build_kexinit_payload()
        await self.transport.send_packet(server_kexinit)
        client_kexinit = await self.transport.recv_packet()
        client_algs = parse_kexinit_payload(client_kexinit)
        server_algs = parse_kexinit_payload(server_kexinit)
        neg = negotiate_algorithms(client_algs, server_algs)
        self.negotiated = neg

        host_priv, host_blob = self._host_key_for(neg.host_key)

        init_pkt = await self.transport.recv_packet()
        buf = SshBuffer(init_pkt)
        msg = buf.read_byte()
        if msg != SSH_MSG_KEXDH_INIT:
            raise SshProtocolError(f"Expected KEX init (30), got {msg}.")

        if neg.kex in ("curve25519-sha256", "curve25519-sha256@libssh.org"):
            client_pub_bytes = buf.read_string()
            if len(client_pub_bytes) != 32:
                raise SshProtocolError("Invalid X25519 client public key length.")
            server_eph = x25519.X25519PrivateKey.generate()
            server_pub_bytes = server_eph.public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw
            )
            shared_raw = server_eph.exchange(x25519.X25519PublicKey.from_public_bytes(client_pub_bytes))
            shared_int = int.from_bytes(shared_raw, "big")
            if shared_int == 0:
                raise SshProtocolError("Invalid all-zero X25519 shared secret.")
            k_mpint = ssh_pack_mpint(shared_int)
            exchange_hash = hashlib.sha256(
                b"".join(
                    [
                        ssh_pack_string(client_banner),
                        ssh_pack_string(SERVER_BANNER),
                        ssh_pack_string(client_kexinit),
                        ssh_pack_string(server_kexinit),
                        ssh_pack_string(host_blob),
                        ssh_pack_string(client_pub_bytes),
                        ssh_pack_string(server_pub_bytes),
                        k_mpint,
                    ]
                )
            ).digest()
            sig_blob = ssh_sign(host_priv, neg.host_key, exchange_hash)
            reply = (
                bytes([SSH_MSG_KEXDH_REPLY])
                + ssh_pack_string(host_blob)
                + ssh_pack_string(server_pub_bytes)
                + ssh_pack_string(sig_blob)
            )
        elif neg.kex == "diffie-hellman-group14-sha256":
            client_e = buf.read_mpint()
            if not (1 < client_e < DH_GROUP14_P - 1):
                raise SshProtocolError("Invalid DH client public value e.")
            y = secrets.randbits(256) | (1 << 255)
            server_f = pow(DH_GROUP14_G, y, DH_GROUP14_P)
            shared_int = pow(client_e, y, DH_GROUP14_P)
            k_mpint = ssh_pack_mpint(shared_int)
            exchange_hash = hashlib.sha256(
                b"".join(
                    [
                        ssh_pack_string(client_banner),
                        ssh_pack_string(SERVER_BANNER),
                        ssh_pack_string(client_kexinit),
                        ssh_pack_string(server_kexinit),
                        ssh_pack_string(host_blob),
                        ssh_pack_mpint(client_e),
                        ssh_pack_mpint(server_f),
                        k_mpint,
                    ]
                )
            ).digest()
            sig_blob = ssh_sign(host_priv, neg.host_key, exchange_hash)
            reply = (
                bytes([SSH_MSG_KEXDH_REPLY])
                + ssh_pack_string(host_blob)
                + ssh_pack_mpint(server_f)
                + ssh_pack_string(sig_blob)
            )
        else:
            raise SshProtocolError(f"Unsupported KEX algorithm '{neg.kex}'.")

        if not self.session_id:
            self.session_id = exchange_hash

        await self.transport.send_packet(reply)
        await self.transport.send_packet(bytes([SSH_MSG_NEWKEYS]))

        c2s_key_len, c2s_iv_len = CIPHER_SPECS[neg.cipher_c2s]
        s2c_key_len, s2c_iv_len = CIPHER_SPECS[neg.cipher_s2c]
        _, c2s_mac_len = MAC_SPECS[neg.mac_c2s]
        _, s2c_mac_len = MAC_SPECS[neg.mac_s2c]

        iv_c2s = derive_ssh_key(k_mpint, exchange_hash, b"A", self.session_id, c2s_iv_len)
        iv_s2c = derive_ssh_key(k_mpint, exchange_hash, b"B", self.session_id, s2c_iv_len)
        key_c2s = derive_ssh_key(k_mpint, exchange_hash, b"C", self.session_id, c2s_key_len)
        key_s2c = derive_ssh_key(k_mpint, exchange_hash, b"D", self.session_id, s2c_key_len)
        mac_c2s = derive_ssh_key(k_mpint, exchange_hash, b"E", self.session_id, c2s_mac_len)
        mac_s2c = derive_ssh_key(k_mpint, exchange_hash, b"F", self.session_id, s2c_mac_len)

        self.transport.activate_send_keys(neg.cipher_s2c, key_s2c, iv_s2c, neg.mac_s2c, mac_s2c)

        client_newkeys = await self.transport.recv_packet()
        if client_newkeys[0] != SSH_MSG_NEWKEYS:
            raise SshProtocolError(f"Expected SSH_MSG_NEWKEYS (21), got {client_newkeys[0]}.")
        self.transport.activate_recv_keys(neg.cipher_c2s, key_c2s, iv_c2s, neg.mac_c2s, mac_c2s)

    async def _do_userauth(self) -> None:
        svc_pkt = await self.transport.recv_packet()
        buf = SshBuffer(svc_pkt)
        if buf.read_byte() != SSH_MSG_SERVICE_REQUEST:
            raise SshProtocolError("Expected SSH_MSG_SERVICE_REQUEST.")
        service = buf.read_utf8()
        if service != "ssh-userauth":
            raise SshProtocolError(f"Unsupported SSH service '{service}'.")
        await self.transport.send_packet(bytes([SSH_MSG_SERVICE_ACCEPT]) + ssh_pack_string("ssh-userauth"))

        attempts = 0
        while attempts < 20:
            pkt = await self.transport.recv_packet()
            msg = pkt[0]
            if msg == SSH_MSG_DISCONNECT:
                return
            if msg != SSH_MSG_USERAUTH_REQUEST:
                raise SshProtocolError(f"Expected SSH_MSG_USERAUTH_REQUEST (50), got {msg}.")
            attempts += 1
            abuf = SshBuffer(pkt)
            abuf.read_byte()
            username = abuf.read_utf8()
            target_service = abuf.read_utf8()
            method = abuf.read_utf8()

            if target_service != "ssh-connection":
                await self._send_auth_failure()
                continue

            if method == "none":
                await self._send_auth_failure()
                continue

            if method == "password":
                _change_pw = abuf.read_bool()
                password = abuf.read_utf8()
                user, reason = verify_user_password(self.ctx, username, password)
                if user is not None:
                    self.username = username
                    self.user_record = user
                    await self.transport.send_packet(bytes([SSH_MSG_USERAUTH_SUCCESS]))
                    await emit_sftp_event(self.ctx, "login", username, protocol="SSH", ip=self.remote_ip)
                    return
                await emit_sftp_event(
                    self.ctx,
                    "login_failed",
                    username,
                    protocol="SSH",
                    ip=self.remote_ip,
                    status=2,
                    error=reason,
                )
                await self._send_auth_failure()
                continue

            if method == "publickey":
                has_sig = abuf.read_bool()
                alg = abuf.read_utf8()
                key_blob = abuf.read_string()
                user, pub_obj, reason = find_matching_user_pubkey(self.ctx, username, key_blob)
                if not has_sig:
                    if user is not None and pub_obj is not None:
                        ok_pkt = (
                            bytes([SSH_MSG_USERAUTH_PK_OK]) + ssh_pack_string(alg) + ssh_pack_string(key_blob)
                        )
                        await self.transport.send_packet(ok_pkt)
                    else:
                        await self._send_auth_failure()
                    continue

                sig_blob = abuf.read_string()
                if user is not None and pub_obj is not None:
                    signed_data = b"".join(
                        [
                            ssh_pack_string(self.session_id),
                            bytes([SSH_MSG_USERAUTH_REQUEST]),
                            ssh_pack_string(username),
                            ssh_pack_string(target_service),
                            ssh_pack_string("publickey"),
                            ssh_pack_bool(True),
                            ssh_pack_string(alg),
                            ssh_pack_string(key_blob),
                        ]
                    )
                    if ssh_verify(pub_obj, sig_blob, signed_data, expected_algorithm=alg):
                        self.username = username
                        self.user_record = user
                        await self.transport.send_packet(bytes([SSH_MSG_USERAUTH_SUCCESS]))
                        await emit_sftp_event(self.ctx, "login", username, protocol="SSH", ip=self.remote_ip)
                        return
                    reason = "Invalid public key signature"

                await emit_sftp_event(
                    self.ctx,
                    "login_failed",
                    username,
                    protocol="SSH",
                    ip=self.remote_ip,
                    status=2,
                    error=reason,
                )
                await self._send_auth_failure()
                continue

            await self._send_auth_failure()

        raise SshProtocolError("Too many authentication failures.")

    async def _send_auth_failure(self) -> None:
        pkt = (
            bytes([SSH_MSG_USERAUTH_FAILURE])
            + ssh_pack_namelist(["password", "publickey"])
            + ssh_pack_bool(False)
        )
        await self.transport.send_packet(pkt)

    async def _send_channel_data(self, ch: _ServerChannel, data: bytes) -> None:
        chunk_max = max(1024, min(ch.remote_max_packet, 32768))
        pos = 0
        while pos < len(data):
            piece = data[pos : pos + chunk_max]
            pos += len(piece)
            pkt = bytes([SSH_MSG_CHANNEL_DATA]) + ssh_pack_uint32(ch.remote_id) + ssh_pack_string(piece)
            await self.transport.send_packet(pkt)

    async def _connection_loop(self) -> None:
        if self.user_record is None:
            return
        while not self._closed:
            pkt = await self.transport.recv_packet()
            buf = SshBuffer(pkt)
            msg = buf.read_byte()

            if msg == SSH_MSG_DISCONNECT:
                return

            if msg == SSH_MSG_GLOBAL_REQUEST:
                _req_name = buf.read_utf8()
                want_reply = buf.read_bool()
                if want_reply:
                    await self.transport.send_packet(bytes([SSH_MSG_REQUEST_FAILURE]))
                continue

            if msg == SSH_MSG_CHANNEL_OPEN:
                chan_type = buf.read_utf8()
                remote_id = buf.read_uint32()
                remote_window = buf.read_uint32()
                remote_max_pkt = buf.read_uint32()
                if chan_type != "session":
                    fail = (
                        bytes([SSH_MSG_CHANNEL_OPEN_FAILURE])
                        + ssh_pack_uint32(remote_id)
                        + ssh_pack_uint32(3)  # SSH_OPEN_UNKNOWN_CHANNEL_TYPE
                        + ssh_pack_string(f"Unsupported channel type '{chan_type}'.")
                        + ssh_pack_string("en")
                    )
                    await self.transport.send_packet(fail)
                    continue
                local_id = self._next_channel_id
                self._next_channel_id += 1
                ch = _ServerChannel(
                    local_id=local_id,
                    remote_id=remote_id,
                    remote_window=remote_window,
                    remote_max_packet=remote_max_pkt,
                )
                self._channels[local_id] = ch
                confirm = (
                    bytes([SSH_MSG_CHANNEL_OPEN_CONFIRMATION])
                    + ssh_pack_uint32(remote_id)
                    + ssh_pack_uint32(local_id)
                    + ssh_pack_uint32(ch.local_window)
                    + ssh_pack_uint32(32768)
                )
                await self.transport.send_packet(confirm)
                continue

            if msg == SSH_MSG_CHANNEL_REQUEST:
                local_id = buf.read_uint32()
                req_type = buf.read_utf8()
                want_reply = buf.read_bool()
                ch = self._channels.get(local_id)
                if ch is None:
                    continue
                ok = False
                if req_type == "subsystem":
                    subsystem = buf.read_utf8()
                    if subsystem == "sftp":
                        ch.sftp = SftpSubsystem(self.ctx, self.user_record, remote_ip=self.remote_ip)
                        self.protocol = "SFTP"
                        ok = True
                if want_reply:
                    reply_code = SSH_MSG_CHANNEL_SUCCESS if ok else SSH_MSG_CHANNEL_FAILURE
                    await self.transport.send_packet(bytes([reply_code]) + ssh_pack_uint32(ch.remote_id))
                continue

            if msg == SSH_MSG_CHANNEL_DATA:
                local_id = buf.read_uint32()
                data = buf.read_string()
                ch = self._channels.get(local_id)
                if ch is None:
                    continue
                ch.local_window -= len(data)
                if ch.local_window < 1024 * 1024:
                    delta = 2 * 1024 * 1024 - ch.local_window
                    ch.local_window += delta
                    adj = (
                        bytes([SSH_MSG_CHANNEL_WINDOW_ADJUST])
                        + ssh_pack_uint32(ch.remote_id)
                        + ssh_pack_uint32(delta)
                    )
                    await self.transport.send_packet(adj)
                if ch.sftp is not None:
                    replies = await ch.sftp.feed(data)
                    for reply in replies:
                        await self._send_channel_data(ch, reply)
                continue

            if msg == SSH_MSG_CHANNEL_WINDOW_ADJUST:
                local_id = buf.read_uint32()
                delta = buf.read_uint32()
                ch = self._channels.get(local_id)
                if ch is not None:
                    ch.remote_window += delta
                continue

            if msg == SSH_MSG_CHANNEL_EOF:
                local_id = buf.read_uint32()
                ch = self._channels.get(local_id)
                if ch is not None:
                    await self.transport.send_packet(
                        bytes([SSH_MSG_CHANNEL_EOF]) + ssh_pack_uint32(ch.remote_id)
                    )
                    if ch.sftp is not None:
                        # Mirror OpenSSH sftp-server teardown: send exit-status 0 and close channel.
                        exit_req = (
                            bytes([SSH_MSG_CHANNEL_REQUEST])
                            + ssh_pack_uint32(ch.remote_id)
                            + ssh_pack_string("exit-status")
                            + ssh_pack_bool(False)
                            + ssh_pack_uint32(0)
                        )
                        await self.transport.send_packet(exit_req)
                        self._channels.pop(local_id, None)
                        await self.transport.send_packet(
                            bytes([SSH_MSG_CHANNEL_CLOSE]) + ssh_pack_uint32(ch.remote_id)
                        )
                continue

            if msg == SSH_MSG_CHANNEL_CLOSE:
                local_id = buf.read_uint32()
                ch = self._channels.pop(local_id, None)
                if ch is not None:
                    await self.transport.send_packet(
                        bytes([SSH_MSG_CHANNEL_CLOSE]) + ssh_pack_uint32(ch.remote_id)
                    )
                continue

            # Unknown message: send SSH_MSG_UNIMPLEMENTED per RFC 4253.
            unimpl = bytes([SSH_MSG_UNIMPLEMENTED]) + ssh_pack_uint32(
                (self.transport.recv_seq - 1) & 0xFFFFFFFF
            )
            await self.transport.send_packet(unimpl)
