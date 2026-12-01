"""Empty output folders are pruned, and a folder another program holds does not stop the run."""
from pathlib import Path

from redact_local import pipeline


def test_prunes_empty_folders_and_keeps_full_ones(tmp_path):
    (tmp_path / "empty" / "nested").mkdir(parents=True)
    (tmp_path / "full").mkdir()
    (tmp_path / "full" / "note.txt").write_text("synthetic", encoding="utf-8")

    pipeline._prune_empty_dirs(tmp_path)

    assert not (tmp_path / "empty").exists()
    assert (tmp_path / "full" / "note.txt").is_file()
    assert tmp_path.is_dir()


def test_a_held_folder_is_left_for_the_next_run(tmp_path, monkeypatch):
    held = tmp_path / "held"
    held.mkdir()
    free = tmp_path / "free"
    free.mkdir()
    real_rmdir = Path.rmdir

    def rmdir(self):
        if self.name == "held":
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        real_rmdir(self)

    monkeypatch.setattr(Path, "rmdir", rmdir)

    pipeline._prune_empty_dirs(tmp_path)  # must not raise

    assert held.is_dir()
    assert not free.exists()
