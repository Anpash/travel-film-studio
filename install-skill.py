"""Install the included Codex skill for the current user, without touching other skills."""
from datetime import datetime
import os
from pathlib import Path
import shutil
import tempfile

NAME = "pashkevich-travel-film"


def files(root):
    return {f.relative_to(root): f.read_bytes() for f in root.rglob("*")
            if f.is_file() and "__pycache__" not in f.parts and f.name != ".DS_Store"}


def install():
    source = Path(__file__).resolve().parent / "skills" / NAME
    if not (source / "SKILL.md").is_file():
        raise FileNotFoundError("Распакуйте комплект целиком.")
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    dest = home / "skills" / NAME
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_symlink() or (dest.exists() and not dest.is_dir()):
        raise ValueError(f"Проверьте путь {dest}")
    if dest.exists() and files(source) == files(dest):
        print(f"Навык уже установлен в {dest}")
        return
    with tempfile.TemporaryDirectory(dir=home) as tmp:
        stage = Path(tmp) / NAME
        shutil.copytree(source, stage, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
        if files(stage) != files(source):
            raise OSError("Не все файлы скопированы.")
        backup = None
        if dest.exists():
            backup = home / "skill-backups" / (NAME + datetime.now().strftime("-%Y%m%d-%H%M%S-%f"))
            backup.parent.mkdir(exist_ok=True)
            dest.rename(backup)
            print(f"Предыдущая копия сохранена в {backup}")
        try:
            stage.rename(dest)
        except OSError:
            if backup and not dest.exists():
                backup.rename(dest)
            raise
    print(f"Навык установлен в {dest}. Перезапустите Codex.")


if __name__ == "__main__":
    install()
