import argparse
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from .metrics import read_database


def copy_database(source: Path, destination: Path):
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=".hireflow-backup-", dir=destination.parent)
    os.close(descriptor)
    temporary = Path(name)
    try:
        with read_database(source) as original, closing(sqlite3.connect(temporary)) as copy:
            if original.execute("SELECT COUNT(*) FROM publication").fetchone()[0] != 1:
                raise ValueError("Expected one published version.")
            original.backup(copy)
            if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("Backup integrity check failed.")
            if copy.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Backup has broken references.")
        os.link(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description="Копирование проверенной базы HireFlow.")
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        copy_database(args.source, args.destination)
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"Копирование не завершилось ({type(error).__name__}).\n")
    print(f"Копия проверена: {args.destination}")


if __name__ == "__main__":
    main()
