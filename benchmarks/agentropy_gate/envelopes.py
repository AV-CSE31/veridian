#!/usr/bin/env python3
"""Run the signed-envelope comparison with synthetic actions and ephemeral keys.

    uv run --no-project --with biscuit-python==0.4.0 --with securesystemslib==1.6.0 \
      --with cryptography==50.0.2 python benchmarks/agentropy_gate/envelopes.py
"""

from __future__ import annotations

import hashlib
import json
from importlib.metadata import version

from biscuit_auth import AuthorizationError, AuthorizerBuilder, Biscuit, KeyPair
from securesystemslib.dsse import Envelope
from securesystemslib.signer import CryptoSigner

AUDIENCE = "synthetic-payment-adapter"
PERMIT_ID = "permit-fixture-001"
PERMIT_TYPE = "application/vnd.agentropy.fixture-permit+json"
RECEIPT_TYPE = "application/vnd.agentropy.fixture-receipt+json"


def action_digest(amount_minor: int) -> str:
    action = {"amount_minor": amount_minor, "currency": "USD", "destination": "mock-clearing"}
    encoded = json.dumps(action, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def check_dsse() -> dict[str, object]:
    signer = CryptoSigner.generate_ed25519()
    digest = action_digest(800)

    def sign(payload_type: str, payload: dict[str, str]) -> str:
        envelope = Envelope(json.dumps(payload, sort_keys=True).encode(), payload_type, {})
        envelope.sign(signer)
        return json.dumps(envelope.to_dict())

    def bound(wire: str, payload_type: str, expected_digest: str) -> bool:
        envelope = Envelope.from_dict(json.loads(wire))
        envelope.verify([signer.public_key], threshold=1)
        payload = json.loads(envelope.payload)
        return (
            envelope.payload_type == payload_type
            and payload["action_digest"] == expected_digest
            and payload["permit_id"] == PERMIT_ID
            and payload["audience"] == AUDIENCE
        )

    claims = {"action_digest": digest, "permit_id": PERMIT_ID, "audience": AUDIENCE}
    permit = sign(PERMIT_TYPE, claims)
    receipt = sign(RECEIPT_TYPE, claims | {"outcome": "committed"})
    results = {
        "version": version("securesystemslib"),
        "permit_verified_offline": bound(permit, PERMIT_TYPE, digest),
        "receipt_verified_offline": bound(receipt, RECEIPT_TYPE, digest),
        "changed_action_rejected": not bound(permit, PERMIT_TYPE, action_digest(801)),
        "receipt_type_rejected_as_permit": not bound(receipt, PERMIT_TYPE, digest),
        "same_permit_still_verifies_on_recheck": bound(permit, PERMIT_TYPE, digest),
    }
    assert all(results.values()), results
    return results


def check_biscuit() -> dict[str, object]:
    root = KeyPair()
    digest = action_digest(800)
    builder = Biscuit.builder()
    builder.add_code(
        "permit_id({permit}); check if action_digest({digest}), audience({audience});",
        {"permit": PERMIT_ID, "digest": digest, "audience": AUDIENCE},
    )
    encoded = builder.build(root.private_key).to_bytes()

    def authorize(ambient_digest: str, ambient_audience: str) -> bool:
        permit = Biscuit.from_bytes(encoded, root.public_key)
        authorizer = AuthorizerBuilder(
            "action_digest({digest}); audience({audience}); allow if permit_id({permit});",
            {"digest": ambient_digest, "audience": ambient_audience, "permit": PERMIT_ID},
        ).build(permit)
        try:
            authorizer.authorize()
        except AuthorizationError:
            return False
        return True

    results = {
        "version": version("biscuit-python"),
        "permit_verified_offline": authorize(digest, AUDIENCE),
        "changed_action_rejected": not authorize(action_digest(801), AUDIENCE),
        "wrong_audience_rejected": not authorize(digest, "another-adapter"),
        "same_permit_still_verifies_on_recheck": authorize(digest, AUDIENCE),
        "revocation_identifier_present": bool(
            Biscuit.from_bytes(encoded, root.public_key).revocation_ids
        ),
    }
    assert all(results.values()), results
    return results


if __name__ == "__main__":
    print(json.dumps({"dsse": check_dsse(), "biscuit": check_biscuit()}, sort_keys=True))
