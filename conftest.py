"""Repo-root pytest configuration.

Provides a fallback dummy ``OPENAI_API_KEY`` when the environment doesn't
already supply one. Several tests construct real LLM providers (e.g.
``WebChatAgent`` -> ``get_llm_provider()`` -> ``AsyncOpenAI(...)``) whose
underlying SDK client raises ``OpenAIError: Missing credentials`` at
construction time if no key is present. Those tests mock the actual network
calls, so a syntactically-present-but-fake key is all that's needed.

Without this, the suite passes only in checkouts that happen to have a
``.env`` (loaded by dotenv) with a real key -- and fails in every clean
git worktree, where ``.env`` (gitignored) is absent. This is exactly what
makes self-upgrade runs (which execute in worktrees) report spurious test
failures. Setting a fallback here makes the suite credential-independent
while leaving real keys untouched when they are provided.
"""
import os


def pytest_configure(config):  # noqa: ARG001 - pytest hook signature
    os.environ.setdefault("OPENAI_API_KEY", "sk-test-dummy-key-for-tests")
