import hmac
import os
import secrets
from datetime import datetime
from pathlib import Path

from flask import Flask, abort, flash, redirect, render_template, request, session, url_for
from mysql.connector import Error, IntegrityError
from werkzeug.security import check_password_hash

from db import one, rows, transaction

app = Flask(__name__)
app.config["DEMO_ACCOUNTS"] = os.environ.get("DEMO_ACCOUNTS") == "1"
app.secret_key = os.environ.get("SECRET_KEY")
if not app.secret_key or app.secret_key == "replace_with_random_secret":
    raise RuntimeError("Укажите собственный SECRET_KEY в .env по инструкции README.")
app.config.update(SESSION_COOKIE_SAMESITE="Lax", MAX_CONTENT_LENGTH=64 * 1024)

SURVEY = "https://docs.google.com/forms/d/e/1FAIpQLSdhZcExx6LSIXxk0ub55mSu-WIh23WYdGG9HY5EZhLDo7P8eA/viewform?usp=sf_link"
TRANSITIONS = {"new": ["in_progress"], "in_progress": ["waiting_parts", "ready"],
               "waiting_parts": ["in_progress"], "ready": []}
SELECT_REQUEST = """
SELECT r.*, s.code AS stage, s.name AS status, m.name AS model, t.name AS equipment,
       c.full_name AS client, c.phone, w.full_name AS master, f.name AS fault
FROM requests r JOIN statuses s ON s.id=r.status_id
JOIN equipment_models m ON m.id=r.model_id JOIN equipment_types t ON t.id=m.type_id
JOIN users c ON c.id=r.client_id LEFT JOIN users w ON w.id=r.master_id
JOIN fault_types f ON f.id=r.fault_type_id
"""


def scope():
    role, uid = session["role"], session["uid"]
    if role == "client":
        return "r.client_id=%s", (uid,)
    if role == "master":
        return ("(r.master_id=%s OR EXISTS (SELECT 1 FROM request_assistants a "
                "WHERE a.request_id=r.id AND a.master_id=%s))", (uid, uid))
    require("manager", "operator")
    return "1=1", ()


def require(*roles):
    if session.get("role") not in roles:
        abort(403)


def field(name, limit=4000):
    value = request.form.get(name, "").strip()
    if not value or len(value) > limit:
        abort(400, "Проверьте обязательные поля и длину текста.")
    return value


def date_field():
    try:
        return datetime.strptime(field("due", 16), "%Y-%m-%dT%H:%M")
    except ValueError:
        abort(400, "Введите дату и время срока.")


def people(cur, role):
    return rows(cur, "SELECT u.id,u.full_name,u.phone FROM users u JOIN roles p ON p.id=u.role_id "
                     "WHERE p.code=%s ORDER BY u.full_name", (role,))


def person(cur, role, key):
    value = request.form.get(key, type=int)
    if value not in {p["id"] for p in people(cur, role)}:
        abort(400, "Выберите сотрудника или клиента из списка.")
    return value


def get_card(cur, rid, lock=False):
    clause, args = scope()
    if lock:
        one(cur, "SELECT id FROM requests WHERE id=%s FOR UPDATE", (rid,))
    card = one(cur, SELECT_REQUEST + " WHERE r.id=%s AND " + clause, (rid, *args))
    if not card:
        abort(404)
    return card


def notify(cur, rid, message, recipients):
    for uid in set(recipients) - {None}:
        cur.execute("INSERT INTO notifications(request_id,recipient_id,message) VALUES(%s,%s,%s)",
                    (rid, uid, message))


@app.before_request
def protect():
    session.setdefault("csrf", secrets.token_hex(24))
    if request.endpoint not in ("static", "login") and "uid" not in session:
        return redirect(url_for("login"))
    if request.method == "POST" and not hmac.compare_digest(
            session["csrf"].encode(), request.form.get("csrf", "").encode()):
        abort(400, "Форма устарела. Обновите страницу.")


@app.errorhandler(IntegrityError)
def conflict(_):
    return render_template("error.html", message="Проверьте уникальность номера и выбранные значения."), 409


@app.errorhandler(Error)
def unavailable(_):
    return render_template("error.html", message="База недоступна. Проверьте подключение и схему."), 503


