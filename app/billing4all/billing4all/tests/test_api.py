"""Quotes, seats, prices, suspend and resume, credit, and the API actions. Test site only; the API saves as it goes,
so each test uses its own new customer."""

import json
import unittest
from datetime import date

import frappe
from frappe.utils import add_days, add_months, date_diff, flt, getdate

from billing4all import api, billing

BASIC, SOCIAL = "Office Suite Basic", "Social Media Management"


class TestApi(unittest.TestCase):
    def setUp(self):
        if frappe.db.get_single_value("Billing4All Settings", "company") != "Sample Trading Co":
            self.skipTest("needs the sample company")
        frappe.set_user("Administrator")
        self.today = getdate()
        self.customer = api.create_customer(f"Api {frappe.generate_hash(length=8)}", phone="592 555 0100",
                                            address="1 Test Road")["customer"]

    def tearDown(self):
        frappe.db.rollback()

    def lines(self, invoice):
        return frappe.get_doc("Sales Invoice", invoice).items

    def subscribe(self, **more):
        return api.create_subscription(**{"customer": self.customer, "plan": BASIC, "term_months": 1, "invoice_now": 1, **more})

    # ---- seats
    def test_added_seats_pay_only_for_the_days_left(self):
        start = add_days(self.today, -10)
        sub = self.subscribe(start_date=start, quantity=2)["subscription"]
        end = getdate(sub["billed_through"])
        answer = api.change_quantity(sub["name"], 5, invoice_now=1)
        line, = self.lines(answer["invoice"])
        days, length = date_diff(end, self.today) + 1, date_diff(end, start) + 1
        self.assertEqual((line.qty, line.rate, getdate(line.period_end)), (3, flt(2000 * days / length, 2), end))
        # fewer seats: no refund, no charge. Back up to what was paid for: still no charge.
        self.assertIsNone(api.change_quantity(sub["name"], 1, invoice_now=1)["invoice"])
        self.assertIsNone(api.change_quantity(sub["name"], 5, invoice_now=1)["invoice"])
        later = self.lines(billing.bill_customer(self.customer, add_days(end, 1)))
        self.assertEqual([(r.qty, r.rate) for r in later], [(5, 2000)])

    # ---- prices
    def test_a_new_list_price_reaches_old_customers_at_their_next_invoice(self):
        sub = self.subscribe()
        self.assertEqual(self.lines(sub["invoice"])[0].rate, 2000)
        special = self.subscribe(custom_price=1500)
        try:
            api.change_plan_price(BASIC, 1, 2500)
            self.assertEqual(frappe.db.get_value("Sales Invoice", sub["invoice"], "grand_total"), 2000)
            self.assertEqual(self.lines(self.subscribe()["invoice"])[0].rate, 2500)
            later = self.lines(billing.bill_customer(self.customer, add_months(self.today, 1)))
            self.assertEqual({r.billing_subscription: r.rate for r in later if r.billing_subscription in
                              (sub["subscription"]["name"], special["subscription"]["name"])},
                             {sub["subscription"]["name"]: 2500, special["subscription"]["name"]: 1500})
        finally:
            api.change_plan_price(BASIC, 1, 2000)
            frappe.db.commit()

    def test_price_for_one_customer(self):
        name = self.subscribe()["subscription"]["name"]
        self.assertEqual(api.change_price(name, 1800)["subscription"]["unit_price"], 1800)
        self.assertEqual(self.lines(billing.bill_customer(self.customer, add_months(self.today, 1)))[0].rate, 1800)
        self.assertEqual(api.change_price(name)["subscription"]["unit_price"], 2000)

    # ---- suspend and resume
    def test_resume_on_a_commitment_charges_what_was_missed(self):
        start = add_months(self.today, -2)
        sub = self.subscribe(start_date=start, invoice_now=0)["subscription"]["name"]
        billing.bill_customer(self.customer, start)
        api.suspend_subscription(sub)
        self.assertIsNone(billing.bill_customer(self.customer, self.today))
        answer = api.resume_subscription(sub, invoice_now=1)
        self.assertEqual(len(self.lines(answer["invoice"])), 2)

    def test_resume_otherwise_charges_from_today(self):
        start = add_days(add_months(self.today, -2), -5)
        sub = self.subscribe(plan=SOCIAL, start_date=start, invoice_now=0)["subscription"]["name"]
        billing.bill_customer(self.customer, start)
        api.suspend_subscription(sub)
        line, = self.lines(api.resume_subscription(sub, invoice_now=1)["invoice"])
        first, last = getdate(add_months(start, 2)), getdate(add_days(add_months(start, 3), -1))
        self.assertEqual((getdate(line.period_start), getdate(line.period_end)), (self.today, last))
        self.assertEqual(line.rate, flt(60000 * (date_diff(last, self.today) + 1) / (date_diff(last, first) + 1), 2))

    def test_suspend_and_resume_inside_a_paid_period_is_free(self):
        sub = self.subscribe(plan=SOCIAL)["subscription"]["name"]
        api.suspend_subscription(sub)
        self.assertIsNone(api.resume_subscription(sub, invoice_now=1)["invoice"])

    def test_cancelled_stays_cancelled(self):
        sub = self.subscribe()["subscription"]["name"]
        self.assertEqual(api.cancel_subscription(sub)["subscription"]["status"], "Cancelled")
        for call in (api.resume_subscription, api.suspend_subscription, api.cancel_subscription):
            with self.assertRaises(frappe.ValidationError):
                call(sub)
        self.assertIsNone(billing.bill_customer(self.customer, add_months(self.today, 3)))

    def test_cancel_on_a_later_date_keeps_running_until_then(self):
        sub = self.subscribe()["subscription"]["name"]
        end = add_months(self.today, 2)
        self.assertEqual(api.cancel_subscription(sub, end)["subscription"]["status"], "Active")
        self.assertEqual(len(self.lines(billing.bill_customer(self.customer, add_months(self.today, 4)))), 1)

    # ---- money
    def test_overpayment_pays_the_next_invoice(self):
        first = api.create_invoice(self.customer, [{"item": "Office Suite Basic licence", "rate": 2000}])
        paid = api.record_payment(self.customer, 3000, "Mobile Money", reference=frappe.generate_hash(length=8))
        self.assertEqual((paid["applied"], paid["left_on_account"]), ([{"invoice": first["invoice"], "amount": 2000}], 1000))
        self.assertEqual(api.get_account(self.customer)["balance"], -1000)
        second = api.create_invoice(self.customer, [{"item": "Office Suite Basic licence", "rate": 2500}])
        self.assertEqual(second["outstanding"], 1500)
        self.assertEqual(api.get_account(self.customer)["balance"], 1500)

    def test_payment_reference_counts_once_and_bad_payments_are_refused(self):
        ref = frappe.generate_hash(length=8)
        api.record_payment(self.customer, 100, "Mobile Money", reference=ref)
        for args in ((100, "Mobile Money", ref), (0, "Mobile Money"), (-5, "Mobile Money"), (100, "Shells")):
            with self.subTest(args=args), self.assertRaises(frappe.ValidationError):
                api.record_payment(self.customer, *args)

    # ---- same request twice
    def test_request_id_replays_and_rejects_reuse(self):
        key, items = frappe.generate_hash(length=10), [{"item": "Logo Design", "rate": 100}]
        first = api.create_invoice(self.customer, items, request_id=key)
        again = api.create_invoice(self.customer, items, request_id=key)
        self.assertEqual(first["invoice"], again["invoice"])
        self.assertEqual(frappe.db.count("Sales Invoice", {"customer": self.customer}), 1)
        with self.assertRaises(frappe.ValidationError):
            api.create_invoice(self.customer, [{"item": "Logo Design", "rate": 200}], request_id=key)

    def test_failed_request_saves_nothing_and_can_be_retried(self):
        key = frappe.generate_hash(length=10)
        with self.assertRaises(frappe.ValidationError):
            api.create_invoice(self.customer, [{"item": "Logo Design"}], request_id=key)
        self.assertEqual(frappe.db.count("Sales Invoice", {"customer": self.customer}), 0)
        self.assertTrue(api.create_invoice(self.customer, [{"item": "Logo Design", "rate": 5}], request_id=key)["invoice"])

    # ---- quotes
    def quote(self, **more):
        return api.create_quote(**{"customer": self.customer, "items": [
            {"plan": BASIC, "term_months": 12, "name": "Office suite, 1 user, 1 year"},
            {"item": "Logo Design", "rate": 0, "name": "Free logo"},
            {"item": "Social Media Management", "rate": 11000, "description": "One week only"}], **more})

    def test_quote_with_a_subscription_one_off_and_free_line(self):
        quote = self.quote()
        self.assertEqual(getdate(quote["valid_till"]), getdate(add_days(self.today, 30)))
        self.assertEqual((quote["net_total"], quote["vat"]), (33000, 1540))
        self.assertIsNone(api.accept_quote(quote["quote"])["invoice"])  # nothing to pay before the work is done
        self.assertEqual(frappe.db.count("Sales Invoice", {"customer": self.customer}), 0)
        done = api.mark_installed(quote["quote"])
        inv = frappe.get_doc("Sales Invoice", done["invoice"])
        self.assertEqual((inv.grand_total, len(inv.items), len(done["subscriptions"])), (34540, 3, 1))
        self.assertIn("Free logo", [r.item_name for r in inv.items])
        self.assertEqual(frappe.db.get_value("Quotation", quote["quote"], "status"), "Ordered")
        renewal = self.lines(billing.bill_customer(self.customer, add_months(self.today, 12)))
        self.assertEqual([r.amount for r in renewal], [22000])  # only the subscription comes back
        for again in (api.accept_quote, api.mark_installed):
            with self.assertRaises(frappe.ValidationError):
                again(quote["quote"])

    def test_quote_must_be_accepted_before_it_is_installed(self):
        quote = self.quote()["quote"]
        with self.assertRaises(frappe.ValidationError):
            api.mark_installed(quote)
        api.accept_quote(quote)
        for day in (add_days(self.today, -1), add_days(self.today, 1)):
            with self.assertRaises(frappe.ValidationError):
                api.mark_installed(quote, day)

    def test_company_can_invoice_on_acceptance(self):
        frappe.db.set_single_value("Billing4All Settings", "invoice_after_install", 0)
        try:
            self.assertTrue(api.accept_quote(self.quote()["quote"])["invoice"])
        finally:
            frappe.db.rollback()
            frappe.db.set_single_value("Billing4All Settings", "invoice_after_install", 1)
            frappe.db.commit()

    def test_unpaid_list_and_status_follow_the_money(self):
        name = api.create_invoice(self.customer, [{"item": "Office Suite Basic licence", "rate": 2000}])["invoice"]

        def seen():
            return [(r.status, r.outstanding_amount, r.phone) for r in api.list_unpaid_invoices() if r.invoice == name]

        self.assertEqual(seen(), [("Unpaid", 2000, "592 555 0100")])
        api.record_payment(self.customer, 500, "Cash")
        self.assertEqual(seen(), [("Partly Paid", 1500, "592 555 0100")])
        frappe.db.set_value("Sales Invoice", name, "due_date", add_days(self.today, -3))
        self.assertIn((name, 3), [(r.invoice, r.days_overdue) for r in api.list_unpaid_invoices(overdue_only=1)])
        api.record_payment(self.customer, 1500, "Cash")
        self.assertEqual(seen(), [])
        self.assertEqual(frappe.db.get_value("Sales Invoice", name, "status"), "Paid")
        self.assertIn("PAID", frappe.get_print("Sales Invoice", name, "Billing4All Invoice"))

    def test_quoted_price_stays_with_the_subscription(self):
        quote = api.create_quote(self.customer, [{"plan": BASIC, "term_months": 1, "rate": 1700, "quantity": 3}])
        api.accept_quote(quote["quote"])
        sub, = api.mark_installed(quote["quote"])["subscriptions"]
        self.assertEqual(frappe.get_doc("Billing Subscription", sub).unit_price(), 1700)

    def test_expired_and_draft_quotes_are_refused(self):
        quote = self.quote()["quote"]
        frappe.db.set_value("Quotation", quote, "valid_till", add_days(self.today, -1))
        with self.assertRaises(frappe.ValidationError):
            api.accept_quote(quote)
        frappe.db.set_value("Quotation", quote, {"valid_till": self.today, "docstatus": 0})
        with self.assertRaises(frappe.ValidationError):
            api.accept_quote(quote)

    def test_quote_to_a_lead_makes_a_customer(self):
        lead = frappe.get_doc({"doctype": "Lead", "first_name": "Lee", "company_name": f"Lead {frappe.generate_hash(length=6)}"}).insert()
        quote = frappe.get_doc({"doctype": "Quotation", "quotation_to": "Lead", "party_name": lead.name, "company": "Sample Trading Co",
                                "items": [{"item_code": "Logo Design", "qty": 1, "rate": 25000}]}).insert()
        quote.submit()
        api.accept_quote(quote.name)
        done = api.mark_installed(quote.name)
        self.assertEqual(frappe.db.get_value("Customer", done["customer"], "lead_name"), lead.name)
        self.assertEqual(frappe.db.get_value("Sales Invoice", done["invoice"], "grand_total"), 28500)

    def test_printed_quote(self):
        html = frappe.get_print("Quotation", self.quote()["quote"], "Billing4All Quote")
        for text in ("Quotation", "Office suite, 1 user, 1 year", "12 months", "Free logo", "One week only", "1 Test Road",
                     "592 555 0100", "34,540.00", "valid for 30 days"):
            self.assertIn(text, html)
