"""Emails, overdue steps, renewals, staff rights and margins. Test site only. Nothing leaves the site: the emails are
read from Frappe's queue."""

import unittest
from unittest.mock import patch

import frappe
from frappe.utils import add_days, add_months, getdate

from billing4all import api, billing, daily, emails, overdue

BASIC, SOCIAL = "Office Suite Basic", "Social Media Management"
OFF = {"email_invoices": 0, "reminder_days": "", "suspend_after_days": 0, "renewal_notice_days": 0, "staff_email": "", "auto_bill": 0}


class TestDaily(unittest.TestCase):
    def setUp(self):
        if frappe.db.get_single_value("Billing4All Settings", "company") != "Sample Trading Co":
            self.skipTest("needs the sample company")
        frappe.set_user("Administrator")
        # earlier test customers must not be reminded or suspended
        frappe.db.sql("update tabCustomer set no_overdue_steps = 1")
        self.today = getdate()
        self.outbox = []
        mail = patch.object(frappe, "sendmail", side_effect=lambda **mail: self.outbox.append(frappe._dict(mail)))
        mail.start()
        self.addCleanup(mail.stop)
        self.customer = self.new_customer()

    def tearDown(self):
        frappe.set_user("Administrator")
        frappe.db.rollback()
        self.settings(**OFF)

    def new_customer(self, **more):
        return api.create_customer(f"Daily {frappe.generate_hash(length=8)}", **{"email": f"{frappe.generate_hash(length=6)}@example.com", **more})["customer"]

    def settings(self, **values):
        doc = frappe.get_doc("Billing4All Settings")
        doc.update(values)
        doc.save()
        frappe.db.commit()

    def owe(self, days, plan=SOCIAL):
        """A subscription whose first invoice is this many days overdue."""
        start = add_days(self.today, -days - 7)
        sub = api.create_subscription(self.customer, plan, 3, start_date=start)["subscription"]["name"]
        inv = billing.bill_customer(self.customer, start)
        frappe.db.commit()
        return sub, inv

    def mine(self):
        to = emails.address_of(self.customer)
        return [m for m in self.outbox if m.recipients == [to]]

    # ---- invoices
    def test_invoice_email_has_the_pdf_and_the_amount(self):
        name = api.create_invoice(self.customer, [{"item": "Logo Design", "rate": 1000}])["invoice"]
        self.assertTrue(emails.send_invoice(name))
        mail, = self.mine()
        self.assertIn("1,140.00", mail.message)
        self.assertEqual(mail.attachments[0]["fname"], f"{name}.pdf")
        self.assertTrue(mail.attachments[0]["fcontent"].startswith(b"%PDF"))

    def test_invoices_are_emailed_only_when_switched_on(self):
        def queued():
            with patch.object(frappe, "enqueue") as enqueue:
                api.create_invoice(self.customer, [{"item": "Logo Design", "rate": 1000}])
                return "billing4all.emails.send_invoice" in [c.args[0] for c in enqueue.call_args_list if c.args]
        self.assertFalse(queued())
        self.settings(email_invoices=1)
        self.assertTrue(queued())

    def test_billing_contact_comes_first_and_no_address_is_not_an_error(self):
        frappe.get_doc({"doctype": "Contact", "first_name": "Accounts", "is_billing_contact": 1, "email_ids": [{"email_id": "accounts@example.com", "is_primary": 1}],
                        "links": [{"link_doctype": "Customer", "link_name": self.customer}]}).insert()
        self.assertEqual(emails.address_of(self.customer), "accounts@example.com")
        self.customer = self.new_customer(email=None)
        name = api.create_invoice(self.customer, [{"item": "Logo Design", "rate": 1000}])["invoice"]
        self.assertFalse(emails.send_invoice(name))

    # ---- overdue
    def test_each_reminder_step_is_sent_once(self):
        self.settings(reminder_days="1, 7, 14")
        self.owe(1)
        for ahead, total in ((-1, 0), (0, 1), (0, 1), (3, 1), (6, 2), (12, 2), (20, 3), (60, 3)):
            overdue.remind(add_days(self.today, ahead))
            self.assertEqual(len(self.mine()), total, f"{ahead} days on")

    def test_a_late_start_sends_one_reminder_not_three(self):
        self.owe(30)
        self.settings(reminder_days="1, 7, 14")
        overdue.remind(self.today)
        overdue.remind(add_days(self.today, 1))
        self.assertEqual(len(self.mine()), 1)

    def test_customer_can_be_left_out(self):
        self.settings(reminder_days="1", suspend_after_days=5)
        sub, _ = self.owe(30)
        frappe.db.set_value("Customer", self.customer, "no_overdue_steps", 1)
        overdue.remind(self.today)
        self.assertNotIn(sub, overdue.suspend(self.today))
        self.assertEqual(self.mine(), [])

    def test_unpaid_is_suspended_and_payment_resumes_it(self):
        self.settings(suspend_after_days=10)
        sub, inv = self.owe(9)
        other = api.create_subscription(self.customer, SOCIAL, 1, invoice_now=1)["subscription"]["name"]  # not overdue
        frappe.db.commit()
        self.assertEqual(overdue.suspend(self.today), [])
        self.assertEqual(overdue.suspend(add_days(self.today, 1)), [sub])
        self.assertEqual(frappe.db.get_value("Billing Subscription", other, "status"), "Active")
        frappe.db.set_value("Sales Invoice", inv, "due_date", add_days(self.today, -10))
        total = frappe.db.get_value("Sales Invoice", inv, "outstanding_amount")
        api.record_payment(self.customer, total - 1, "Cash", invoice=inv)
        self.assertEqual(frappe.db.get_value("Billing Subscription", sub, "status"), "Suspended")
        api.record_payment(self.customer, 1, "Cash", invoice=inv)
        self.assertEqual(frappe.db.get_value("Billing Subscription", sub, ["status", "suspended_for_debt"]), ("Active", 0))

    def test_payment_does_not_resume_what_staff_suspended(self):
        self.settings(suspend_after_days=10)
        sub, inv = self.owe(3)
        api.suspend_subscription(sub, reason="Asked to pause")
        api.record_payment(self.customer, 200000, "Cash")
        overdue.resume_paid()
        self.assertEqual(frappe.db.get_value("Billing Subscription", sub, "status"), "Suspended")

    def test_reminder_days_must_be_numbers(self):
        for bad in ("1, x", "0", "-3"):
            with self.subTest(bad=bad), self.assertRaises(frappe.ValidationError):
                frappe.get_doc("Billing4All Settings").update({"reminder_days": bad}).save()

    # ---- renewals and the summary
    def test_renewal_notice_once_and_not_for_monthly(self):
        self.settings(renewal_notice_days=14)
        start = add_months(self.today, -12)
        api.create_subscription(self.customer, BASIC, 12, quantity=2, start_date=add_days(start, 10))
        api.create_subscription(self.customer, BASIC, 1, start_date=add_days(add_months(self.today, -1), 10))
        billing.bill_customer(self.customer, self.today)
        for _ in range(2):
            emails.renewal_notices(self.today)
        mail, = self.mine()
        self.assertIn("44,000.00", mail.message)

    def test_one_failing_step_does_not_stop_the_night(self):
        self.settings(staff_email="staff@example.com", reminder_days="1", suspend_after_days=5)
        sub, inv = self.owe(6)
        with patch.object(overdue, "remind", side_effect=ValueError("no")):
            result = daily.run(self.today)
        self.assertEqual(result["suspended"], [sub])
        summary = [m for m in self.outbox if m.recipients == ["staff@example.com"]]
        self.assertEqual(len(summary), 1)
        self.assertIn(inv, summary[0].message)

    # ---- staff
    def staff(self):
        name = "staff-test@example.com"
        if not frappe.db.exists("User", name):
            frappe.get_doc({"doctype": "User", "email": name, "first_name": "Staff", "send_welcome_email": 0, "roles": [{"role": "Billing Staff"}]}).insert()
        return name

    def test_staff_can_do_the_daily_work_but_not_change_prices_or_books(self):
        sub, inv = self.owe(1)
        frappe.set_user(self.staff())
        api.record_payment(self.customer, 100, "Cash", invoice=inv)
        api.change_quantity(sub, 2)
        api.suspend_subscription(sub, reason="Test")
        new = api.create_subscription(self.customer, BASIC, 1, invoice_now=1)
        self.assertTrue(new["invoice"])
        self.assertEqual(frappe.session.user, self.staff())
        for call in (lambda: api.change_price(sub, 1), lambda: api.change_plan_price(BASIC, 1, 1),
                     lambda: api.create_subscription(self.customer, BASIC, 1, custom_price=1)):
            with self.assertRaises(frappe.PermissionError):
                call()
        for doctype, right in (("Billing Plan", "write"), ("Billing Subscription", "write"), ("Billing4All Settings", "write"), ("Sales Invoice", "create"),
                               ("Sales Invoice", "cancel"), ("Payment Entry", "create"), ("Journal Entry", "read"), ("Account", "read"), ("GL Entry", "read"), ("User", "create")):
            with self.subTest(doctype=doctype, right=right):
                self.assertFalse(frappe.has_permission(doctype, right))
        for doctype in ("Customer", "Quotation"):
            self.assertTrue(frappe.has_permission(doctype, "create"))
        frappe.set_user("Administrator")
        note = frappe.get_all("Comment", {"reference_name": sub, "comment_type": "Info"}, pluck="content")
        self.assertTrue(any("staff-test@example.com" in n and "Reason: Test" in n for n in note), note)

    def test_people_without_a_billing_role_are_refused(self):
        name = "nobody-test@example.com"
        if not frappe.db.exists("User", name):
            frappe.get_doc({"doctype": "User", "email": name, "first_name": "Nobody", "send_welcome_email": 0}).insert()
        frappe.set_user(name)
        for call in (lambda: api.get_account(self.customer), lambda: api.record_payment(self.customer, 1, "Cash")):
            with self.assertRaises(frappe.PermissionError):
                call()

    # ---- margin
    def test_margin_per_month(self):
        from billing4all.billing4all.report.subscription_margin.subscription_margin import execute

        api.create_subscription(self.customer, BASIC, 12, quantity=3)
        api.create_subscription(self.customer, BASIC, 1, custom_price=1500)
        api.create_subscription(self.customer, SOCIAL, 1)
        rows = execute({"customer": self.customer})[1]
        self.assertEqual([(r["price"], r.get("cost"), r.get("margin"), r["check"]) for r in rows],
                         [(60000, None, None, "No cost entered"), (1500, 1600, -100, "Loss"), (5500, 4500, 1000, "")])
