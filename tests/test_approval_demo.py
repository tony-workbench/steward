"""The approval story (`demo --approval`): every scene's checks pass, through the
real pipeline and the real API, with no account and no key."""

from __future__ import annotations


from steward.lab import approvaldemo
from steward.__main__ import main


def test_the_four_scenes_pass_their_checks(tmp_path):
    out = tmp_path / "approval-demo"
    result = approvaldemo.run(out)
    failed = [name for name, ok in result["checks"] if not ok]
    assert failed == [] and len(result["checks"]) >= 12
    report = (out / "approval-demo.md").read_text()
    for heading in ("## 1. A generic popup, and Steward's approval slip", "## 2. A fake recruiter is stopped",
                    "## 3. Approve the conversation once", "## 4. Revoke"):
        assert heading in report
    assert "Allow this app to read, send and delete your email" in report and "With:" in report


def test_the_command_refuses_to_wipe_another_folder(tmp_path):
    (tmp_path / "keep").mkdir()
    try:
        approvaldemo.run(tmp_path / "keep")
    except SystemExit as exc:
        assert "refusing to wipe" in str(exc)
    else:
        raise AssertionError("it wiped a folder that is not an approval-demo folder")


def test_demo_approval_from_the_command_line(tmp_path, capsys):
    assert main(["demo", "--approval", "--out", str(tmp_path / "approval-demo")]) == 0
    assert "13 of 13 checks passed." in capsys.readouterr().out
