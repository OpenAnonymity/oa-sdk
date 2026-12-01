from __future__ import annotations

import base64
import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Tuple

from ..config import OAConfig
from ..errors import BlindSignatureUnavailableError, OAProtocolError
from ..models import Ticket, TicketRedeemResult
from ..retry_policy import endpoint_retry_allowed
from ..transport import HTTPTransport, ensure_success

_TICKET_HELPER = Path(__file__).with_name("js") / "tickets.mjs"


def _run_ticket_helper(operation: str, **parameters: object) -> str:
    try:
        result = subprocess.run(
            ["node", str(_TICKET_HELPER)],
            input=json.dumps({"operation": operation, **parameters}),
            text=True,
            capture_output=True,
        )
    except FileNotFoundError as exc:
        raise BlindSignatureUnavailableError(
            "Ticket-code redemption requires Node.js on PATH."
        ) from exc
    if result.returncode == 2:
        raise BlindSignatureUnavailableError(
            "Ticket-code redemption requires Node.js with Web Crypto enabled."
        )
    if result.returncode:
        raise OAProtocolError(f"Unable to {operation} tickets using the bundled Privacy Pass client.")
    return result.stdout


class PrivacyPassTokenClient:
    def create_blinded_requests(
        self, *, public_key: str, count: int
    ) -> tuple[list[tuple[int, str]], dict[int, dict[str, object]]]:
        if count <= 0:
            raise ValueError("count must be positive")
        requests = []
        states = {}
        output = _run_ticket_helper("blind", publicKey=public_key, count=count)
        batch: list[tuple[str, dict[str, object]]] = json.loads(output)
        for index, (request, state) in enumerate(batch):
            requests.append((index, request))
            states[index] = state
        return requests, states

    def finalize_signed_responses(
        self, *, signed_responses: list[tuple[int, str]], state_ids: dict[int, dict[str, object]]
    ) -> list[Ticket]:
        responses = dict(signed_responses)
        pairs = []
        for index, state in sorted(state_ids.items()):
            if index not in responses:
                raise OAProtocolError(f"Missing signed response for ticket index {index}")
            pairs.append((responses[index], state))
        tokens: list[str] = json.loads(_run_ticket_helper("finalize", pairs=pairs))
        created_at = datetime.now(timezone.utc).isoformat()
        return [
            Ticket(finalized_ticket=token, signed_response=response, created_at=created_at)
            for token, (response, _) in zip(tokens, pairs, strict=True)
        ]


class TicketIssuerService:
    def __init__(self, *, config: OAConfig, transport: HTTPTransport) -> None:
        self._config = config
        self._transport = transport
        self._privacy_pass = PrivacyPassTokenClient()

    def fetch_public_key(self) -> str:
        url = f"{self._config.org_api_base}/api/ticket/issue/public-key"
        result = self._transport.request_json(
            "GET",
            url,
            allow_retry=endpoint_retry_allowed("ticket_issue_public_key"),
            context="ticket issue public key",
        )
        ensure_success(result, context="ticket issue public key")

        if not isinstance(result.data, dict) or not isinstance(result.data.get("public_key"), str):
            raise OAProtocolError("Public key response missing 'public_key'")
        return result.data["public_key"]

    def redeem_code(
        self,
        *,
        credential: str,
        requested_count: Optional[int] = None,
    ) -> TicketRedeemResult:
        count = requested_count or infer_ticket_count_from_code(credential)
        if count is None:
            raise ValueError(
                "Unable to infer ticket count from credential. Provide requested_count explicitly."
            )

        public_key = self.fetch_public_key()
        blinded_requests, state_ids = self._privacy_pass.create_blinded_requests(
            public_key=public_key,
            count=count,
        )

        url = f"{self._config.org_api_base}/api/alpha-register"
        result = self._transport.request_json(
            "POST",
            url,
            headers={"Content-Type": "application/json"},
            json_body={
                "credential": credential,
                "blinded_requests": blinded_requests,
                "expected_key_id": hashlib.sha256(
                    base64.urlsafe_b64decode(public_key + "=" * (-len(public_key) % 4))
                ).hexdigest(),
            },
            allow_retry=endpoint_retry_allowed("alpha_register"),
            context="alpha register",
        )
        ensure_success(result, context="alpha register")

        if not isinstance(result.data, dict):
            raise OAProtocolError("alpha register response is not an object")

        signed_responses = result.data.get("signed_responses")
        if not isinstance(signed_responses, list):
            raise OAProtocolError("alpha register response missing signed_responses")

        parsed_signed: List[Tuple[int, str]] = []
        for pair in signed_responses:
            if not isinstance(pair, list | tuple) or len(pair) != 2:
                continue
            index, response_b64 = pair
            if isinstance(index, int) and isinstance(response_b64, str):
                parsed_signed.append((index, response_b64))

        tickets = self._privacy_pass.finalize_signed_responses(
            signed_responses=parsed_signed,
            state_ids=state_ids,
        )

        return TicketRedeemResult(
            tickets_issued=len(tickets),
            expires_at=result.data.get("expires_at") if isinstance(result.data.get("expires_at"), int) else None,
            public_key=result.data.get("public_key") if isinstance(result.data.get("public_key"), str) else None,
            tickets=tickets,
        )


def infer_ticket_count_from_code(credential: str) -> int | None:
    if len(credential) < 4:
        return None
    suffix = credential[-4:]
    try:
        value = int(suffix, 16)
    except ValueError:
        return None
    if value <= 0:
        return None
    return value
