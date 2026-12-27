"""OpenTelemetry GenAI semantic-convention alignment for vsp_otel.genai."""
import pytest

from vsp_otel.genai import model_attributes


def base(**kw):
    args = dict(operation="chat", provider="openai", model="m", input_tokens=100, output_tokens=30)
    args.update(kw)
    return model_attributes(**args)


def test_legacy_call_is_unchanged():
    assert base() == {
        "gen_ai.operation.name": "chat",
        "gen_ai.provider.name": "openai",
        "gen_ai.request.model": "m",
        "gen_ai.usage.input_tokens": 100,
        "gen_ai.usage.output_tokens": 30,
    }


def test_breakdowns_are_emitted_without_double_counting_totals():
    attrs = base(cache_read_input_tokens=40, cache_write_input_tokens=5, reasoning_output_tokens=12,
                 finish_reasons=["stop", "tool_calls"], response_model="m-2026", response_id="resp_1",
                 conversation_id="conv_1", stream=False)
    assert attrs["gen_ai.usage.input_tokens"] == 100
    assert attrs["gen_ai.usage.output_tokens"] == 30
    assert attrs["gen_ai.usage.cache_read.input_tokens"] == 40
    assert attrs["gen_ai.usage.cache_write.input_tokens"] == 5
    assert attrs["gen_ai.usage.reasoning.output_tokens"] == 12
    assert attrs["gen_ai.response.finish_reasons"] == ["stop", "tool_calls"]
    assert attrs["gen_ai.response.model"] == "m-2026"
    assert attrs["gen_ai.response.id"] == "resp_1"
    assert attrs["gen_ai.conversation.id"] == "conv_1"
    assert attrs["gen_ai.request.stream"] is False


def test_zero_counts_are_valid():
    attrs = base(input_tokens=0, output_tokens=0, cache_read_input_tokens=0, reasoning_output_tokens=0)
    assert attrs["gen_ai.usage.cache_read.input_tokens"] == 0
    assert attrs["gen_ai.usage.reasoning.output_tokens"] == 0


@pytest.mark.parametrize("field", ["cache_read_input_tokens", "cache_write_input_tokens", "reasoning_output_tokens"])
@pytest.mark.parametrize("bad", [-1, 1.0, True, float("nan"), float("inf"), "1"])
def test_invalid_breakdown_counts_rejected(field, bad):
    with pytest.raises(ValueError):
        base(**{field: bad})


def test_breakdowns_cannot_exceed_inclusive_totals():
    with pytest.raises(ValueError):
        base(cache_read_input_tokens=101)
    with pytest.raises(ValueError):
        base(reasoning_output_tokens=31)
    assert base(cache_read_input_tokens=100, reasoning_output_tokens=30)


def test_cached_response_omits_usage_and_rejects_usage_counts():
    attrs = model_attributes(operation="chat", provider="openai", model="m",
                             input_tokens=None, output_tokens=None, response_cached=True,
                             response_id="resp_cached")
    assert attrs["gen_ai.response.cached"] is True
    assert not any(k.startswith("gen_ai.usage.") for k in attrs)
    assert attrs["gen_ai.response.id"] == "resp_cached"
    for kw in ({"input_tokens": 0, "output_tokens": 0}, {"input_tokens": 5, "output_tokens": None},
               {"input_tokens": None, "output_tokens": None, "cache_read_input_tokens": 0}):
        with pytest.raises(ValueError):
            model_attributes(operation="chat", provider="openai", model="m", response_cached=True, **kw)


def test_missing_totals_rejected_when_not_cached():
    with pytest.raises(ValueError):
        model_attributes(operation="chat", provider="openai", model="m", input_tokens=None, output_tokens=3)
    with pytest.raises(ValueError):
        model_attributes(operation="chat", provider="openai", model="m", input_tokens=None,
                         output_tokens=None, response_cached=False)


@pytest.mark.parametrize("bad", ["stop", [], ["stop", ""], [1], [None], b"stop"])
def test_invalid_finish_reasons_rejected(bad):
    with pytest.raises(ValueError):
        base(finish_reasons=bad)


@pytest.mark.parametrize("field", ["stream", "response_cached"])
@pytest.mark.parametrize("bad", [0, 1, "true"])
def test_boolean_fields_reject_non_booleans(field, bad):
    with pytest.raises(ValueError):
        base(**{field: bad})


@pytest.mark.parametrize("field", ["response_model", "response_id", "conversation_id"])
@pytest.mark.parametrize("bad", ["", "  ", " padded ", 5])
def test_identifier_fields_reject_empty_or_non_strings(field, bad):
    with pytest.raises(ValueError):
        base(**{field: bad})


def test_cached_false_keeps_usage():
    attrs = base(response_cached=False)
    assert attrs["gen_ai.response.cached"] is False
    assert attrs["gen_ai.usage.input_tokens"] == 100


@pytest.mark.parametrize("field", ["input_tokens", "output_tokens", "max_tokens"])
@pytest.mark.parametrize("bad", ["1", True, -1, 1.5])
def test_token_counts_are_validated_before_numeric_comparisons(field, bad):
    with pytest.raises(ValueError, match=field):
        base(**{field: bad})


def test_cache_read_and_write_share_the_input_budget():
    for read, write in ((None, 101), (60, 41), (0, 101)):
        with pytest.raises(ValueError, match="input_tokens"):
            base(cache_read_input_tokens=read, cache_write_input_tokens=write)
    assert base(cache_read_input_tokens=60, cache_write_input_tokens=40)[
        "gen_ai.usage.input_tokens"
    ] == 100


@pytest.mark.parametrize("reason", [" ", " stop", "stop\n", "a\nb"])
def test_finish_reasons_reject_blank_padded_or_multiline_values(reason):
    with pytest.raises(ValueError, match="finish_reasons"):
        base(finish_reasons=[reason])


@pytest.mark.parametrize("field", ["response_model", "response_id", "conversation_id"])
def test_new_identifiers_reject_embedded_newlines(field):
    with pytest.raises(ValueError, match=field):
        base(**{field: "first\nsecond"})


def test_new_response_strings_use_existing_redaction_without_scrubbing_usage():
    attrs = base(
        response_model="api_key=fixture-value",
        response_id="token=fixture-value",
        conversation_id="password:fixture-value",
        finish_reasons=["stop", "Bearer fixture-value"],
        cache_write_input_tokens=2,
    )
    assert "fixture-value" not in repr(attrs)
    for key in ("gen_ai.response.model", "gen_ai.response.id", "gen_ai.conversation.id"):
        assert "[REDACTED]" in attrs[key]
    assert attrs["gen_ai.response.finish_reasons"] == ["stop", "Bearer [REDACTED]"]
    assert attrs["gen_ai.usage.cache_write.input_tokens"] == 2


def test_cached_response_accepts_omitted_totals():
    attrs = model_attributes(operation="chat", provider="openai", model="m", response_cached=True)
    assert attrs["gen_ai.response.cached"] is True
    assert not any(key.startswith("gen_ai.usage.") for key in attrs)
