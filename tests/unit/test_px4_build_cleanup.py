"""Build cleanup cannot inherit an evidence filename or touch foreign containers."""

import copy

import pytest

from adaptive_agent_harness.runtime.build_cleanup import cleanup_owned_build


@pytest.fixture
def lifecycle():
    row = {
        "Name": "/owned",
        "Id": "a" * 64,
        "Config": {"Labels": {"org.adaptive-harness.phase13-build": "run"}},
        "State": {"Running": False, "Pid": 0},
    }
    calls = []

    def inspect(name, timeout):
        calls.append(("inspect", name, timeout))
        return copy.deepcopy(row)

    def stop(name, timeout):
        calls.append(("stop", name, timeout))
        row["State"] = {"Running": False, "Pid": 0}

    def kill(name, timeout):
        calls.append(("kill", name, timeout))
        row["State"] = {"Running": False, "Pid": 0}

    def remove(name, timeout):
        calls.append(("remove", name, timeout))

    args = dict(
        container_name="owned",
        run_id="run",
        inspect=inspect,
        stop=stop,
        kill=kill,
        remove=remove,
        deadline=5,
        clock=lambda: 0,
    )
    return row, calls, args


@pytest.mark.parametrize(
    "failure", ["NORMAL", "APT_100", "CMAKE_1", "TIMEOUT", "OOM", "RECEIPT_COPY_FAILED"]
)
def test_exited_build_cleanup_preserves_first_failure(lifecycle, failure):
    row, calls, args = lifecycle
    row["State"]["ExitCode"] = {
        "NORMAL": 0,
        "APT_100": 100,
        "CMAKE_1": 1,
        "TIMEOUT": 137,
        "OOM": 137,
        "RECEIPT_COPY_FAILED": 0,
    }[failure]
    row["State"]["OOMKilled"] = failure == "OOM"
    result = cleanup_owned_build(**args)
    assert result["status"] == "OWNED_CONTAINER_EXIT_CONFIRMED_REMOVED"
    assert [x[0] for x in calls] == ["inspect", "remove"]
    assert {x[1] for x in calls} == {"owned"}


def test_running_container_stopped_before_remove(lifecycle):
    row, calls, args = lifecycle
    row["State"] = {"Running": True, "Pid": 123}
    cleanup_owned_build(**args)
    assert [x[0] for x in calls] == ["inspect", "stop", "inspect", "remove"]


def test_failed_stop_escalates_only_after_identity_recheck(lifecycle):
    row, calls, args = lifecycle
    row["State"] = {"Running": True, "Pid": 123}

    def failed_stop(name, timeout):
        calls.append(("stop", name, timeout))
        raise TimeoutError("fixture")

    args["stop"] = failed_stop
    cleanup_owned_build(**args)
    assert [x[0] for x in calls] == ["inspect", "stop", "inspect", "kill", "inspect", "remove"]


@pytest.mark.parametrize("field", ["name", "label", "id"])
def test_foreign_identity_or_replacement_blocks_removal(lifecycle, field):
    row, calls, args = lifecycle
    if field == "name":
        row["Name"] = "/other-user"
    elif field == "label":
        row["Config"]["Labels"]["org.adaptive-harness.phase13-build"] = "other-user"
    else:
        row["State"] = {"Running": True, "Pid": 123}

        def replaced(name, timeout):
            row["Id"] = "b" * 64
            row["State"] = {"Running": False, "Pid": 0}

        args["stop"] = replaced
    with pytest.raises(ValueError, match="OWNERSHIP"):
        cleanup_owned_build(**args)
    assert not any(x[0] == "remove" for x in calls)


def test_unconfirmed_pid_blocks_remove(lifecycle):
    row, calls, args = lifecycle
    row["State"]["Pid"] = 123
    with pytest.raises(ValueError, match="EXIT_UNCONFIRMED"):
        cleanup_owned_build(**args)
    assert not any(x[0] == "remove" for x in calls)


def test_expired_budget_cannot_dispatch(lifecycle):
    _, calls, args = lifecycle
    args["clock"] = lambda: 5
    with pytest.raises(TimeoutError):
        cleanup_owned_build(**args)
    assert not calls


def test_evidence_loop_variable_cannot_change_owned_identity(lifecycle):
    _, calls, args = lifecycle
    name = "owned"
    for name in ["after-packages.tsv", "guest-receipt.json"]:
        assert "." in name
    assert name != args["container_name"]
    cleanup_owned_build(**args)
    assert all(x[1] == "owned" for x in calls)