@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
def invalid(error):
    message = {403: "Действие недоступно для вашей роли.", 404: "Заявка или страница не найдена."}
    return render_template("error.html", message=message.get(error.code, error.description)), error.code


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        with transaction() as cur:
            user = one(cur, "SELECT u.*,p.code FROM users u JOIN roles p ON p.id=u.role_id "
                            "WHERE u.login=%s", (field("login", 80),))
        if user and check_password_hash(user["password_hash"], request.form.get("password", "")):
            session.clear()
            session.update(uid=user["id"], role=user["code"], name=user["full_name"])
            return redirect(url_for("registry"))
        flash("Проверьте логин и пароль.")
    return render_template("login.html")


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.get("/")
@app.get("/requests")
def registry():
    q = request.args.get("q", "").strip()
    clause, args = scope()
    pattern = "%" + q + "%"
    with transaction() as cur:
        cards = rows(cur, SELECT_REQUEST + " WHERE " + clause +
                     " AND (r.request_number LIKE %s OR m.name LIKE %s OR c.full_name LIKE %s "
                     "OR s.name LIKE %s OR r.description LIKE %s) ORDER BY r.created_at DESC,r.id DESC",
                     (*args, *([pattern] * 5)))
    return render_template("list.html", cards=cards, q=q, now=datetime.now())


@app.route("/requests/new", methods=["GET", "POST"])
def create():
    require("client", "operator")
    with transaction() as cur:
        if request.method == "POST":
            client = session["uid"] if session["role"] == "client" else person(cur, "client", "client")
            cur.execute("""INSERT INTO requests(request_number,model_id,client_id,status_id,
                        fault_type_id,description,due_at) VALUES(%s,%s,%s,
                        (SELECT id FROM statuses WHERE code='new'),%s,%s,%s)""",
                        (field("number", 40), field("model", 12), client, field("fault", 12),
                         field("description"), date_field() if session["role"] == "operator"
                         and request.form.get("due") else None))
            return redirect(url_for("detail", rid=cur.lastrowid))
        models = rows(cur, "SELECT m.id, CONCAT(t.name,' · ',m.name) AS name FROM equipment_models m "
                           "JOIN equipment_types t ON t.id=m.type_id ORDER BY t.name,m.name")
        clients = people(cur, "client") if session["role"] == "operator" else []
        return render_template("new.html", models=models, clients=clients,
                               faults=rows(cur, "SELECT * FROM fault_types ORDER BY name"))


@app.get("/requests/<int:rid>")
def detail(rid):
    with transaction() as cur:
        card = get_card(cur, rid)
        comments = rows(cur, "SELECT c.*,u.full_name FROM comments c JOIN users u ON u.id=c.author_id "
                             "WHERE request_id=%s ORDER BY c.id", (rid,))
        parts = rows(cur, "SELECT * FROM request_parts WHERE request_id=%s ORDER BY id", (rid,))
        assistants = rows(cur, "SELECT u.full_name FROM request_assistants a JOIN users u ON u.id=a.master_id "
                               "WHERE request_id=%s", (rid,))
        changes = rows(cur, "SELECT * FROM deadline_changes WHERE request_id=%s ORDER BY id", (rid,))
        return render_template("detail.html", r=card, comments=comments, parts=parts, assistants=assistants,
                               changes=changes, masters=people(cur, "master") if session["role"] in
                               ("operator","manager") else [], stages=rows(cur,"SELECT * FROM statuses"),
                               allowed=TRANSITIONS[card["stage"]], survey=SURVEY)


