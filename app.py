import argparse
import hashlib
import hmac
import html
import os
import secrets
import sqlite3
from contextlib import closing
from decimal import Decimal, InvalidOperation
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent
DB = Path(os.environ.get("COMMUNITYFUND_DB", ROOT / "communityfund.db"))
CSS = (ROOT / "style.css").read_bytes()

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
 password TEXT NOT NULL, bio TEXT NOT NULL DEFAULT '', skills TEXT NOT NULL DEFAULT '',
 interests TEXT NOT NULL DEFAULT '', admin INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sessions (
 token TEXT PRIMARY KEY, csrf TEXT NOT NULL, user_id INTEGER REFERENCES users(id),
 expires TEXT NOT NULL DEFAULT (datetime('now', '+1 day'))
);
CREATE TABLE IF NOT EXISTS communities (
 id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, kind TEXT NOT NULL, description TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS membership (
 user_id INTEGER REFERENCES users(id), community_id INTEGER REFERENCES communities(id),
 PRIMARY KEY(user_id, community_id)
);
CREATE TABLE IF NOT EXISTS projects (
 id INTEGER PRIMARY KEY, owner INTEGER NOT NULL REFERENCES users(id),
 community INTEGER NOT NULL REFERENCES communities(id), title TEXT NOT NULL,
 description TEXT NOT NULL, goal INTEGER NOT NULL CHECK(goal > 0),
 milestones TEXT NOT NULL, product TEXT NOT NULL, price INTEGER NOT NULL,
 created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, funded TEXT, completed TEXT
);
CREATE TABLE IF NOT EXISTS contributions (
 id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
 project INTEGER NOT NULL REFERENCES projects(id), amount INTEGER NOT NULL CHECK(amount > 0),
 kind TEXT NOT NULL CHECK(kind IN ('donation', 'product')),
 created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS reviews (
 project INTEGER REFERENCES projects(id), user_id INTEGER REFERENCES users(id),
 stars INTEGER NOT NULL CHECK(stars BETWEEN 1 AND 5), body TEXT NOT NULL,
 PRIMARY KEY(project, user_id)
);
CREATE TABLE IF NOT EXISTS ratings (
 author INTEGER REFERENCES users(id), target INTEGER REFERENCES users(id),
 role TEXT CHECK(role IN ('funder', 'initiator')),
 stars INTEGER NOT NULL CHECK(stars BETWEEN 1 AND 5),
 PRIMARY KEY(author, target, role)
);
CREATE TABLE IF NOT EXISTS posts (
 id INTEGER PRIMARY KEY, community INTEGER REFERENCES communities(id),
 user_id INTEGER REFERENCES users(id), body TEXT NOT NULL,
 created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE VIEW IF NOT EXISTS project_totals AS
 SELECT p.*, c.name AS community_name, u.name AS owner_name,
 COALESCE((SELECT SUM(amount) FROM contributions WHERE project=p.id),0) AS raised,
 (SELECT AVG(stars) FROM reviews WHERE project=p.id) AS score
 FROM projects p JOIN communities c ON c.id=p.community JOIN users u ON u.id=p.owner;
"""

def connect():
    db = sqlite3.connect(DB, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db

def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1)
    return salt + ":" + digest.hex()

def initialize(demo):
    with closing(connect()) as db, db:
        db.executescript(SCHEMA)
        db.executemany("INSERT OR IGNORE INTO communities VALUES (?,?,?,?)", [
            (1, "Campus Life", "Location", "Projects that make campus a better place to study and live."),
            (2, "Green Neighbors", "Interest", "Local growing, repairs, and low-waste projects."),
            (3, "Creative Collective", "Interest", "Shared spaces and resources for student artists and makers."),
        ])
        if demo and not db.execute("SELECT 1 FROM users").fetchone():
            for email, name, admin in [
                ("admin@example.test", "Demo Admin", 1),
                ("maya@example.test", "Maya Chen", 0),
                ("sam@example.test", "Sam Rivera", 0),
            ]:
                db.execute("INSERT INTO users(email,name,password,admin) VALUES(?,?,?,?)",
                           (email, name, password_hash("DemoPass123!"), admin))
            db.executemany("INSERT INTO membership VALUES (?,?)",
                           [(2, 1), (2, 2), (2, 3), (3, 1), (3, 2)])
            db.executemany("""INSERT INTO projects(owner,community,title,description,goal,milestones,product,price)
                           VALUES (?,?,?,?,?,?,?,?)""", [
                (2, 1, "A garden for everyone", "Turn an unused corner of campus into a shared garden with accessible raised beds.", 50000,
                 "Build the beds, plant the first crops, and hold a community planting day.", "Starter seed kit", 1500),
                (3, 2, "Neighborhood repair café", "Give broken household items a second life at a volunteer-run monthly repair café.", 35000,
                 "Buy shared tools and run the first repair event.", "", 0),
                (2, 3, "The student print studio", "Help student artists share a small printmaking studio and put on their first exhibition.", 80000,
                 "Buy reusable supplies and host an open studio evening.", "First-edition art print", 2500),
            ])
            db.executemany("INSERT INTO contributions(user_id,project,amount,kind) VALUES (?,?,?,'donation')",
                           [(3, 1, 18500), (2, 2, 9500)])

def esc(value):
    return html.escape(str(value))

def money(cents):
    return f"${cents / 100:,.2f}"

def cents(value):
    try:
        amount = Decimal(value)
        if not amount.is_finite() or not 0 < amount <= 1_000_000 or amount * 100 != int(amount * 100):
            raise ValueError()
        return int(amount * 100)
    except (InvalidOperation, ValueError, OverflowError):
        raise InputError("Enter an amount from $0.01 to $1,000,000 with up to two decimal places.")

def score(value):
    return f"{value:.1f} / 5" if value is not None else "Awaiting ratings"

def input_field(label, name, value="", kind="text", required=True):
    return (f'<label>{esc(label)}<input name="{name}" type="{kind}" value="{esc(value)}"'
            f' {"required" if required else ""}></label>')

def area(label, name, value="", required=False):
    return (f'<label>{esc(label)}<textarea name="{name}" maxlength="2000"'
            f' {"required" if required else ""}>{esc(value)}</textarea></label>')

def stars():
    return '<label>Rating<select name="stars">' + "".join(f'<option>{n}</option>' for n in range(5,0,-1)) + '</select></label>'

class InputError(Exception):
    pass

class App(BaseHTTPRequestHandler):
    def do_GET(self):
        self.handle_request(False)

    def do_POST(self):
        self.handle_request(True)

    def handle_request(self, post):
        parsed = urlsplit(self.path)
        self.path_only = parsed.path.rstrip("/") or "/"
        self.query = parse_qs(parsed.query)
        if not post and self.path_only == "/style.css":
            return self.send_content(CSS, "text/css; charset=utf-8")
        with closing(connect()) as self.db, self.db:
            cookies = SimpleCookie(self.headers.get("Cookie", ""))
            token = cookies.get("cf_session")
            self.session = self.db.execute(
                "SELECT * FROM sessions WHERE token=? AND expires > CURRENT_TIMESTAMP",
                (token.value if token else "",)).fetchone()
            self.cookie = None
            if not self.session:
                self.make_session()
            self.user = self.db.execute("SELECT * FROM users WHERE id=?", (self.session["user_id"],)).fetchone()
            try:
                if post:
                    self.db.execute("BEGIN IMMEDIATE") if not self.db.in_transaction else None
                    self.submit()
                    return
                self.view()
            except InputError as error:
                self.db.rollback()
                if not self.db.execute("SELECT 1 FROM sessions WHERE token=?", (self.session["token"],)).fetchone():
                    self.make_session()
                self.page("Check your entry", f'<section class="panel"><h1>Check your entry</h1><p>{esc(error)}</p><a href="/">Back to projects</a></section>', 400)

    def make_session(self, user_id=None):
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.db.execute("DELETE FROM sessions WHERE expires <= CURRENT_TIMESTAMP")
        self.db.execute("INSERT INTO sessions(token,csrf,user_id) VALUES(?,?,?)", (token, csrf, user_id))
        self.session = self.db.execute("SELECT * FROM sessions WHERE token=?", (token,)).fetchone()
        self.cookie = f"cf_session={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=86400"
        if os.environ.get("COMMUNITYFUND_SECURE_COOKIE") == "1":
            self.cookie += "; Secure"

    def send_content(self, body, content_type="text/html; charset=utf-8", status=200, location=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if location:
            self.send_header("Location", location)
        if getattr(self, "cookie", None):
            self.send_header("Set-Cookie", self.cookie)
        self.end_headers()
        self.wfile.write(body)

    def go(self, location):
        self.db.commit()
        self.send_content(b"", status=303, location=location)

    def page(self, title, content, status=200):
        account = '<a href="/login">Log in</a><a class="button" href="/register">Sign up</a>'
        if self.user:
            admin = '<a href="/admin">Admin</a>' if self.user["admin"] else ""
            account = f'{admin}<a href="/profile">My profile</a>{self.form("/logout", "", "Log out")}'
        body = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <title>{esc(title)} · CommunityFund</title><link rel="stylesheet" href="/style.css"></head>
        <body><header><div class="nav"><a class="brand" href="/">Community<span>Fund</span></a>
        <nav aria-label="Main"><a href="/">Explore</a><a href="/communities">Communities</a>{account}</nav>
        </div></header><main>{content}</main><footer>CommunityFund · CSC309 class demo</footer></body></html>"""
        self.db.commit()
        self.send_content(body.encode(), status=status)

    def form(self, action, fields, label):
        return (f'<form action="{action}" method="post"><input type="hidden" name="csrf" '
                f'value="{self.session["csrf"]}">{fields}<button>{esc(label)}</button></form>')

    def member(self, community):
        return bool(self.user and self.db.execute("SELECT 1 FROM membership WHERE user_id=? AND community_id=?",
                                                  (self.user["id"], community)).fetchone())

    def project(self, project_id):
        return self.db.execute("SELECT * FROM project_totals WHERE id=?", (project_id,)).fetchone()

    def require_user(self):
        if not self.user:
            raise InputError("Log in to continue.")

    def require_member(self, community):
        self.require_user()
        if not self.member(community):
            raise InputError("Join this community to participate.")

    def rows(self, sql, params=()):
        return self.db.execute(sql, params).fetchall()

    def one(self, sql, params=()):
        return self.db.execute(sql, params).fetchone()

    def view(self):
        path = self.path_only
        if path == "/":
            return self.explore()
        if path in ("/login", "/register"):
            signup = path == "/register"
            title = "Create an account" if signup else "Log in"
            fields = input_field("Display name", "name") if signup else ""
            fields += input_field("Email", "email", kind="email") + input_field("Password", "password", kind="password")
            return self.page(title, f'<section class="panel narrow"><h1>{title}</h1>{self.form(path, fields, title)}</section>')
        if path == "/communities":
            return self.communities()
        if path in ("/new", "/profile") and not self.user:
            return self.go("/login")
        if path == "/new":
            return self.new_project()
        if path == "/profile":
            return self.profile(self.user["id"])
        if path == "/admin":
            return self.admin()
        for prefix, handler in [("/project/", self.project_view), ("/community/", self.community_view),
                                ("/member/", self.profile)]:
            suffix = path.removeprefix(prefix)
            if path.startswith(prefix) and suffix.isascii() and suffix.isdigit() and len(suffix) < 19:
                return handler(int(suffix))
        return self.missing()

    def missing(self):
        return self.page("Page not found", '<h1>Page not found</h1><a href="/">Explore projects</a>', 404)

    def explore(self):
        projects = self.rows("SELECT * FROM project_totals ORDER BY created DESC,id DESC")
        search = self.query.get("q", [""])[0].strip()
        community = self.query.get("community", [""])[0]
        projects = [p for p in projects if search.casefold() in (p["title"] + " " + p["description"]).casefold()
                    and (not community or str(p["community"]) == community)]
        choices = '<option value="">All communities</option>'
        for c in self.rows("SELECT * FROM communities ORDER BY name"):
            selected = "selected" if str(c["id"]) == community else ""
            choices += f'<option value="{c["id"]}" {selected}>{esc(c["name"])}</option>'
        filters = (f'<form class="filters" action="/"><label>Search projects<input name="q" value="{esc(search)}" '
                   f'placeholder="Try garden or studio"></label><label>Community<select name="community">{choices}</select></label>'
                   '<button>Search</button></form>')
        cards = "".join(self.card(p) for p in projects) or '<p>No projects match your search.</p>'
        return self.page("Explore", f"""<section class="hero"><div>
            <h1>Good things grow<br>together.</h1>
            <p>Discover local ideas and help your communities bring them to life.</p>
            <div class="actions"><a class="button" href="/new">Start a project</a>
            <a class="button secondary" href="/communities">Find a community</a></div></div>
            <div class="art" aria-hidden="true"><i></i><i></i><i></i><i></i></div></section>
            <section><h2>Explore projects</h2>{filters}<div class="grid">{cards}</div></section>""")

    def progress(self, p):
        return (f'<progress aria-label="Funding progress" value="{min(p["raised"],p["goal"])}" max="{p["goal"]}"></progress>'
                f'<p class="funding"><strong>{money(p["raised"])} raised</strong> <span>of {money(p["goal"])}</span></p>')

    def card(self, p):
        return (f'<article class="card"><div class="stripe theme{p["community"] % 3}"></div><div class="card-body">'
                f'<p class="category">{esc(p["community_name"])}</p>'
                f'<h3><a href="/project/{p["id"]}">{esc(p["title"])}</a></h3>'
                f'<p>{esc(p["description"][:150])}{"…" if len(p["description"]) > 150 else ""}</p>'
                f'{self.progress(p)}</div></article>')

    def communities(self):
        cards = ""
        for c in self.rows("SELECT * FROM communities ORDER BY name"):
            cards += (f'<article class="panel"><p class="category">{esc(c["kind"])}</p>'
                      f'<h2><a href="/community/{c["id"]}">{esc(c["name"])}</a></h2>'
                      f'<p>{esc(c["description"])}</p></article>')
        return self.page("Communities", f'<h1>Communities</h1><div class="grid">{cards}</div>')

    def community_view(self, cid):
        c = self.one("SELECT * FROM communities WHERE id=?", (cid,))
        if not c:
            return self.missing()
        tools = '<a href="/login">Log in to join this community</a>'
        if self.user:
            tools = self.form(f"/join/{cid}", "", "Join community")
        if self.member(cid):
            peers = self.rows("""SELECT u.id,u.name FROM users u JOIN membership m ON u.id=m.user_id
                                 WHERE m.community_id=? AND u.id<>? ORDER BY u.name""", (cid,self.user["id"]))
            links = ", ".join(f'<a href="/member/{u["id"]}">{esc(u["name"])}</a>' for u in peers)
            posts = self.rows("""SELECT u.name,p.* FROM posts p JOIN users u ON u.id=p.user_id
                                 WHERE p.community=? ORDER BY p.id DESC LIMIT 50""", (cid,))
            discussion = "".join(f'<article class="entry"><strong>{esc(p["name"])}</strong><p>{esc(p["body"])}</p></article>' for p in posts)
            tools = (f'<h2>Your community connections</h2><p>{links or "Your connections appear as other members join."}</p>'
                     f'<h2>Community discussion</h2>{self.form(f"/post/{cid}",area("Message","body",required=True),"Post message")}'
                     f'{discussion}')
        projects = "".join(self.card(p) for p in self.rows("SELECT * FROM project_totals WHERE community=? ORDER BY id DESC", (cid,)))
        return self.page(c["name"], f'<h1>{esc(c["name"])}</h1><p>{esc(c["description"])}</p>'
                         f'<section class="panel">{tools}</section><h2>Community projects</h2>'
                         f'<div class="grid">{projects or "<p>No projects yet.</p>"}</div>')

    def new_project(self):
        choices = self.rows("""SELECT c.* FROM communities c JOIN membership m ON c.id=m.community_id
                               WHERE m.user_id=? ORDER BY c.name""", (self.user["id"],))
        if not choices:
            return self.page("Start a project", '<h1>Start a project</h1><p>Join a community before posting a project.</p>'
                             '<a class="button" href="/communities">Browse communities</a>')
        options = "".join(f'<option value="{c["id"]}">{esc(c["name"])}</option>' for c in choices)
        fields = (input_field("Project title","title") + f'<label>Community<select name="community">{options}</select></label>'
                  + area("Description","description",required=True) + input_field("Funding goal (USD)","goal")
                  + area("Milestones","milestones") + input_field("Product name","product",required=False)
                  + input_field("Product price (USD)","price",required=False))
        return self.page("Start a project", f'<section class="panel narrow"><h1>Start a project</h1>'
                         f'{self.form("/new",fields,"Publish project")}</section>')

    def project_view(self, pid):
        p = self.project(pid)
        if not p:
            return self.missing()
        state = "Completed" if p["completed"] else "Goal reached" if p["funded"] else "Raising funds"
        owner = self.user and self.user["id"] == p["owner"]
        actions = '<p><a href="/login">Log in</a> to participate.</p>'
        if self.user and not self.member(p["community"]):
            actions = f'<p><a href="/community/{p["community"]}">Join this community</a> to participate.</p>'
        if self.member(p["community"]):
            actions = ""
            if not owner:
                if not p["completed"]:
                    fields = input_field("Donation amount (USD)","amount")
                    actions = '<p class="muted">Class demo. Contributions are simulated.</p>'
                    actions += self.form(f"/donate/{pid}",fields,"Record demo donation")
                    if p["product"]:
                        actions += self.form(f"/buy/{pid}","",f"Record demo preorder · {money(p['price'])}")
                review = self.one("SELECT * FROM reviews WHERE project=? AND user_id=?", (pid,self.user["id"]))
                rating = stars()
                if review:
                    rating = rating.replace(f'<option>{review["stars"]}</option>', f'<option selected>{review["stars"]}</option>')
                actions += '<h3>Project review</h3>' + self.form(f"/review/{pid}",
                    rating + area("Testimonial","body",review["body"] if review else ""), "Save review")
            if owner and p["funded"] and not p["completed"]:
                actions = self.form(f"/complete/{pid}", "", "Mark project complete")
        reviews = "".join(f'<article class="entry"><strong>{esc(r["name"])} · {r["stars"]}/5</strong><p>{esc(r["body"])}</p></article>'
                          for r in self.rows("""SELECT u.name,r.* FROM reviews r JOIN users u ON u.id=r.user_id
                                               WHERE r.project=? ORDER BY u.name""", (pid,)))
        product = (f'<h2>Product</h2><p>{esc(p["product"])} · {money(p["price"])}. '
                   'The creator can fulfill preorders after successful completion.</p>') if p["product"] else ""
        milestones = f'<h2>Milestones</h2><p class="preserve">{esc(p["milestones"])}</p>' if p["milestones"] else ""
        return self.page(p["title"], f'<section class="detail"><article class="panel"><p class="category">'
                         f'<a href="/community/{p["community"]}">{esc(p["community_name"])}</a> · {state}</p>'
                         f'<h1>{esc(p["title"])}</h1><p>By <a href="/member/{p["owner"]}">{esc(p["owner_name"])}</a>'
                         f' · {score(p["score"])}</p><p class="preserve">{esc(p["description"])}</p>'
                         f'{milestones}{product}<h2>Testimonials</h2>{reviews or "<p>No testimonials yet.</p>"}</article>'
                         f'<aside class="panel"><h2>Funding</h2>{self.progress(p)}{actions}</aside></section>')

    def profile(self, uid):
        user = self.one("SELECT * FROM users WHERE id=?", (uid,))
        if not user:
            return self.missing()
        mine = self.user and self.user["id"] == uid
        groups = self.rows("""SELECT c.* FROM communities c JOIN membership m ON m.community_id=c.id
                              WHERE m.user_id=? ORDER BY c.name""", (uid,))
        memberships = ", ".join(f'<a href="/community/{c["id"]}">{esc(c["name"])}</a>' for c in groups)
        reputation = {r["role"]: r["score"] for r in self.rows(
            "SELECT role,AVG(stars) score FROM ratings WHERE target=? GROUP BY role", (uid,))}
        actions = ""
        if mine:
            fields = input_field("Display name","name",user["name"])
            fields += "".join(area(label,name,user[name]) for label,name in
                              [("Bio","bio"),("Professional skills","skills"),("Interests","interests")])
            actions = '<h2>Edit profile</h2>' + self.form("/profile",fields,"Save profile")
            history = self.rows("""SELECT c.*,p.title,p.completed FROM contributions c JOIN projects p
                                   ON p.id=c.project WHERE c.user_id=? ORDER BY c.id DESC""", (uid,))
            if history:
                actions += '<h2>Your contributions</h2><ul>' + "".join(
                    f'<li><a href="/project/{row["project"]}">{esc(row["title"])}</a> · {money(row["amount"])} · '
                    + ("Donation" if row["kind"] == "donation" else
                       "Preorder ready for creator fulfillment" if row["completed"] else "Preorder awaiting completion")
                    + '</li>' for row in history) + '</ul>'
            orders = self.rows("""SELECT p.title,p.completed,u.name,c.amount FROM contributions c
                                  JOIN projects p ON p.id=c.project JOIN users u ON u.id=c.user_id
                                  WHERE p.owner=? AND c.kind='product' ORDER BY c.id DESC""", (uid,))
            if orders:
                actions += '<h2>Preorders for your projects</h2><ul>' + "".join(
                    f'<li>{esc(order["title"])} · {esc(order["name"])} · {money(order["amount"])} · '
                    + ("Ready for fulfillment" if order["completed"] else "Awaiting completion")
                    + '</li>' for order in orders) + '</ul>'
        elif self.user and any(self.member(c["id"]) for c in groups):
            for role, table, column in [("funder","contributions","user_id"),("initiator","projects","owner")]:
                if self.one(f"SELECT 1 FROM {table} WHERE {column}=?", (uid,)):
                    actions += self.form(f"/rate-{role}/{uid}", stars(), f"Rate as {role}")
        projects = "".join(self.card(p) for p in self.rows("SELECT * FROM project_totals WHERE owner=? ORDER BY id DESC", (uid,)))
        return self.page(user["name"], f'<section class="panel"><h1>{esc(user["name"])}</h1>'
                         f'<p class="preserve">{esc(user["bio"])}</p><p><strong>Skills</strong> {esc(user["skills"]) or "—"}</p>'
                         f'<p><strong>Interests</strong> {esc(user["interests"]) or "—"}</p>'
                         f'<p><strong>Communities</strong> {memberships or "—"}</p>'
                         f'<p><strong>Funder reputation</strong> {score(reputation.get("funder"))}</p>'
                         f'<p><strong>Initiator reputation</strong> {score(reputation.get("initiator"))}</p>'
                         f'{actions}</section><h2>Projects</h2><div class="grid">{projects or "<p>No projects yet.</p>"}</div>')

    def admin(self):
        if not self.user or not self.user["admin"]:
            return self.page("Access denied", '<h1>Administrator access required</h1>', 403)
        stats = self.one("""SELECT COUNT(*) total,COUNT(funded) funded,
                            AVG(julianday(funded)-julianday(created)) days FROM projects""")
        totals = self.one("SELECT COUNT(*) count,COALESCE(SUM(amount),0) volume FROM contributions")
        days = f'{stats["days"]:.2f}' if stats["days"] is not None else "—"
        tiles = [("Published projects", stats["total"]), ("Projects funded", stats["funded"]),
                 ("Average days to reach goal", days), ("Contributions", totals["count"]),
                 ("Total simulated funding", money(totals["volume"])),
                 ("Registered users", self.one("SELECT COUNT(*) n FROM users")["n"])]
        cards = "".join(f'<article class="panel"><p>{label}</p><strong class="stat">{value}</strong></article>' for label,value in tiles)
        return self.page("Admin dashboard", f'<h1>Admin dashboard</h1><div class="grid">{cards}</div>')

    def field(self, key, maximum=2000, required=True):
        value = self.fields.get(key, [""])[0].strip()
        if (required and not value) or len(value) > maximum:
            raise InputError(f"Check the {key} field.")
        return value

    def submit(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 24000:
                raise ValueError()
            self.fields = parse_qs(self.rfile.read(size).decode("utf-8"), max_num_fields=30)
        except (ValueError, UnicodeError):
            raise InputError("The form could not be read.")
        if not hmac.compare_digest(self.field("csrf", 100).encode(), self.session["csrf"].encode()):
            raise InputError("This form has expired. Open it again and retry.")
        path = self.path_only
        if path in ("/login", "/register"):
            return self.authenticate(path == "/register")
        self.require_user()
        uid = self.user["id"]
        if path == "/logout":
            self.db.execute("DELETE FROM sessions WHERE token=?", (self.session["token"],))
            self.make_session()
            return self.go("/")
        if path == "/profile":
            self.db.execute("UPDATE users SET name=?,bio=?,skills=?,interests=? WHERE id=?",
                            (self.field("name",80),self.field("bio",required=False),
                             self.field("skills",required=False),self.field("interests",required=False),uid))
            return self.go("/profile")
        if path == "/new":
            raw_community = self.field("community",18)
            if not raw_community.isascii() or not raw_community.isdigit():
                raise InputError("Choose an available community.")
            community = int(raw_community)
            self.require_member(community)
            product, price = self.field("product",120,False), self.field("price",24,False)
            if bool(product) != bool(price):
                raise InputError("Set both a product name and a price, or leave both blank.")
            cursor = self.db.execute("""INSERT INTO projects(owner,community,title,description,goal,milestones,product,price)
                                     VALUES (?,?,?,?,?,?,?,?)""",
                                     (uid,community,self.field("title",100),self.field("description"),
                                      cents(self.field("goal",24)),self.field("milestones",required=False),
                                      product,cents(price) if price else 0))
            return self.go(f"/project/{cursor.lastrowid}")
        action, _, target = path.lstrip("/").partition("/")
        if not target.isascii() or not target.isdigit() or len(target) > 18:
            return self.missing()
        target = int(target)
        if action in ("join","post"):
            if not self.one("SELECT 1 FROM communities WHERE id=?", (target,)):
                return self.missing()
            if action == "join":
                self.db.execute("INSERT OR IGNORE INTO membership VALUES (?,?)", (uid,target))
            else:
                self.require_member(target)
                self.db.execute("INSERT INTO posts(community,user_id,body) VALUES (?,?,?)",
                                (target,uid,self.field("body")))
            return self.go(f"/community/{target}")
        if action in ("rate-funder","rate-initiator"):
            role = action.removeprefix("rate-")
            table, column = ("contributions","user_id") if role == "funder" else ("projects","owner")
            shared = self.one("""SELECT 1 FROM membership a JOIN membership b USING(community_id)
                                 WHERE a.user_id=? AND b.user_id=?""", (uid,target))
            if target == uid or not shared or not self.one(f"SELECT 1 FROM {table} WHERE {column}=?", (target,)):
                raise InputError("You can rate eligible members who share a community with you.")
            self.db.execute("""INSERT INTO ratings VALUES (?,?,?,?) ON CONFLICT(author,target,role)
                              DO UPDATE SET stars=excluded.stars""", (uid,target,role,self.rating()))
            return self.go(f"/member/{target}")
        p = self.project(target)
        if not p or action not in ("complete","review","donate","buy"):
            return self.missing()
        self.require_member(p["community"])
        if action == "complete":
            if p["owner"] != uid or not p["funded"] or p["completed"]:
                raise InputError("Only the creator can complete a project that has reached its goal.")
            self.db.execute("UPDATE projects SET completed=CURRENT_TIMESTAMP WHERE id=?", (target,))
        elif p["owner"] == uid:
            raise InputError("You can only fund or review another member’s project.")
        elif action == "review":
            self.db.execute("""INSERT INTO reviews VALUES (?,?,?,?) ON CONFLICT(project,user_id)
                              DO UPDATE SET stars=excluded.stars,body=excluded.body""",
                            (target,uid,self.rating(),self.field("body",required=False)))
        else:
            if p["completed"] or (action == "buy" and not p["price"]):
                raise InputError("This contribution option is unavailable.")
            kind = "product" if action == "buy" else "donation"
            amount = p["price"] if action == "buy" else cents(self.field("amount",24))
            self.db.execute("INSERT INTO contributions(user_id,project,amount,kind) VALUES (?,?,?,?)",
                            (uid,target,amount,kind))
            if not p["funded"] and p["raised"] + amount >= p["goal"]:
                self.db.execute("UPDATE projects SET funded=CURRENT_TIMESTAMP WHERE id=?", (target,))
        return self.go(f"/project/{target}")

    def rating(self):
        value = self.field("stars",1)
        if value not in ("1","2","3","4","5"):
            raise InputError("Choose a rating from 1 to 5.")
        return int(value)

    def authenticate(self, register):
        email = self.field("email",254).lower()
        password = self.fields.get("password", [""])[0]
        if not password or len(password) > 128:
            raise InputError("Use a password between 1 and 128 characters.")
        user = self.one("SELECT * FROM users WHERE email=?", (email,))
        if register:
            if email.count("@") != 1 or not all(email.split("@")) or any(ch.isspace() for ch in email):
                raise InputError("Enter a valid email address.")
            if len(password) < 8:
                raise InputError("Use at least eight characters in your password.")
            if user:
                raise InputError("This email is already registered.")
            cursor = self.db.execute("INSERT INTO users(email,name,password) VALUES(?,?,?)",
                                     (email,self.field("name",80),password_hash(password)))
            uid = cursor.lastrowid
        else:
            if not user or not hmac.compare_digest(user["password"], password_hash(password,user["password"].split(":")[0])):
                raise InputError("Email or password is incorrect.")
            uid = user["id"]
        self.db.execute("DELETE FROM sessions WHERE token=?", (self.session["token"],))
        self.make_session(uid)
        return self.go("/communities" if register else "/")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run the CommunityFund class project.")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--demo", action="store_true", help="Seed demo accounts and projects in an empty database.")
    args = parser.parse_args()
    initialize(args.demo)
    with ThreadingHTTPServer(("127.0.0.1", args.port), App) as server:
        print(f"CommunityFund · http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
