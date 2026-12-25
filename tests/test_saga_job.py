import pytest

from chembook3d.parsers.saga_job import parse

HEADER = "Starting job 123 on test-node on Saga at Wed Nov 25 21:44:19 CET 2026\r\n"


@pytest.mark.parametrize(
    ("footer", "state"),
    [
        ("JobState=RUNNING\nWarning: no checkpoint", "started"),
        (
            "*** JOB 123 ON test-node CANCELLED AT 12:01 DUE TO TIME LIMIT ***\n"
            "Job was cancelled.\nJob 123 completed at noon",
            "timed_out",
        ),
        ("*** JOB 456 ON test-node CANCELLED AT noon ***", "started"),
        ("Job 123 completed at noon", "ended"),
        # D337: neither the person's cancellation; and out of memory is an end of its own,
        # unless the wrapper goes on to say how the job ended
        ("*** JOB 123 ON c1-7 CANCELLED AT noon DUE TO NODE FAILURE, SEE LOG ***\n"
         "Job was cancelled.\nJob 123 completed at noon", "node_failure"),
        ("slurmstepd: error: Detected 1 oom_kill event in StepId=123.batch.", "out_of_memory"),
        ("slurmstepd: error: Detected 1 oom_kill event in StepId=123.0.\nJob exited normally.",
         "completed"),
        # started again by Slurm under the same ID: its last start counts
        ("*** JOB 123 ON c1-7 CANCELLED AT noon DUE TO NODE FAILURE ***\n" + HEADER, "started"),
        ("*** JOB 123 ON c1-7 CANCELLED AT noon DUE TO NODE FAILURE ***\n" + HEADER
         + "Job exited normally.", "completed"),
        ("Job exited normally.\n" + HEADER.replace("123", "456"), "unknown"),
        ("Job exited normally.\nJob 123 completed at noon", "completed"),
    ],
)  # fmt: skip
def test_status_uses_the_matching_attempt_and_preserves_specific_outcomes(footer, state):
    assert parse(HEADER + footer, "123", "/work/model.log").state == state


def test_copy_failure_or_unrelated_scratch_is_not_accepted():
    log = HEADER + (
        "JobName: model\nWork space: /work/456-model\n"
        "Copying './model.out' to submission folder...\n"
        " File './model.out' could not be copied back home!\nJob exited normally.\n"
    )
    report = parse(log, "123", "/work/model.log")
    assert report.run_directory is None and not report.copy_announced
    # a copy announced before the job's last start is not this start's (D337)
    copied = log.replace(" File './model.out' could not be copied back home!\n", "")
    assert parse(copied, "123", "/work/model.log").copy_announced
    assert not parse(copied + HEADER, "123", "/work/model.log").copy_announced
