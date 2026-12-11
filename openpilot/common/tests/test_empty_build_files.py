import os
import tempfile

from openpilot.common.empty_build_files import remove_empty_build_files
from openpilot.common.test import OpenpilotTestCase


def write(path: str, size: int) -> str:
  os.makedirs(os.path.dirname(path), exist_ok=True)
  with open(path, "wb") as f:
    f.write(b"\0" * size)
  return path


class TestEmptyBuildFiles(OpenpilotTestCase):
  def test_removes_only_empty_objects_and_cache_entries(self):
    with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as cache:
      kept = [
        write(os.path.join(source, "selfdrive", "full.o"), 8),
        write(os.path.join(source, "selfdrive", "__init__.py"), 0),  # empty, but not something a build made
        write(os.path.join(source, ".git", "objects", "empty.o"), 0),  # not the build's folder
        write(os.path.join(source, ".venv", "lib", "empty.so"), 0),
        write(os.path.join(cache, "ab", "full"), 8),
      ]
      removed = [
        write(os.path.join(source, "selfdrive", "empty.o"), 0),
        write(os.path.join(source, "common", "empty.os"), 0),
        write(os.path.join(source, "common", "libempty.a"), 0),
        write(os.path.join(source, "empty.so"), 0),
        write(os.path.join(cache, "cd", "empty"), 0),
      ]
      assert remove_empty_build_files(source, cache) == len(removed)
      assert all(os.path.exists(path) for path in kept)
      assert not any(os.path.exists(path) for path in removed)
      assert remove_empty_build_files(source, cache) == 0

  def test_no_cache_folder_yet(self):
    with tempfile.TemporaryDirectory() as source:
      write(os.path.join(source, "empty.o"), 0)
      assert remove_empty_build_files(source, os.path.join(source, "no_cache_here")) == 1
