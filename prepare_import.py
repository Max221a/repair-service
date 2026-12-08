"""Build a local Workbench import script from the V1 CSV files or demo fixtures."""
import argparse
import csv
from getpass import getpass
from pathlib import Path

from werkzeug.security import generate_password_hash

ROLES = {"Заказчик": "client", "Мастер": "master", "Менеджер": "manager", "Оператор": "operator"}


def literal(value):
    """Hex literals preserve UTF-8 and are independent of SQL quoting modes."""
    if value is None or value.lower() == "null" or value == "":
        return "NULL"
    return "CONVERT(X'" + value.encode("utf-8").hex() + "' USING utf8mb4)"


def read_csv(folder, kind):
    files = list(folder.rglob("inputData" + kind + ".csv"))
    if len(files) != 1:
        raise ValueError(f"Ожидался один файл inputData{kind}.csv")
    with files[0].open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream, delimiter=";"))


def prepare(users, requests, comments):
    sql = []
    for u in users:
        sql.append("INSERT INTO users(id,full_name,phone,login,password_hash,role_id) VALUES("
                   + ",".join([str(int(u["userID"])), literal(u["fio"]), literal(u["phone"]),
                               literal(u["login"]), literal(generate_password_hash(u["password"]))])
                   + ",(SELECT id FROM roles WHERE code=" + literal(ROLES[u["type"]]) + "));")
    for r in requests:
        equipment, model = literal(r["homeTechType"]), literal(r["homeTechModel"])
        type_id = f"(SELECT id FROM equipment_types WHERE name={equipment})"
        model_id = f"(SELECT id FROM equipment_models WHERE type_id={type_id} AND name={model})"
        sql.extend([f"INSERT INTO equipment_types(name) SELECT {equipment} WHERE NOT EXISTS "
                    f"(SELECT 1 FROM equipment_types WHERE name={equipment});",
                    f"INSERT INTO equipment_models(type_id,name) SELECT {type_id},{model} WHERE "
                    f"NOT EXISTS (SELECT 1 FROM equipment_models WHERE type_id={type_id} AND name={model});"])
        rid = int(r["requestID"])
        values = [str(rid), literal(r["requestID"]), literal(r["startDate"]), model_id,
                  literal(r["clientID"]), literal(r["masterID"]),
                  "(SELECT id FROM statuses WHERE name=" + literal(r["requestStatus"]) + ")",
                  "(SELECT id FROM fault_types WHERE name='Другое')", literal(r["problemDescryption"]),
                  literal(r["completionDate"])]
        sql.append("INSERT INTO requests(id,request_number,created_at,model_id,client_id,master_id,"
                   "status_id,fault_type_id,description,completed_at) VALUES(" + ",".join(values) + ");")
        if literal(r["repairParts"]) != "NULL":
            sql.append(f"INSERT INTO request_parts(request_id,name,quantity) VALUES({rid},"
                       + literal(r["repairParts"]) + ",1);")
    for c in comments:
        sql.append("INSERT INTO comments(id,body,author_id,request_id) VALUES("
                   + ",".join([str(int(c["commentID"])), literal(c["message"]),
                               str(int(c["masterID"])), str(int(c["requestID"]))]) + ");")
    return sql


def demo(password):
    users = []
    for uid, (login, role) in enumerate([("client","Заказчик"),("operator","Оператор"),
                                         ("master","Мастер"),("helper","Мастер"),("manager","Менеджер")],1):
        users.append(dict(userID=uid, fio=f"{role} {uid}", phone="0000000000",
                          login=login, password=password, type=role))
    return users, [], []


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--source", type=Path)
    source.add_argument("--demo", action="store_true")
    args = parser.parse_args()
    if args.demo:
        password = getpass("Задайте локальный пароль для демонстрационных ролей (от 8 символов): ")
        if len(password) < 8:
            parser.error("Пароль слишком короткий.")
        data = demo(password)
    else:
        data = [read_csv(args.source, kind) for kind in ("Users","Requests","Comments")]
    statements = prepare(*data)
    dest = Path(__file__).parent / "private/import.sql"
    dest.parent.mkdir(exist_ok=True)
    dest.write_text("USE repair_db;\nDROP PROCEDURE IF EXISTS import_v1;\nDELIMITER $$\n"
                    "CREATE PROCEDURE import_v1()\nBEGIN\n"
                    "  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;\n"
                    "  START TRANSACTION;\n" + "\n".join(statements)
                    + "\n  COMMIT;\nEND$$\nDELIMITER ;\nCALL import_v1();\nDROP PROCEDURE import_v1;\n",
                    encoding="utf-8")
    print(f"Откройте {dest} в Workbench. Пользователи, заявки, комментарии:", *(len(x) for x in data))


if __name__ == "__main__":
    main()

