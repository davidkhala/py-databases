import datetime as dt
import unittest

from davidkhala.data.base.oracle.dba import DBA
from davidkhala.data.base.oracle.sqlplus import (
    SqlPlusRunner,
    _eval_sql_literal,
    _split_csv_values,
    split_sqlplus_statements,
    strip_block_comments,
)
from davidkhala.data.base.oracle.testcontainers import Container
from davidkhala.data.base.sql import SQL


class SqlPlusParserTestCase(unittest.TestCase):
    def test_strip_block_comments_preserves_strings(self):
        sql = "/* header */ SELECT '/* keep me */' FROM DUAL /* trailing */"
        cleaned = strip_block_comments(sql)
        self.assertNotIn("header", cleaned)
        self.assertNotIn("trailing", cleaned)
        self.assertIn("'/* keep me */'", cleaned)

    def test_split_statements_connect_exec_plsql_and_update_set(self):
        script = """
        SPOOL test.log
        SET DEFINE OFF;
        CONNECT / AS SYSDBA;
        ALTER SESSION SET CONTAINER=FREEPDB1;

        CREATE OR REPLACE PROCEDURE demo_proc IS
        BEGIN
          NULL;
        END;
        /

        CONNECT APP_USER@FREEPDB1;
        UPDATE demo_tbl
        SET name = 'line1;
        line2'
        WHERE id = 1;

        EXEC demo_proc();
        SPOOL OFF
        """
        items = split_sqlplus_statements(script)
        self.assertEqual(items[0], ("CONNECT", "SYS"))
        self.assertEqual(items[1][0], "SQL")
        self.assertIn("CREATE OR REPLACE PROCEDURE demo_proc", items[1][1])
        self.assertEqual(items[2], ("CONNECT", "APP_USER"))
        self.assertEqual(items[3][0], "SQL")
        self.assertIn("SET name = 'line1;\n        line2'", items[3][1])
        self.assertEqual(items[4], ("SQL", "BEGIN demo_proc(); END;"))

    def test_csv_and_literal_eval(self):
        vals = _split_csv_values(
            "10, 'it''s, fine', NULL, SYSDATE, TO_DATE('12/31/2026 10:20:30', 'MM/DD/YYYY HH24:MI:SS')"
        )
        self.assertEqual(len(vals), 5)
        self.assertEqual(_eval_sql_literal(vals[0]), (True, 10))
        self.assertEqual(_eval_sql_literal(vals[1]), (True, "it's, fine"))
        self.assertEqual(_eval_sql_literal(vals[2]), (True, None))
        ok_sysdate, v_sysdate = _eval_sql_literal(vals[3])
        self.assertTrue(ok_sysdate)
        self.assertIsInstance(v_sysdate, dt.datetime)
        self.assertEqual(
            _eval_sql_literal(vals[4]),
            (True, dt.datetime(2026, 12, 31, 10, 20, 30)),
        )


