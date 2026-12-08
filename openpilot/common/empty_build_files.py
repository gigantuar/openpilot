import os

OBJECT_SUFFIXES = (".o", ".os", ".a", ".so")
SKIPPED_FOLDERS = frozenset({".git", ".venv", "node_modules", "__pycache__"})


def _remove_if_empty(path: str) -> bool:
  try:
    if os.path.getsize(path) == 0:
      os.unlink(path)
      return True
  except OSError:
    pass
  return False


def remove_empty_build_files(source_root: str, cache_dir: str) -> int:
  """
  Removes empty object files from the source tree and empty entries from the build cache. Returns how many.

  If power is lost during or just after a build, a file written last can be left empty on disk although the build
  recorded it as done. The next build then links the empty object, or restores it from the cache, and fails the same
  way every time. A compiler never writes an empty object or library, so an empty one is always such a leftover. Once it
  is removed, the next build makes it again.
  """
  removed = 0
  for folder, subfolders, files in os.walk(source_root):
    subfolders[:] = [name for name in subfolders if name not in SKIPPED_FOLDERS]
    removed += sum(_remove_if_empty(os.path.join(folder, name)) for name in files if name.endswith(OBJECT_SUFFIXES))
  for folder, _, files in os.walk(cache_dir):
    removed += sum(_remove_if_empty(os.path.join(folder, name)) for name in files)
  return removed
