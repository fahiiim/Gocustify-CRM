"""Update EC2 application code without checking out runtime media or secrets."""
import argparse
from pathlib import Path, PurePosixPath
import subprocess
import tarfile
import tempfile


def protected(name):
    path = PurePosixPath(name)
    if path.parts[:2] in (("Mabdel Backend", "uploads"), ("Mabdel Backend", "private_uploads")):
        return True
    return path.name != ".env.example" and (
        path.name == ".env" or path.name.startswith(".env.") or path.name.endswith(".env"))


def git(root, *args, **kwargs):
    return subprocess.run(["git", "-C", str(root), *args], check=True, **kwargs)


def destination(root, name):
    path = root / name
    if not path.resolve().is_relative_to(root):
        raise RuntimeError("Refusing to update a source path outside the checkout.")
    return path


def sync_checkout(directory, revision, branch):
    if not hasattr(tarfile, "data_filter"):
        raise RuntimeError("Upgrade the EC2 host's Python to a version with safe tar extraction (Python 3.12 recommended).")
    root = Path(directory).resolve(strict=True)
    actual = Path(git(root, "rev-parse", "--show-toplevel", capture_output=True, text=True).stdout.strip()).resolve()
    if root != actual or root == Path(root.anchor):
        raise RuntimeError("Use the exact application checkout directory.")
    git(root, "check-ref-format", "--branch", branch, stdout=subprocess.DEVNULL)
    commit = git(root, "rev-parse", "--verify", f"{revision}^{{commit}}", capture_output=True, text=True).stdout.strip()
    old = set(git(root, "ls-files", "-z", capture_output=True).stdout.decode("utf-8").split("\0")) - {""}
    new = set(git(root, "ls-tree", "-rz", "--name-only", commit, capture_output=True).stdout.decode("utf-8").split("\0")) - {""}
    # Only old source files can be removed. Never traverse a runtime directory.
    obsolete = sorted((name for name in old - new if not protected(name)), key=lambda name: name.count("/"), reverse=True)
    with tempfile.TemporaryFile() as archive_file:
        git(root, "archive", "--format=tar", commit, stdout=archive_file)
        archive_file.seek(0)
        with tarfile.open(fileobj=archive_file) as archive:
            members = [member for member in archive.getmembers() if not protected(member.name)]
            # Validate every destination before modifying the source checkout.
            for member in members:
                destination(root, member.name)
                tarfile.data_filter(member, str(root))
            for name in obsolete:
                path = destination(root, name)
                if path.is_file() or path.is_symlink():
                    path.unlink()
                    parent = path.parent
                    while parent != root:
                        try:
                            parent.rmdir()
                        except OSError:
                            break
                        parent = parent.parent
            archive.extractall(root, members=members, filter="data")
    # Index/HEAD only: unlike a hard reset, this does not restore tracked uploads.
    git(root, "symbolic-ref", "HEAD", f"refs/heads/{branch}")
    git(root, "reset", "--mixed", "--no-refresh", commit, stdout=subprocess.DEVNULL)
    git(root, "clean", "-fd", "-e", "uploads", "-e", "private_uploads", "-e", "*.env*")
    print(f"Application code synchronized at {commit[:12]}; runtime media and secrets preserved.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("revision")
    parser.add_argument("--branch", default="main")
    args = parser.parse_args()
    sync_checkout(args.directory, args.revision, args.branch)
