import pytest

from oa_sdk.errors import BlindSignatureUnavailableError, OAProtocolError
from oa_sdk.tickets.issuer import PrivacyPassTokenClient
from oa_sdk.tickets.store import TicketStore


def test_existing_ticket_operations_do_not_require_node(monkeypatch):
    monkeypatch.setenv("PATH", "")
    assert TicketStore().count_active() == 0
    with pytest.raises(BlindSignatureUnavailableError, match="Node.js on PATH"):
        PrivacyPassTokenClient().create_blinded_requests(public_key="unused", count=1)


def test_incomplete_batch_fails_before_finalization():
    with pytest.raises(OAProtocolError, match="Missing signed response for ticket index 1"):
        PrivacyPassTokenClient().finalize_signed_responses(
            signed_responses=[(0, "response")], state_ids={0: {}, 1: {}}
        )


def test_issuance_binds_request_to_the_key_used_for_blinding(monkeypatch):
    import hashlib
    from unittest.mock import Mock

    from oa_sdk.config import OAConfig
    from oa_sdk.tickets.issuer import TicketIssuerService
    from oa_sdk.transport import TransportResult

    transport = Mock()
    transport.request_json.side_effect = [
        TransportResult(200, {"public_key": "-_8"}, "", {}),
        TransportResult(200, {"signed_responses": [[0, "signed"]]}, "", {}),
    ]
    issuer = TicketIssuerService(config=OAConfig(), transport=transport)
    monkeypatch.setattr(issuer._privacy_pass, "create_blinded_requests", Mock(return_value=([(0, "blind")], {})))
    monkeypatch.setattr(issuer._privacy_pass, "finalize_signed_responses", Mock(return_value=[]))
    issuer.redeem_code(credential="test0001")
    body = transport.request_json.call_args.kwargs["json_body"]
    assert body["expected_key_id"] == hashlib.sha256(bytes([251, 255])).hexdigest()
