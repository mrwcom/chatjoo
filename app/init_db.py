"""Bootstrap empty PostgreSQL schema. Use Alembic migrations for later changes."""
from .db import init_schema

if __name__ == '__main__':
    init_schema()
    print('Database schema initialized.')
