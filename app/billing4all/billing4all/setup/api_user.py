"""bench --site <site> execute billing4all.setup.api_user.create --kwargs '{"email": "link@example.com"}'"""

import frappe


def create(email):
    """Make (or give a new secret to) a user that can only use the billing API. The secret is shown once."""
    if frappe.db.exists("User", email):
        user = frappe.get_doc("User", email)
        if {r.role for r in user.roles} - {"Billing API"}:
            frappe.throw(f"{email} already has other roles. Use a separate user for the API.")
    else:
        user = frappe.get_doc({"doctype": "User", "email": email, "first_name": email.split("@")[0],
                               "user_type": "Website User", "send_welcome_email": 0,
                               "roles": [{"role": "Billing API"}]}).insert(ignore_permissions=True)
    secret = frappe.generate_hash(length=32)
    user.api_key = user.api_key or frappe.generate_hash(length=20)
    user.api_secret = secret
    user.save(ignore_permissions=True)
    frappe.db.commit()
    return f"Authorization: token {user.api_key}:{secret}"
