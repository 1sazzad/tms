import os
import subprocess
import sys
from pathlib import Path

from sqlalchemy import create_engine, inspect, text


def test_migration_reversibility(tmp_path: Path):
    database_path = tmp_path / "migration_test.db"
    database_url = f"sqlite:///{database_path.as_posix()}"

    project_root = Path(__file__).resolve().parents[1]

    env = os.environ.copy()
    env["DATABASE_URL"] = database_url

    def run_alembic(*args: str) -> str:
        result = subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=project_root,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

        assert result.returncode == 0, result.stderr
        return result.stdout

    engine = create_engine(database_url)

    expected_tables = {
        "customers",
        "conversations",
        "messages",
        "calls",
        "alembic_version",
    }

    try:
        # Apply initial migration
        run_alembic("upgrade", "head")

        assert set(
            inspect(engine).get_table_names()
        ) == expected_tables

        assert "(head)" in run_alembic("current")

        # Verify schema consistency
        run_alembic("check")

        # Reverse migration
        run_alembic("downgrade", "base")

        assert set(
            inspect(engine).get_table_names()
        ) == {"alembic_version"}

        with engine.connect() as connection:
            revision_count = connection.execute(
                text("SELECT COUNT(*) FROM alembic_version")
            ).scalar_one()

            assert revision_count == 0

        # Reapply migration
        run_alembic("upgrade", "head")

        assert set(
            inspect(engine).get_table_names()
        ) == expected_tables

        assert "(head)" in run_alembic("current")

        run_alembic("check")

    finally:
        engine.dispose()