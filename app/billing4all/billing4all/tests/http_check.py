"""End to end over real HTTP, with a small receiver for the notices. Test site only, from the docker folder:
docker compose exec backend env/bin/python apps/billing4all/billing4all/tests/http_check.py "token KEY:SECRET"
Get the token from billing4all.setup.api_user.create on test.localhost. The site must send notices to
http://backend:9999/hook with the secret "check"."""

import hashlib
import hmac
import json
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer

BASE, TOKEN = "http://test.localhost:8080/api/", sys.argv[1]
received, refuse = [], {"next": 0}


class Receiver(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        good = "sha256=" + hmac.new(b"check", body, hashlib.sha256).hexdigest() == self.headers["X-Billing-Signature"]
        fail = refuse["next"] > 0
        refuse["next"] -= fail
        received.append((self.headers["X-Billing-Event-Id"], json.loads(body), good, not fail))
        self.send_response(500 if fail else 200)
        self.end_headers()

    def log_message(self, *args):
        pass


def call(path, data=None, token=TOKEN, method=None):
    request = urllib.request.Request(BASE + path, json.dumps(data).encode() if data is not None else None, method=method,
                                     headers={"Content-Type": "application/json", "Accept": "application/json",
                                              **({"Authorization": token} if token else {})})
    try:
        with urllib.request.urlopen(request, timeout=60) as reply:
            return reply.status, json.load(reply).get("message")
    except urllib.error.HTTPError as problem:
        return problem.code, problem.read().decode()[:300]


def act(name, **data):
    return call(f"method/billing4all.api.{name}", data)


def check(label, good, detail=""):
    print("ok  " if good else "FAIL", label, "" if good else detail, flush=True)
    check.failed += not good


check.failed = 0


def main():
    threading.Thread(target=HTTPServer(("0.0.0.0", 9999), Receiver).serve_forever, daemon=True).start()
    status, made = act("create_customer", customer_name=f"Http {uuid.uuid4().hex[:8]}", email="buyer@example.com", phone="555", address="1 Road")
    check("create customer", status == 200, made)
    who = made["customer"]

    plan = {"customer": who, "plan": "Office Suite Basic", "term_months": 1, "invoice_now": 1}
    status, sub = act("create_subscription", **plan, request_id=uuid.uuid4().hex)
    check("start subscription and invoice it", status == 200 and sub["invoice"], sub)
    name = sub["subscription"]["name"]
    for step, want in (("suspend_subscription", "Suspended"), ("resume_subscription", "Active")):
        status, answer = act(step, subscription=name)
        check(step, status == 200 and answer["subscription"]["status"] == want, answer)
    status, answer = act("change_quantity", subscription=name, quantity=3, invoice_now=1)
    check("add seats", status == 200 and answer["invoice"], answer)
    status, answer = act("change_price", subscription=name, price=1800)
    check("price for one customer", status == 200 and answer["subscription"]["unit_price"] == 1800, answer)

    key = uuid.uuid4().hex
    one_off = {"customer": who, "items": [{"item": "Logo Design", "rate": 1000}], "request_id": key}
    with ThreadPoolExecutor(6) as pool:
        answers = list(pool.map(lambda _: act("create_invoice", **one_off), range(6)))
    check("six copies of one request make one invoice", {s for s, _ in answers} == {200} and len({a["invoice"] for _, a in answers}) == 1, answers)
    with ThreadPoolExecutor(6) as pool:
        answers = list(pool.map(lambda n: act("record_payment", customer=who, amount=10, method="Mobile Money", reference=key + str(n)), range(6)))
    check("six payments at once all count", {s for s, _ in answers} == {200}, answers)

    status, quote = act("create_quote", customer=who, items=[{"plan": "Office Suite Basic", "term_months": 12}, {"item": "Logo Design", "rate": 0}])
    check("make a quote", status == 200 and quote["total"] == 22000, quote)
    with ThreadPoolExecutor(3) as pool:
        answers = list(pool.map(lambda _: act("accept_quote", quote=quote["quote"]), range(3)))
    check("a quote accepted three times at once counts once", sorted(s for s, _ in answers) == [200, 417, 417], answers)
    with ThreadPoolExecutor(3) as pool:
        answers = list(pool.map(lambda _: act("mark_installed", quote=quote["quote"]), range(3)))
    check("marked installed three times at once, invoiced once", sorted(s for s, _ in answers) == [200, 417, 417], answers)
    status, account = call("method/billing4all.api.get_account?customer=" + urllib.request.quote(who))
    want = 2000 + 4000 + 1140 + 22000 - 60
    check("the balance adds up", status == 200 and account["balance"] == want, account)
    status, answer = act("cancel_subscription", subscription=name)
    check("cancel", status == 200 and answer["subscription"]["status"] == "Cancelled", answer)

    check("no token is refused", call("method/billing4all.api.create_customer", {"customer_name": "x"}, token=None)[0] == 403)
    check("wrong token is refused", call("method/billing4all.api.create_customer", {"customer_name": "x"}, token="token a:b")[0] == 401)
    for path in ("resource/Customer", "resource/Sales%20Invoice", "resource/Billing%20Subscription", "resource/User/Administrator"):
        check(f"API user cannot read {path}", call(path)[0] == 403, call(path))
    check("API user cannot change a customer directly", call("resource/Customer/" + urllib.request.quote(who), {"customer_name": "x"}, method="PUT")[0] == 403)
    check("reading with GET cannot change anything", call(f"method/billing4all.api.suspend_subscription?subscription={name}")[0] == 403)
    check("unknown customer", act("create_invoice", customer="Nobody", items=[{"item": "Logo Design", "rate": 1}])[0] == 404)

    time.sleep(12)
    mine = [r for r in received if r[1]["data"]["customer"] == who]
    events = [r[1]["event"] for r in mine]
    check("every notice is signed", mine and all(r[2] for r in mine))
    order = [e for e in events if e.startswith("subscription.")]
    check("notices arrive in order", order[:4] == ["subscription.created", "subscription.suspended", "subscription.resumed", "subscription.quantity_changed"]
          and order[-1] == "subscription.cancelled", events)
    check("invoice, payment and quote notices arrive", {"invoice.created", "payment.received", "quote.accepted", "quote.installed"} <= set(events), events)
    ids = [r[0] for r in mine]
    check("sent oldest first", ids == sorted(ids, key=int), ids)

    refuse["next"], before = 1, len(received)
    status, sub = act("create_subscription", **{**plan, "invoice_now": 0})
    act("suspend_subscription", subscription=sub["subscription"]["name"])
    print("     waiting up to 10 minutes for a retry ...")
    for _ in range(120):
        time.sleep(5)
        if len(received) - before >= 3:
            break
    tail = [(r[1]["event"], r[3]) for r in received[before:]]
    check("a refused notice is retried and holds back the next", tail == [("subscription.created", False), ("subscription.created", True), ("subscription.suspended", True)], tail)
    print("all good" if not check.failed else f"{check.failed} failed")
    sys.exit(bool(check.failed))


main()
