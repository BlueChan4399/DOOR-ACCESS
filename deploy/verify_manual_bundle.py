"""Run from a full Git checkout with project dependencies, never on the live tree."""
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from manual_bundle import BASE, OLD, WEB, build, stage


def verify(root):
    package = root / "test.tar"
    build(package)
    bundle = root / "bundle"
    with tarfile.open(package) as archive:
        archive.extractall(bundle, filter="data")
    for rev in (OLD, BASE):
        live = root / rev
        subprocess.run(["git", "archive", "-o", str(root / "base.tar"), rev,
                        "access_control", "config", "sync"], check=True)
        with tarfile.open(root / "base.tar") as archive:
            archive.extractall(live, filter="data")
        original = (live / WEB).read_bytes()
        fresh = root / ("fresh-" + rev)
        stage(bundle, live, fresh)
        if rev == OLD:
            # Reproduce the failed installation of the first archive.
            shutil.copytree(bundle / "access_control", live / "access_control", dirs_exist_ok=True)
            shutil.copyfile(bundle / (BASE + ".web"), live / WEB)
            repair = root / "repair"
            stage(bundle, live, repair)
            assert (repair / "rollback" / WEB).read_bytes() == original
            assert (repair / "ready" / WEB).read_bytes() == (fresh / "ready" / WEB).read_bytes()
            shutil.copytree(repair / "rollback", live, dirs_exist_ok=True)
            subprocess.run([sys.executable, "-B", "-c", "import access_control.cloud_admin"],
                           cwd=live, check=True)
        shutil.copytree(fresh / "ready", live, dirs_exist_ok=True)
        (live / "tests").mkdir()
        shutil.copyfile("tests/test_cloud_admin.py", live / "tests/test_cloud_admin.py")
        subprocess.run([sys.executable, "-X", "utf8", "-m", "unittest", "discover", "-s", "tests"],
                       cwd=live, check=True)
        for name in (WEB, "access_control/state.py"):
            path = live / name
            saved = path.read_bytes()
            path.write_bytes(saved + b"# local change")
            try:
                stage(bundle, live, root / "unexpected")
            except SystemExit as exc:
                print("Expected rejection:", exc)
            else:
                raise AssertionError(name)
            assert path.read_bytes() == saved + b"# local change"
            path.write_bytes(saved)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        verify(Path(tmp))
