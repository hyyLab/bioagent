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



def test_log_sanitizer_redacts_api_keys_tokens_and_bearer_headers():
    from bioresearch.services.events import sanitize_log_text

    trace = (
        "request failed api_key=api-secret "
        "access_token=access-secret "
        "Authorization: Bearer bearer-secret "
        "password: 'quoted-secret'"
    )
    sanitized = sanitize_log_text(trace)

    assert "api-secret" not in sanitized
    assert "access-secret" not in sanitized
    assert "bearer-secret" not in sanitized
    assert "quoted-secret" not in sanitized
    assert "[REDACTED]" in sanitized


def test_log_sanitizer_redacts_generic_tokens_signatures_and_cookies():
    from bioresearch.services.events import sanitize_log_text

    trace = (
        "token=opaque-token "
        "client_secret=client-secret-value "
        "X-Amz-Signature=signature-value "
        "Cookie=session-cookie"
    )
    sanitized = sanitize_log_text(trace)

    assert "opaque-token" not in sanitized
    assert "client-secret-value" not in sanitized
    assert "signature-value" not in sanitized
    assert "session-cookie" not in sanitized
    assert sanitized.count("[REDACTED]") >= 4
