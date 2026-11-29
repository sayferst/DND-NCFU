"""Client verifies the host's identity before transmitting credentials."""

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from rpg_vkr.hosted_connection import HostedConnection, HostedError, HostedProfile, verify_identity
from server.hosted_identity import HostIdentity


def test_host_signature_binds_nonce_and_current_public_address(tmp_path):
    identity = HostIdentity(tmp_path, "test-installation", private=Ed25519PrivateKey.generate())
    endpoint = "https://example.com/api/v1"
    identity.set_endpoint(endpoint)
    nonce = "fixture-challenge-001"
    proof = identity.identity(nonce)
    verify_identity(proof, identity.public_key, endpoint, nonce)
    for changed, address, challenge in (
        (proof | {"protocol": 9}, endpoint, nonce),
        (proof, "https://other.example.com/api/v1", nonce),
        (proof, endpoint, "fixture-challenge-002"),
    ):
        with pytest.raises(HostedError, match="host_identity_failed"):
            verify_identity(changed, identity.public_key, address, challenge)


def test_failed_identity_never_sends_a_password_or_saved_token(tmp_path, monkeypatch):
    identity = HostIdentity(tmp_path, "test-installation", private=Ed25519PrivateKey.generate())
    identity.set_endpoint("https://example.com/api/v1")
    profile = HostedProfile(
        "tester",
        discovery="https://raw.githubusercontent.com/sayferst/DND-NCFU/local-master-address/endpoint.json",
        public_key=identity.public_key,
    )
    client = HostedConnection(profile, tmp_path)
    client.token = "saved-token-must-not-leak"
    monkeypatch.setattr(
        "rpg_vkr.hosted_connection.fetch",
        lambda *_args, **_kwargs: {"endpoint": identity.endpoint, "sequence": 1},
    )
    calls = []

    def fake_exchange(endpoint, route, payload, *, token=None, timeout=10):
        calls.append((route, payload, token))
        return identity.identity("wrong-challenge-001")

    monkeypatch.setattr(client, "exchange", fake_exchange)
    with pytest.raises(HostedError, match="host_identity_failed"):
        client.call("accounts/login", name="tester", password="fixture-password")
    assert len(calls) == 1 and calls[0][0] == "identity" and calls[0][2] == ""
    assert "password" not in calls[0][1]


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://example.com/api/v1",
        "https://127.0.0.1/api/v1",
        "http://127.0.0.1:8787/api/v2",
        "http://user:secret@127.0.0.1:8787/api/v1",
    ],
)
def test_owner_profile_cannot_be_an_unprotected_remote_host(endpoint):
    with pytest.raises(ValueError):
        HostedProfile("owner", endpoint=endpoint)
