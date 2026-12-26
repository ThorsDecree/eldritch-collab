from __future__ import annotations

from vestigia.mcp_diagnostics import (
    BoundedTextCapture,
    normalize_mcp_failure,
)


def test_nested_exception_group_classifies_leaf_without_exposing_messages() -> None:
    private = "C:\\Users\\resident\\home token=never-show-this"
    error = ExceptionGroup(
        "outer wrapper",
        [
            ExceptionGroup(
                "inner wrapper",
                [
                    FileNotFoundError(private),
                    RuntimeError("opaque details never-show-this"),
                ],
            )
        ],
    )

    diagnostic = normalize_mcp_failure(error, stage="discovery")

    assert diagnostic.code == "mcp_process_missing"
    assert diagnostic.exception_types == ("FileNotFoundError", "RuntimeError")
    assert "next step:" in diagnostic.resident_message().lower()
    assert private not in diagnostic.resident_message()
    assert "never-show-this" not in str(diagnostic.as_dict())


def test_missing_module_in_bounded_child_stderr_is_useful_but_safe() -> None:
    capture = BoundedTextCapture(limit=256)
    capture.write(
        "ModuleNotFoundError: No module named 'keyring' at C:\\private\\home "
        "token=never-show-this"
    )

    diagnostic = normalize_mcp_failure(
        RuntimeError("Connection closed"),
        stage="discovery",
        child_stderr=capture,
    )

    assert diagnostic.code == "mcp_dependency_missing"
    assert diagnostic.dependency_module == "keyring"
    assert "keyring" in diagnostic.summary
    assert diagnostic.child_stderr_present is True
    assert "never-show-this" not in diagnostic.resident_message()
    assert "C:\\private\\home" not in str(diagnostic.as_dict())


def test_stderr_capture_is_bounded_and_reports_truncation() -> None:
    capture = BoundedTextCapture(limit=12)
    assert capture.write("abcdefghijklmno") == 15

    assert capture.text == "abcdefghijkl"
    assert capture.characters_captured == 12
    assert capture.truncated is True


def test_timeout_connection_and_permission_failures_remain_distinct() -> None:
    timeout = normalize_mcp_failure(TimeoutError("private path"), stage="discovery")
    lost = normalize_mcp_failure(
        ExceptionGroup("wrapper", [RuntimeError("opaque"), ConnectionError("secret")]),
        stage="discovery",
    )
    denied = normalize_mcp_failure(PermissionError("private path"), stage="tool_call")

    assert timeout.code == "mcp_timeout"
    assert lost.code == "mcp_connection_lost"
    assert denied.code == "mcp_permission_denied"
    assert "private path" not in timeout.resident_message()
    assert "secret" not in lost.resident_message()


def test_unknown_failure_does_not_echo_exception_text() -> None:
    diagnostic = normalize_mcp_failure(
        RuntimeError("C:\\Users\\resident\\token=never-show-this"),
        stage="discovery",
    )

    assert diagnostic.code == "mcp_unknown_failure"
    assert "never-show-this" not in diagnostic.resident_message()
    assert "C:\\Users" not in str(diagnostic.as_dict())
