from bioresearch.services.events import _sanitize


def test_event_sanitizer_redacts_compound_secret_field_names():
    sanitized = _sanitize(
        {
            "api_key": "top-secret",
            "llm_api_key": "llm-secret",
            "access_token": "access-secret",
            "ordinary_value": "visible",
        }
    )
    assert sanitized["api_key"] == "[REDACTED]"
    assert sanitized["llm_api_key"] == "[REDACTED]"
    assert sanitized["access_token"] == "[REDACTED]"
    assert sanitized["ordinary_value"] == "visible"
