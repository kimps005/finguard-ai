"""Internal token shared by tests that call the ASGI app directly."""

TEST_TOKEN = "test-internal-token-" + "x" * 32
INTERNAL_HEADERS = {"X-Internal-Token": TEST_TOKEN}