class OracleTestCase(unittest.TestCase):
    container: Container

    @classmethod
    def setUpClass(cls):
        # Disable Ryuk for Podman compatibility; tearDownClass still stops the container.
        cls.container = Container(keep_alive=True)
        cls.container.start()

    @classmethod
    def tearDownClass(cls):
        cls.container.stop()

    def test_connect(self):
        with self.container.client(user="SYS") as db:
            rows = db.query("SELECT 1 FROM DUAL")
            self.assertEqual(rows, [(1,)])

    def test_execute_and_query(self):
        with self.container.client(user="SYS") as db:
            db.execute("CREATE TABLE T_EXEC (ID NUMBER, NAME VARCHAR2(20))")
            db.execute("INSERT INTO T_EXEC VALUES (1, 'a')")
            db.execute("INSERT INTO T_EXEC VALUES (:id, :name)", {"id": 2, "name": "b"})
            db.execute("INSERT INTO T_EXEC VALUES (:1, :2)", (3, "c"))
            db.commit()
            self.assertEqual(db.query("SELECT ID FROM T_EXEC ORDER BY ID"), [(1,), (2,), (3,)])
            self.assertEqual(db.query("SELECT NAME FROM T_EXEC WHERE ID = :id", {"id": 2}), [("b",)])
            db.execute("DROP TABLE T_EXEC")

    def test_sqlalchemy_sql(self):
        with SQL(self.container.get_connection_url()) as sql:
            rows = sql.query("SELECT 1 FROM DUAL").fetchall()
            self.assertEqual(rows, [(1,)])

    def test_dba(self):
        with self.container.client(user="SYS") as db:
            dba = DBA(db)
            self.assertTrue(dba.datafile_dir.startswith("/"))
            self.assertIn("SYSTEM", dba.tablespaces)
            self.assertIn("SYS", dba.users)

    def test_validate_schema(self):
        owner, pwd = "VALIDATE_USER", "ValidatePwd123!"
        with self.container.client(user="SYS") as sys_db:
            sys_db.execute(f'CREATE USER {owner} IDENTIFIED BY "{pwd}" QUOTA UNLIMITED ON USERS')
            sys_db.execute(f"GRANT CONNECT, RESOURCE TO {owner}")
            try:
                with self.container.client(user=owner, password=pwd) as db:
                    db.execute("CREATE TABLE ITEMS (ID NUMBER, NAME VARCHAR2(20))")
                    db.execute(
                        "CREATE PROCEDURE GET_NAME(p_id NUMBER, p_name OUT VARCHAR2) IS "
                        "BEGIN SELECT NAME INTO p_name FROM ITEMS WHERE ID = p_id; END;"
                    )
                dba = DBA(sys_db)
                self.assertEqual(dba.validate_schema(owner), [])

                # Dropping the column the procedure depends on makes it uncompilable.
                with self.container.client(user=owner, password=pwd) as db:
                    db.execute("ALTER TABLE ITEMS DROP COLUMN NAME")
                errors = dba.validate_schema(owner)
                self.assertTrue(errors)
                for err_owner, name, obj_type, text in errors:
                    self.assertEqual((err_owner, name, obj_type), (owner, "GET_NAME", "PROCEDURE"))
                self.assertTrue(any("ORA-00904" in text for *_, text in errors), errors)

                # Restoring the column lets a recompile make the procedure valid again.
                with self.container.client(user=owner, password=pwd) as db:
                    db.execute("ALTER TABLE ITEMS ADD (NAME VARCHAR2(20))")
                self.assertEqual(dba.validate_schema(owner), [])
            finally:
                sys_db.execute(f"DROP USER {owner} CASCADE")

    def test_sqlplus_runner(self):
        script = """
        CONNECT / AS SYSDBA;
        CREATE USER DEMO_USER IDENTIFIED BY "DemoPwd123!" DEFAULT TABLESPACE USERS QUOTA UNLIMITED ON USERS;
        GRANT CONNECT, RESOURCE TO DEMO_USER;

        CONNECT DEMO_USER@FREEPDB1;
        CREATE TABLE DEMO_ITEMS (
            ID NUMBER PRIMARY KEY,
            NAME VARCHAR2(50 CHAR),
            CREATED_AT DATE
        );

        CREATE OR REPLACE PROCEDURE ADD_ITEM(p_id NUMBER, p_name VARCHAR2) IS
        BEGIN
            INSERT INTO DEMO_ITEMS (ID, NAME, CREATED_AT) VALUES (p_id, p_name, SYSDATE);
        END;
        /

        INSERT INTO DEMO_ITEMS (ID, NAME, CREATED_AT) VALUES (1, 'alpha', TO_DATE('2026-12-31', 'YYYY-MM-DD'));
        INSERT INTO DEMO_ITEMS (ID, NAME, CREATED_AT) VALUES (2, 'beta', SYSDATE);
        EXEC ADD_ITEM(3, 'gamma');
        COMMIT;
        """
        with SqlPlusRunner(
            host=self.container.host,
            port=self.container.exposed_port,
            service=self.container.service,
            sys_password=self.container.oracle_password,
            user_passwords={"DEMO_USER": "DemoPwd123!"},
        ) as runner:
            res = runner.execute_text(script, name="demo.sql")
            self.assertEqual(res.batched_rows, 2)
            self.assertGreaterEqual(res.statements, 5)

        with self.container.client(user="DEMO_USER", password="DemoPwd123!") as demo_db:
            rows = demo_db.query("SELECT COUNT(*) FROM DEMO_ITEMS")
            self.assertEqual(rows, [(3,)])

        with self.container.client(user="SYS") as sys_db:
            dba = DBA(sys_db)
            self.assertIn("DEMO_ITEMS", dba.tables("DEMO_USER"))
            self.assertEqual(dba.invalid_objects(["DEMO_USER"]), [])


if __name__ == "__main__":
    unittest.main()
