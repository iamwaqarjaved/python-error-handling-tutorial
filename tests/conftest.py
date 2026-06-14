"""
conftest.py — Shared pytest fixtures for the error-handling tutorial test suite.

Fixtures defined here are available to all test modules without importing.
"""

import logging
import os

import pytest


@pytest.fixture(autouse=True)
def reset_logging():
    """
    Reset the root logger after each test so logging configuration from one
    test does not bleed into the next.
    """
    root = logging.getLogger()
    original_level = root.level
    original_handlers = root.handlers[:]
    yield
    root.handlers = original_handlers
    root.setLevel(original_level)


@pytest.fixture
def env_with_required_vars(monkeypatch):
    """
    Set the minimum required environment variables for Settings to load.
    Use this in any test that imports src.secrets.settings.
    """
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost:5432/test_db")
    monkeypatch.setenv("SECRET_KEY", "test-only-secret-key-not-for-production")
    yield


@pytest.fixture
def fake_api_key() -> str:
    """A realistic-looking but fake API key for use in tests."""
    return "sk-test-fakekeythatisnotreal12345678"


@pytest.fixture
def fake_stripe_key() -> str:
    return "sk_test_stripe_fakekeyfortesting12345"
