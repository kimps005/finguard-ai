from backend.broker import BrokerError
from backend.redaction import MAX_DETAIL, redacted


def test_redacted_masks_accounts_and_credentials():
    exc = BrokerError("EGW00123 계좌 12345678-01 token=abc appkey=xyz Bearer eyJhbGci 1234567890123")
    text = redacted(exc)
    assert text.startswith("BrokerError: EGW00123")
    for secret in ("12345678-01", "abc", "xyz", "eyJhbGci", "1234567890123"):
        assert secret not in text


def test_redacted_cuts_long_messages_and_keeps_bare_types():
    assert len(redacted(BrokerError("x" * 1000))) == len("BrokerError: ") + MAX_DETAIL
    assert redacted(TimeoutError()) == "TimeoutError"
