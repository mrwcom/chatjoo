"""Apply versioned SQLite migrations to the configured database."""

from .database import database_path, initialize_database

if __name__ == '__main__':
    version = initialize_database()
    print(f'SQLite schema version {version} is ready at {database_path()}')
