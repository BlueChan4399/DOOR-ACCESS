"""Build a cloud-only archive from Git, or stage it against a live installation."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

OLD, BASE = "2bdb277", "7859ff3"
WEB = "access_control/desk/web.py"
COMMON = (
    "access_control/desk/notifications.py",
    "access_control/desk/templates/dashboard.html",
    "access_control/desk/templates/confirm_report.html",
    "access_control/desk/static/confirm-report.js",
    "access_control/manual_mail.py",
)
CHECK = ("access_control/state.py", "access_control/desk/policy.py",
         "access_control/desk/reports.py", "access_control/desk/service.py")
UNITS = ("deploy/door-manual-mail.service", "deploy/manual-mail-web.conf")


def digest(data):
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def git_file(revision, name):
    return subprocess.check_output(["git", "show", f"{revision}:{name}"])


def put(root, name, data):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def build(output):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name in (*COMMON, *UNITS):
            put(root, name, git_file("HEAD", name))
        shutil.copyfile(__file__, root / "manual_bundle.py")
        variants = {}
        for rev in (OLD, BASE):
            variants[rev] = {name: digest(git_file(rev, name)) for name in (*CHECK, WEB, *COMMON[:2])}
            put(root, rev + ".original", git_file(rev, WEB))
        for name in COMMON[:2]:
            put(root / "original", name, git_file(BASE, name))
        current = put(root, BASE + ".web", git_file("HEAD", WEB))
        # Apply only the PR's Web changes to the old server, keeping its own imports.
        legacy = subprocess.check_output(["git", "merge-file", "-p", root / (OLD + ".original"),
                                          root / (BASE + ".original"), current])
        put(root, OLD + ".web", legacy)
        put(root, "versions.json", json.dumps(variants).encode())
        with tarfile.open(output, "w") as archive:
            for path in root.iterdir():
                archive.add(path, arcname=path.name)


def stage(bundle, live, work):
    variants = json.loads((bundle / "versions.json").read_text())
    matches = [rev for rev, hashes in variants.items()
               if all(digest((live / name).read_bytes()) == hashes[name] for name in CHECK)]
    if len(matches) != 1:
        raise SystemExit("云端依赖版本未知或混用，未修改线上文件")
    rev = matches[0]
    print("云端依赖版本", rev)
    target = {name: (bundle / name).read_bytes() for name in COMMON}
    target[WEB] = (bundle / (rev + ".web")).read_bytes()
    for name, data in target.items():
        path = live / name
        if path.resolve() != path:
            raise SystemExit(f"不覆盖符号链接 {name}")
        if not path.exists() and name not in variants[rev]:
            continue
        allowed = {digest(data), variants[rev].get(name)}
        # Allow upgrades from the original PR and both 3fd5fe5 bundle variants.
        if name == "access_control/manual_mail.py":
            allowed.add("eef9d2d6f6e09ad46a4c4b95e407e6ef62362dc2d789f8a91b1cce88b819e9a5")
        if name == WEB:
            allowed.add("b8b94de3b66e94962c5e206334ebf40ae6ff24b3bd1700d25790e5f6f9c01b78")
            if rev == OLD:
                allowed.add("66f1a5b492b5773a8e7e3467d2d2ccaf3da8f640f9f04b370dbbd904bc100d6b")
            # The first archive installed BASE.web even on OLD.
            allowed.add(digest((bundle / (BASE + ".web")).read_bytes()))
            if rev == OLD:  # Previously distributed web-cloud-2bdb277.py hotfix.
                allowed.add("4fafba68ffbef17c2604af15505345dfcc0ccc86987a638b25fdc39cafb02fad")
        if not path.is_file() or digest(path.read_bytes()) not in allowed:
            raise SystemExit(f"文件缺失或有本地改动，未覆盖 {name}")
    work.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        probe = Path(tmp)
        shutil.copytree(live / "access_control", probe / "access_control",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for name, data in target.items():
            put(probe, name, data)
        subprocess.run([sys.executable, "-E", "-B", "-c",
                        "import access_control.cloud_admin, access_control.manual_mail, "
                        "access_control.desk.notifications"], cwd=probe, check=True)
    for name, data in target.items():
        path = live / name
        if path.exists():
            put(work / "before", name, path.read_bytes())
        if name in variants[rev]:
            source = bundle / (rev + ".original") if name == WEB else bundle / "original" / name
            original = source.read_bytes()
            put(work / "rollback", name, original)
        put(work / "ready", name, data)
    print("预检通过，待部署目录", work / "ready")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "build":
        build(sys.argv[2])
    elif len(sys.argv) == 4 and sys.argv[1] == "stage":
        stage(Path(__file__).resolve().parent, Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve())
    else:
        raise SystemExit("build FILE.tar | stage LIVE_DIR NEW_WORK_DIR")
