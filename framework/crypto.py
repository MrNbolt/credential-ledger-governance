"""Ed25519 keys and signatures.

Research note: node and institution keys are derived deterministically from a
seed so that experiments are reproducible and no private key ever needs to be
stored or logged. This is acceptable for a closed laboratory test bed only;
a real deployment must use randomly generated, protected keys.
"""
import hashlib

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)


class KeyPair:
    def __init__(self, private_key: Ed25519PrivateKey):
        self._priv = private_key
        raw = private_key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        self.pub_hex = raw.hex()

    @classmethod
    def from_seed_text(cls, text: str) -> "KeyPair":
        """Derive a keypair from text, e.g. 'run-42/node-03' (laboratory use only)."""
        seed32 = hashlib.sha256(text.encode("utf-8")).digest()
        return cls(Ed25519PrivateKey.from_private_bytes(seed32))

    def sign(self, message: bytes) -> str:
        return self._priv.sign(message).hex()


def verify(pub_hex: str, message: bytes, sig_hex: str) -> bool:
    """True only if sig_hex is a valid Ed25519 signature of message by pub_hex."""
    try:
        pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub_hex))
        pub.verify(bytes.fromhex(sig_hex), message)
        return True
    except (InvalidSignature, ValueError):
        return False
