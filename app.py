from __future__ import annotations

import html
import os
import secrets
import sqlite3
from datetime import date
from http import cookies
from pathlib import Path
from urllib.parse import parse_qs
from wsgiref.simple_server import make_server

BASE_DIR = Path(__file__).resolve().parent
DATABASE = BASE_DIR / "vendor.db"
SESSIONS: dict[str, dict[str, str | int]] = {}


def get_db() -> sqlite3.Connection:
    db = sqlite3.connect(DATABASE)
    db.row_factory = sqlite3.Row
    return db


def init_db() -> None:
    db = get_db()
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS vendors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL,
            name TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS newspapers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vendor_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            monthly_price REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS customers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vendor_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            address TEXT NOT NULL,
            phone TEXT
        );
        CREATE TABLE IF NOT EXISTS subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id INTEGER NOT NULL,
            newspaper_id INTEGER NOT NULL,
            start_date TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active'
        );
        CREATE TABLE IF NOT EXISTS bills (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subscription_id INTEGER NOT NULL,
            billing_month TEXT NOT NULL,
            amount REAL NOT NULL,
            paid INTEGER NOT NULL DEFAULT 0,
            payment_date TEXT,
            UNIQUE(subscription_id, billing_month)
        );
        CREATE TABLE IF NOT EXISTS deliveries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subscription_id INTEGER NOT NULL,
            delivery_date TEXT NOT NULL,
            status TEXT NOT NULL,
            notes TEXT
        );
        """
    )
    if db.execute("SELECT id FROM vendors WHERE username='vendor'").fetchone() is None:
        db.execute(
            "INSERT INTO vendors(username, password, name) VALUES (?, ?, ?)",
            ("vendor", "password123", "Default Vendor"),
        )
    db.commit()
    db.close()


def parse_post(environ):
    size = int(environ.get("CONTENT_LENGTH") or 0)
    data = environ["wsgi.input"].read(size).decode("utf-8")
    parsed = parse_qs(data)
    return {k: v[0] for k, v in parsed.items()}


def get_session(environ):
    jar = cookies.SimpleCookie(environ.get("HTTP_COOKIE", ""))
    sid = jar["sid"].value if "sid" in jar else None
    if sid and sid in SESSIONS:
        return sid, SESSIONS[sid]
    return None, {}


def html_page(title: str, content: str, session: dict):
    nav = ""
    if session.get("vendor_id"):
        nav = """
        <nav>
          <a href='/dashboard'>Dashboard</a>
          <a href='/newspapers'>Newspapers</a>
          <a href='/customers'>Customers</a>
          <a href='/subscriptions'>Subscriptions</a>
          <a href='/billing'>Billing</a>
          <a href='/delivery'>Delivery</a>
          <a href='/logout'>Logout</a>
        </nav>
        """
    return f"""<!doctype html><html><head><meta charset='utf-8'><title>{title}</title>
    <link rel='stylesheet' href='/style.css'></head><body>
    <header><h1>Newspaper Vendor Management</h1>{nav}</header><main>{content}</main></body></html>"""


def redirect(start_response, location, sid=None):
    headers = [("Location", location)]
    if sid:
        headers.append(("Set-Cookie", f"sid={sid}; Path=/; HttpOnly"))
    start_response("302 Found", headers)
    return [b""]


def app(environ, start_response):
    path = environ.get("PATH_INFO", "/")
    method = environ["REQUEST_METHOD"]
    sid, session = get_session(environ)

    if path == "/style.css":
        css = (BASE_DIR / "static" / "style.css").read_text(encoding="utf-8")
        start_response("200 OK", [("Content-Type", "text/css; charset=utf-8")])
        return [css.encode()]

    if path == "/" and not session.get("vendor_id"):
        return redirect(start_response, "/login")
    if path == "/":
        return redirect(start_response, "/dashboard")

    if path == "/login":
        if method == "POST":
            form = parse_post(environ)
            db = get_db()
            vendor = db.execute(
                "SELECT * FROM vendors WHERE username=? AND password=?",
                (form.get("username", ""), form.get("password", "")),
            ).fetchone()
            db.close()
            if vendor:
                sid = secrets.token_hex(16)
                SESSIONS[sid] = {"vendor_id": vendor["id"], "vendor_name": vendor["name"]}
                return redirect(start_response, "/dashboard", sid=sid)
            body = html_page("Login", "<p>Invalid credentials</p>" + login_form(), session)
        else:
            body = html_page("Login", login_form(), session)
        start_response("200 OK", [("Content-Type", "text/html; charset=utf-8")])
        return [body.encode()]

    if path == "/logout":
        if sid and sid in SESSIONS:
            del SESSIONS[sid]
        return redirect(start_response, "/login")

    if not session.get("vendor_id"):
        return redirect(start_response, "/login")

    vendor_id = int(session["vendor_id"])
    db = get_db()

    if path == "/dashboard":
        stats = {
            "customers": db.execute("SELECT COUNT(*) c FROM customers WHERE vendor_id=?", (vendor_id,)).fetchone()["c"],
            "subscriptions": db.execute(
                "SELECT COUNT(*) c FROM subscriptions s JOIN customers c ON c.id=s.customer_id WHERE c.vendor_id=? AND s.status='active'",
                (vendor_id,),
            ).fetchone()["c"],
            "pending": db.execute(
                "SELECT COUNT(*) c FROM bills b JOIN subscriptions s ON s.id=b.subscription_id JOIN customers c ON c.id=s.customer_id WHERE c.vendor_id=? AND b.paid=0",
                (vendor_id,),
            ).fetchone()["c"],
            "delivery": db.execute(
                "SELECT COUNT(*) c FROM deliveries d JOIN subscriptions s ON s.id=d.subscription_id JOIN customers c ON c.id=s.customer_id WHERE c.vendor_id=? AND d.delivery_date=?",
                (vendor_id, date.today().isoformat()),
            ).fetchone()["c"],
        }
        content = f"""
        <h2>Welcome, {html.escape(str(session.get('vendor_name', 'Vendor')))}</h2>
        <div class='stats-grid'>
          <div class='card'><h3>Customers</h3><p>{stats['customers']}</p></div>
          <div class='card'><h3>Active Subscriptions</h3><p>{stats['subscriptions']}</p></div>
          <div class='card'><h3>Pending Bills</h3><p>{stats['pending']}</p></div>
          <div class='card'><h3>Deliveries Today</h3><p>{stats['delivery']}</p></div>
        </div>"""

    elif path == "/newspapers":
        if method == "POST":
            form = parse_post(environ)
            db.execute("INSERT INTO newspapers(vendor_id,name,monthly_price) VALUES(?,?,?)", (vendor_id, form["name"], float(form["monthly_price"])))
            db.commit()
            db.close()
            return redirect(start_response, "/newspapers")
        rows = db.execute("SELECT * FROM newspapers WHERE vendor_id=? ORDER BY name", (vendor_id,)).fetchall()
        items = "".join([f"<tr><td>{html.escape(r['name'])}</td><td>${r['monthly_price']:.2f}</td></tr>" for r in rows])
        content = f"""
        <h2>Newspaper Selection</h2>
        <section class='card'><form method='post' class='inline-form'>
        <input name='name' placeholder='Newspaper name' required>
        <input name='monthly_price' type='number' min='0' step='0.01' placeholder='Monthly price' required>
        <button>Add Newspaper</button></form></section>
        <table><tr><th>Name</th><th>Monthly Price</th></tr>{items}</table>"""

    elif path == "/customers":
        if method == "POST":
            form = parse_post(environ)
            db.execute(
                "INSERT INTO customers(vendor_id,name,address,phone) VALUES(?,?,?,?)",
                (vendor_id, form["name"], form["address"], form.get("phone", "")),
            )
            db.commit()
            db.close()
            return redirect(start_response, "/customers")
        rows = db.execute("SELECT * FROM customers WHERE vendor_id=? ORDER BY name", (vendor_id,)).fetchall()
        items = "".join([f"<tr><td>{html.escape(r['name'])}</td><td>{html.escape(r['address'])}</td><td>{html.escape(r['phone'] or '')}</td></tr>" for r in rows])
        content = f"""
        <h2>Customer Subscription Management</h2>
        <section class='card'><form method='post' class='grid-form'>
        <input name='name' placeholder='Customer name' required>
        <input name='address' placeholder='Address' required>
        <input name='phone' placeholder='Phone'>
        <button>Add Customer</button></form></section>
        <table><tr><th>Name</th><th>Address</th><th>Phone</th></tr>{items}</table>"""

    elif path == "/subscriptions":
        if method == "POST":
            form = parse_post(environ)
            db.execute(
                "INSERT INTO subscriptions(customer_id,newspaper_id,start_date,status) VALUES(?,?,?,'active')",
                (int(form["customer_id"]), int(form["newspaper_id"]), form["start_date"]),
            )
            db.commit()
            db.close()
            return redirect(start_response, "/subscriptions")
        customers = db.execute("SELECT id,name FROM customers WHERE vendor_id=? ORDER BY name", (vendor_id,)).fetchall()
        papers = db.execute("SELECT id,name FROM newspapers WHERE vendor_id=? ORDER BY name", (vendor_id,)).fetchall()
        subs = db.execute("SELECT c.name cname,n.name nname,s.start_date,s.status FROM subscriptions s JOIN customers c ON c.id=s.customer_id JOIN newspapers n ON n.id=s.newspaper_id WHERE c.vendor_id=? ORDER BY s.id DESC", (vendor_id,)).fetchall()
        c_opts = "".join([f"<option value='{r['id']}'>{html.escape(r['name'])}</option>" for r in customers])
        n_opts = "".join([f"<option value='{r['id']}'>{html.escape(r['name'])}</option>" for r in papers])
        s_rows = "".join([f"<tr><td>{html.escape(r['cname'])}</td><td>{html.escape(r['nname'])}</td><td>{r['start_date']}</td><td>{r['status']}</td></tr>" for r in subs])
        content = f"""
        <h2>Subscriptions</h2><section class='card'><form method='post' class='grid-form'>
        <label>Customer<select name='customer_id' required>{c_opts}</select></label>
        <label>Newspaper<select name='newspaper_id' required>{n_opts}</select></label>
        <label>Start Date<input type='date' name='start_date' value='{date.today().isoformat()}' required></label>
        <button>Create Subscription</button></form></section>
        <table><tr><th>Customer</th><th>Newspaper</th><th>Start Date</th><th>Status</th></tr>{s_rows}</table>"""

    elif path == "/billing":
        if method == "POST":
            form = parse_post(environ)
            if form.get("action") == "generate":
                month = form["billing_month"]
                subs = db.execute("SELECT s.id,n.monthly_price FROM subscriptions s JOIN customers c ON c.id=s.customer_id JOIN newspapers n ON n.id=s.newspaper_id WHERE c.vendor_id=? AND s.status='active'", (vendor_id,)).fetchall()
                for s in subs:
                    try:
                        db.execute("INSERT INTO bills(subscription_id,billing_month,amount) VALUES(?,?,?)", (s["id"], month, s["monthly_price"]))
                    except sqlite3.IntegrityError:
                        pass
            elif form.get("action") == "mark_paid":
                db.execute("UPDATE bills SET paid=1,payment_date=? WHERE id=?", (date.today().isoformat(), int(form["bill_id"])))
            db.commit()
            db.close()
            return redirect(start_response, "/billing")
        bills = db.execute("SELECT b.id,b.billing_month,b.amount,b.paid,b.payment_date,c.name cname,n.name nname FROM bills b JOIN subscriptions s ON s.id=b.subscription_id JOIN customers c ON c.id=s.customer_id JOIN newspapers n ON n.id=s.newspaper_id WHERE c.vendor_id=? ORDER BY b.billing_month DESC,b.id DESC", (vendor_id,)).fetchall()
        rows = ""
        for b in bills:
            action = ""
            if not b["paid"]:
                action = f"<form method='post'><input type='hidden' name='action' value='mark_paid'><input type='hidden' name='bill_id' value='{b['id']}'><button>Mark Paid</button></form>"
            paid = f"Yes ({b['payment_date']})" if b["paid"] else "No"
            rows += f"<tr><td>{b['billing_month']}</td><td>{html.escape(b['cname'])}</td><td>{html.escape(b['nname'])}</td><td>${b['amount']:.2f}</td><td>{paid}</td><td>{action}</td></tr>"
        content = f"""
        <h2>Monthly Billing & Payment Tracking</h2>
        <section class='card'><form method='post' class='inline-form'>
          <input type='hidden' name='action' value='generate'>
          <label>Billing Month<input type='month' name='billing_month' required></label>
          <button>Generate Monthly Bills</button>
        </form></section>
        <table><tr><th>Month</th><th>Customer</th><th>Newspaper</th><th>Amount</th><th>Paid</th><th>Action</th></tr>{rows}</table>"""

    elif path == "/delivery":
        if method == "POST":
            form = parse_post(environ)
            db.execute("INSERT INTO deliveries(subscription_id,delivery_date,status,notes) VALUES(?,?,?,?)", (int(form["subscription_id"]), form["delivery_date"], form["status"], form.get("notes", "")))
            db.commit()
            db.close()
            return redirect(start_response, "/delivery")
        subs = db.execute("SELECT s.id,c.name cname,n.name nname FROM subscriptions s JOIN customers c ON c.id=s.customer_id JOIN newspapers n ON n.id=s.newspaper_id WHERE c.vendor_id=? AND s.status='active' ORDER BY c.name", (vendor_id,)).fetchall()
        deliveries = db.execute("SELECT d.delivery_date,d.status,d.notes,c.name cname,n.name nname FROM deliveries d JOIN subscriptions s ON s.id=d.subscription_id JOIN customers c ON c.id=s.customer_id JOIN newspapers n ON n.id=s.newspaper_id WHERE c.vendor_id=? ORDER BY d.delivery_date DESC", (vendor_id,)).fetchall()
        opts = "".join([f"<option value='{s['id']}'>{html.escape(s['cname'])} - {html.escape(s['nname'])}</option>" for s in subs])
        rows = "".join([f"<tr><td>{d['delivery_date']}</td><td>{html.escape(d['cname'])}</td><td>{html.escape(d['nname'])}</td><td>{d['status']}</td><td>{html.escape(d['notes'] or '')}</td></tr>" for d in deliveries])
        content = f"""
        <h2>Delivery Status</h2>
        <section class='card'><form method='post' class='grid-form'>
        <label>Subscription<select name='subscription_id' required>{opts}</select></label>
        <label>Date<input type='date' name='delivery_date' value='{date.today().isoformat()}' required></label>
        <label>Status<select name='status'><option>Delivered</option><option>Delayed</option><option>Missed</option></select></label>
        <input name='notes' placeholder='Notes'><button>Record Delivery</button></form></section>
        <table><tr><th>Date</th><th>Customer</th><th>Newspaper</th><th>Status</th><th>Notes</th></tr>{rows}</table>"""
    else:
        db.close()
        start_response("404 Not Found", [("Content-Type", "text/plain")])
        return [b"Not Found"]

    db.close()
    body = html_page(path.strip("/") or "Home", content, session)
    start_response("200 OK", [("Content-Type", "text/html; charset=utf-8")])
    return [body.encode()]


def login_form():
    return """
    <section class='card narrow'>
      <h2>Vendor Login</h2>
      <p>Default login: <strong>vendor / password123</strong></p>
      <form method='post' class='grid-form'>
        <input name='username' placeholder='Username' required>
        <input type='password' name='password' placeholder='Password' required>
        <button>Login</button>
      </form>
    </section>
    """


if __name__ == "__main__":
    init_db()
    port = int(os.environ.get("PORT", "5000"))
    httpd = make_server("0.0.0.0", port, app)
    print(f"Server running at http://localhost:{port}")
    httpd.serve_forever()