@app.post("/requests/<int:rid>/<action>")
def change(rid, action):
    with transaction() as cur:
        r = get_card(cur, rid, lock=True)
        if r["stage"] == "ready":
            abort(400, "Готовая заявка закрыта для изменений.")
        uid = session["uid"]
        if action == "description":
            require("client", "operator")
            cur.execute("UPDATE requests SET description=%s WHERE id=%s", (field("description"), rid))
        elif action == "assign":
            require("operator")
            master = person(cur, "master", "master")
            priority = field("priority", 10)
            if r["stage"] != "new" or priority not in ("low","normal","high"):
                abort(400, "Назначение возможно только для новой заявки.")
            due = r["due_at"] or (date_field() if request.form.get("due") else None)
            cur.execute("UPDATE requests SET master_id=%s,priority=%s,due_at=%s WHERE id=%s",
                        (master, priority, due, rid))
            notify(cur, rid, "Вы назначены на ремонт.", [master])
        elif action == "stage":
            require("operator", "master")
            if session["role"] == "master" and uid != r["master_id"]:
                abort(403)
            stage = field("stage", 20)
            if not r["master_id"] or stage not in TRANSITIONS[r["stage"]]:
                abort(400, "Переход недоступен. Проверьте этап и назначение мастера.")
            report = field("report") if stage == "ready" else r["work_report"]
            cur.execute("""UPDATE requests SET status_id=(SELECT id FROM statuses WHERE code=%s),
                        repair_started_at=IF(%s='in_progress',COALESCE(repair_started_at,NOW()),repair_started_at),
                        completed_at=IF(%s='ready',NOW(),NULL),work_report=%s WHERE id=%s""",
                        (stage,stage,stage,report,rid))
            label = one(cur,"SELECT name FROM statuses WHERE code=%s",(stage,))["name"]
            recipients = [r["client_id"],r["master_id"]] + [p["id"] for p in people(cur,"operator")]
            notify(cur,rid,"Этап ремонта — " + label,recipients)
        elif action in ("comment", "help", "part"):
            require("master")
            if action == "part":
                qty = request.form.get("quantity", type=int)
                if qty is None or not 1 <= qty <= 100000:
                    abort(400, "Количество должно быть от 1 до 100 000.")
                cur.execute("INSERT INTO request_parts(request_id,name,quantity) VALUES(%s,%s,%s)",
                            (rid,field("name",150),qty))
            else:
                body = field("body")
                if action == "help":
                    body = "Требуется помощь. " + body
                    notify(cur,rid,"Мастер запросил помощь.",[p["id"] for p in people(cur,"manager")])
                cur.execute("INSERT INTO comments(request_id,author_id,body) VALUES(%s,%s,%s)",(rid,uid,body))
        elif action == "assist":
            require("manager")
            master = person(cur,"master","master")
            if not r["master_id"] or master == r["master_id"]:
                abort(400, "Выберите помощника для назначенного основного мастера.")
            cur.execute("INSERT INTO request_assistants(request_id,master_id,assigned_by) VALUES(%s,%s,%s)",
                        (rid,master,uid))
            notify(cur,rid,"Вас привлекли к ремонту.",[master])
        elif action == "extend":
            require("manager")
            due = date_field()
            if r["due_at"] is None or due <= r["due_at"]:
                abort(400, "Новый срок должен быть позже согласованного срока.")
            agreement = field("agreement")
            cur.execute("INSERT INTO deadline_changes(request_id,manager_id,old_due_at,new_due_at,agreement_note) "
                        "VALUES(%s,%s,%s,%s,%s)",(rid,uid,r["due_at"],due,agreement))
            cur.execute("UPDATE requests SET due_at=%s WHERE id=%s",(due,rid))
            notify(cur,rid,"Согласован новый срок ремонта.",[r["client_id"],r["master_id"]])
        else:
            abort(404)
    flash("Изменения сохранены.")
    return redirect(url_for("detail", rid=rid))


@app.get("/reports")
def reports():
    require("manager","operator")
    queries = Path(__file__).with_name("sql").joinpath("reports.sql").read_text(encoding="utf-8").split(";")
    with transaction() as cur:
        totals, duration, faults = [rows(cur,sql) for sql in queries if sql.strip()]
    return render_template("reports.html", total=totals[0]["completed_count"],
                           hours=duration[0]["avg_hours"],faults=faults)


@app.get("/notifications")
def notices():
    with transaction() as cur:
        items = rows(cur, "SELECT n.*,r.request_number FROM notifications n JOIN requests r ON r.id=n.request_id "
                          "WHERE recipient_id=%s ORDER BY n.id DESC",(session["uid"],))
    return render_template("notices.html",items=items)


@app.post("/notifications/<int:nid>/read")
def read_notice(nid):
    with transaction() as cur:
        cur.execute("UPDATE notifications SET is_read=1 WHERE id=%s AND recipient_id=%s",(nid,session["uid"]))
    return redirect(url_for("notices"))

