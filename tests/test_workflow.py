"""Exercise the application on a disposable MySQL schema."""
import os
import secrets
import unittest
from pathlib import Path
from uuid import uuid4

import mysql.connector
from dotenv import load_dotenv

from prepare_import import demo, prepare

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")


class RepairWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        schema = "repair_test_" + uuid4().hex
        cls.admin = mysql.connector.connect(
            host=os.environ["DB_HOST"], port=int(os.environ["DB_PORT"]),
            user=os.environ.get("TEST_DB_USER", "root"),
            password=os.environ.get("TEST_DB_PASSWORD") or os.environ["MYSQL_ROOT_PASSWORD"])
        cls.addClassCleanup(cls.admin.close)
        with cls.admin.cursor() as c:
            c.execute(f"CREATE DATABASE `{schema}` CHARACTER SET utf8mb4")
        def remove_test_schema():
            with cls.admin.cursor() as c:
                c.execute(f"DROP DATABASE `{schema}`")
        cls.addClassCleanup(remove_test_schema)
        os.environ.update(MYSQL_DATABASE=schema, MYSQL_USER=os.environ.get("TEST_DB_USER","root"),
                          MYSQL_PASSWORD=os.environ.get("TEST_DB_PASSWORD") or os.environ["MYSQL_ROOT_PASSWORD"])
        os.environ.setdefault("SECRET_KEY", secrets.token_hex(32))
        from app import app
        cls.app = app
        cls.app.testing = True
        cls.password = secrets.token_urlsafe(16)
        with cls.admin.cursor() as c:
            for name in ("schema","module3"):
                sql = (ROOT / "sql" / (name + ".sql")).read_text(encoding="utf-8")
                for statement in sql.replace("USE repair_db;", f"USE `{schema}`;").split(";"):
                    if statement.strip():
                        c.execute(statement)
            users, requests, comments = demo(cls.password)
            users.append(dict(users[0], userID=6, login="second"))
            for statement in prepare(users,requests,comments):
                c.execute(statement)
        cls.admin.commit()

    def setUp(self):
        self.client = self.app.test_client()

    def post(self, path, status=302, **values):
        with self.client.session_transaction() as session:
            values["csrf"] = session["csrf"]
        response = self.client.post(path, data=values)
        self.assertEqual(response.status_code, status, path)
        return response

    def login(self, name):
        self.client.get("/login")
        self.post("/login", login=name, password=self.password)
        self.assertEqual(self.client.get("/requests").status_code, 200)

    def test_guest_and_invalid_credentials(self):
        self.assertEqual(self.client.get("/requests").status_code, 302)
        self.client.get("/login")
        self.post("/login", 200, login="missing", password="wrong")
        self.assertEqual(self.client.get("/reports").status_code, 302)

    def test_repair_from_intake_to_feedback(self):
        self.login("operator")
        form = dict(number="DEMO-101", client="1", model="1", fault="1",
                    description="Не включается", due="2030-01-01T10:00")
        path = self.post("/requests/new", **form).location
        self.post("/requests/new", 409, **form)
        self.post(path+"/assign", 400, master="1", priority="high")
        self.post(path+"/assign", master="3", priority="high")
        self.login("second")
        self.assertEqual(self.client.get(path).status_code,404)
        self.login("client")
        self.post(path+"/description",description="Гаснет экран")
        self.post(path+"/assist",403,master="4")
        self.login("master")
        self.post(path+"/stage",stage="in_progress")
        self.post(path+"/help",body="Нужна консультация")
        self.post(path+"/part",400,name="Кнопка",quantity="0")
        self.post(path+"/part",name="Кнопка",quantity="1")
        self.login("manager")
        self.assertIn("запросил помощь",self.client.get("/notifications").get_data(as_text=True))
        self.post(path+"/assist",master="4")
        self.post(path+"/extend",400,due="2030-01-02T10:00",agreement="")
        self.post(path+"/extend",due="2030-01-02T10:00",agreement="Клиент подтвердил по телефону")
        self.login("helper")
        self.post(path+"/comment",body="Проверил питание")
        self.post(path+"/stage",403,stage="ready",report="Готово")
        self.login("master")
        self.post(path+"/stage",stage="waiting_parts")
        self.post(path+"/stage",stage="in_progress")
        self.post(path+"/stage",400,stage="ready",report="")
        self.post(path+"/stage",stage="ready",report="Заменил кнопку, 45 минут")
        self.assertIn("Открыть анкету",self.client.get(path).get_data(as_text=True))
        self.post(path+"/comment",400,body="Заявка закрыта")
        self.login("client")
        self.assertIn("Готова к выдаче",self.client.get("/notifications").get_data(as_text=True))
        self.assertEqual(self.client.get("/reports").status_code,403)
        self.assertIn("DEMO-101",self.client.get("/requests?q=DEMO-101").get_data(as_text=True))
        self.assertIn("Заявки не найдены",self.client.get("/requests?q=absent").get_data(as_text=True))
        self.login("operator")
        self.assertEqual(self.client.get("/reports").status_code,200)
        self.assertEqual(self.client.get("/requests/new").status_code, 200)
        from db import one, transaction
        with transaction() as cursor:
            notice = one(cursor, "SELECT id FROM notifications WHERE recipient_id=2 LIMIT 1")
        self.post(f"/notifications/{notice['id']}/read")
        with transaction() as cursor:
            saved = one(cursor, "SELECT is_read FROM notifications WHERE id=%s", (notice["id"],))
        self.assertEqual(saved["is_read"], 1)
        self.assertEqual(self.client.post("/logout").status_code, 400)
        self.post("/logout")
        self.assertEqual(self.client.get("/requests").status_code, 302)

