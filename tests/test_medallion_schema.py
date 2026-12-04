import unittest
from unittest.mock import MagicMock

from weather_platform.medallion.schema import (
    SCHEMAS,
    create_medallion_schema,
    schema_statements,
)


class MedallionSchemaTests(unittest.TestCase):
    def test_schemas_are_created_before_tables(self):
        statements = schema_statements()
        for index, name in enumerate(SCHEMAS):
            self.assertEqual(
                statements[index],
                f"CREATE SCHEMA IF NOT EXISTS {name};",
            )

    def test_every_statement_is_idempotent(self):
        for statement in schema_statements():
            text = " ".join(statement.split()).upper()
            self.assertTrue(
                "IF NOT EXISTS" in text or "ON CONFLICT" in text,
                statement,
            )

    def test_bronze_is_created_before_silver_references_it(self):
        statements = [" ".join(s.split()) for s in schema_statements()]
        bronze = next(
            i for i, s in enumerate(statements)
            if "bronze.weather_raw (" in s and "CREATE TABLE" in s
        )
        silver = next(
            i for i, s in enumerate(statements)
            if "silver.weather (" in s and "CREATE TABLE" in s
        )
        self.assertLess(bronze, silver)

    def test_create_commits_once(self):
        conn = MagicMock()
        create_medallion_schema(conn)
        cursor = conn.cursor.return_value.__enter__.return_value
        self.assertEqual(
            cursor.execute.call_count,
            len(schema_statements()),
        )
        conn.commit.assert_called_once()
        conn.rollback.assert_not_called()

    def test_create_rolls_back_on_error(self):
        conn = MagicMock()
        cursor = conn.cursor.return_value.__enter__.return_value
        cursor.execute.side_effect = RuntimeError("boom")
        with self.assertRaises(RuntimeError):
            create_medallion_schema(conn)
        conn.rollback.assert_called_once()
        conn.commit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
