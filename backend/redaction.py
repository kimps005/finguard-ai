"""Exception text that may go to the log: credential-shaped pieces and account numbers masked."""

import re


# Account numbers (8+2 digits or a 10+ digit run) and anything shaped like a credential never reach the log.
# KIS error text carries rt_cd, msg_cd and msg1 only; keys and tokens travel in headers, not in messages.
SECRET = re.compile(r"\d{10,}|\d{8}-\d{2}|(?i:bearer\s+\S+|(?:appkey|appsecret|token|authorization)\S*)")
MAX_DETAIL = 300


def redacted(exc: BaseException) -> str:
    """`Type: message` with secrets masked and the message cut to MAX_DETAIL; the type alone when it is empty."""
    text = SECRET.sub("***", str(exc))[:MAX_DETAIL]
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__
