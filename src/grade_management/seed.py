"""Read-only validation for the approved synthetic seed transaction."""


def validate_seed(db):
    """Validate relationships using the adapter for the caller's seed transaction."""
    accounts = db.query("SELECT account_id, role FROM account", {})
    roles = {account["account_id"]: account["role"] for account in accounts}

    for student in db.query("SELECT account_id FROM student", {}):
        if roles.get(student["account_id"]) != "STUDENT":
            raise ValueError("A student must reference a student account")

    for link in db.query("SELECT parent_account_id FROM guardianlink", {}):
        if roles.get(link["parent_account_id"]) != "PARENT":
            raise ValueError("A guardian link must reference a parent account")
