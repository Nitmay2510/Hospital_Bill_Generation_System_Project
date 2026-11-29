import mysql.connector
import socket
import os
from urllib.parse import urlparse, parse_qs, quote
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8000
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
QR_DIR = os.path.join(BASE_DIR, "static", "qr")
os.makedirs(QR_DIR, exist_ok=True)

try:
    import qrcode
    QR_OK = True
except ImportError:
    QR_OK = False   # QR library na ho to bill page pe direct link dikhayenge


# ---------------- Database ----------------
def db():
    return mysql.connector.connect(
        host="localhost",
        user="root",
        password="root",            # <-- apna MySQL password daal do
        database="citycare_hospital"
    )


def run(query, params=None, fetch=False, last_id=False):
    con = db()
    cur = con.cursor()
    cur.execute(query, params or ())
    data = cur.fetchall() if fetch else None
    if last_id:
        data = cur.lastrowid
    con.commit()
    con.close()
    return data


# ---------------- Logic ----------------
def auto_assign_doctor(disease):
    """Disease ke according specialist doctor allot karo.
       Match na mile to General doctor fallback."""
    rows = run("SELECT doctor_id FROM doctor "
               "WHERE LOWER(specialization) LIKE %s LIMIT 1",
               (f"%{disease.lower()}%",), fetch=True)
    if rows:
        return rows[0][0]
    rows = run("SELECT doctor_id FROM doctor "
               "WHERE LOWER(specialization)='general' LIMIT 1", fetch=True)
    return rows[0][0] if rows else None


def allot_room():
    """Sirf IPD patients ke liye available room allot karo."""
    rows = run("SELECT room_id, room_number FROM room "
               "WHERE occupied=FALSE ORDER BY room_id LIMIT 1", fetch=True)
    if not rows:
        return None, None
    rid, rno = rows[0]
    run("UPDATE room SET occupied=TRUE WHERE room_id=%s", (rid,))
    return rid, rno


def generate_bill(patient_id):
    """Bill calculate karke BILL table mein save karo."""
    doc = run("SELECT d.fee FROM patient p JOIN doctor d "
              "ON p.doctor_id=d.doctor_id WHERE p.patient_id=%s",
              (patient_id,), fetch=True)
    doctor_fee = float(doc[0][0]) if doc else 0

    s = run("SELECT COALESCE(SUM(sv.price),0) FROM patient_service ps "
            "JOIN service sv ON ps.service_id=sv.service_id "
            "WHERE ps.patient_id=%s", (patient_id,), fetch=True)
    services_total = float(s[0][0])

    m = run("SELECT COALESCE(SUM(md.price*pm.quantity),0) "
            "FROM patient_medicine pm JOIN medicine md "
            "ON pm.medicine_id=md.medicine_id WHERE pm.patient_id=%s",
            (patient_id,), fetch=True)
    medicines_total = float(m[0][0])

    room_total = 0
    r = run("SELECT r.price_per_day, DATEDIFF(CURDATE(), DATE(p.reg_date))+1 "
            "FROM patient p JOIN room r ON p.room_id=r.room_id "
            "WHERE p.patient_id=%s AND p.patient_type='IPD'",
            (patient_id,), fetch=True)
    if r:
        room_total = float(r[0][0]) * int(r[0][1])

    grand = doctor_fee + services_total + medicines_total + room_total
    run("DELETE FROM bill WHERE patient_id=%s", (patient_id,))
    run("INSERT INTO bill (patient_id, doctor_fee, services_total, "
        "medicines_total, room_total, grand_total) "
        "VALUES (%s,%s,%s,%s,%s,%s)",
        (patient_id, doctor_fee, services_total, medicines_total,
         room_total, grand))
    run("UPDATE patient SET status='Discharged' WHERE patient_id=%s",
        (patient_id,))
    return grand


def lan_ip():
    """Same-network ke liye apna LAN IP detect karo."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
    except Exception:
        ip = "127.0.0.1"
    finally:
        s.close()
    return ip


def make_qr(patient_id):
    """Bill URL ka QR PNG banao -> static/qr/bill_<id>.png"""
    if not QR_OK:
        return None
    url = f"http://{lan_ip()}:{PORT}/mobile/bill/{patient_id}"
    img = qrcode.make(url)
    path = os.path.join(QR_DIR, f"bill_{patient_id}.png")
    img.save(path)
    return f"/static/qr/bill_{patient_id}.png"


# ---------------- HTML ----------------
PAGE = """<!DOCTYPE html><html><head>
<meta charset='utf-8'><title>Hospital Billing System</title>
<link rel='stylesheet' href='/style.css?v=6'></head><body>
<nav><h2>🏥 CityCare Hospital</h2>
<a href='/'>Home</a><a href='/register'>New Patient</a>
<a href='/patients'>Patients</a><a href='/payments'>Payments</a></nav><div class='box'>{}</div>
</body></html>"""


# ---------------- Embedded CSS (file dependency khatam) ----------------
def _load_css():
    # root folder YA static folder — dono jagah se try karo
    for cand in ("static/style.css", "style.css"):
        try:
            with open(os.path.join(BASE_DIR, cand), encoding="utf-8") as f:
                return f.read()
        except Exception:
            continue
    return ""

STYLE_CSS = _load_css()

SERVICE_OPTIONS = lambda: "".join(
    f"<option value='{r[0]}'>{r[1]} - ₹{r[2]}</option>"
    for r in run("SELECT service_id, service_name, price FROM service ORDER BY service_name", fetch=True))

MED_OPTIONS = lambda disease: "".join(
    f"<option value='{r[0]}'>{r[1]} - ₹{r[2]}</option>"
    for r in run("SELECT medicine_id, medicine_name, price FROM medicine "
                 "WHERE LOWER(disease) LIKE %s ORDER BY medicine_name",
                 (f"%{disease.lower()}%",), fetch=True))


def home():
    stats = run("SELECT "
        "(SELECT COUNT(*) FROM patient),"
        "(SELECT COUNT(*) FROM doctor),"
        "(SELECT COUNT(*) FROM service),"
        "(SELECT COUNT(*) FROM bill)", fetch=True)[0]
    body = f"""<h1>Welcome 👋</h1>
    <div class='cards'>
      <div class='card'><b>{stats[0]}</b><span>Patients</span></div>
      <div class='card'><b>{stats[1]}</b><span>Doctors</span></div>
      <div class='card'><b>{stats[2]}</b><span>Services</span></div>
      <div class='card'><b>{stats[3]}</b><span>Bills Generated</span></div>
    </div>
    <p class='hint'>📱 Same Wi-Fi pe phone se kholne ke liye:
       <b>http://{lan_ip()}:{PORT}</b></p>"""
    return PAGE.format(body)


def reg_form(msg=""):
    doc_opts = "".join(f"<option value='{r[0]}'>{r[1]} ({r[2]})</option>"
        for r in run("SELECT doctor_id, doctor_name, specialization FROM doctor", fetch=True))
    body = f"""<h1>Patient Registration</h1><p class='ok'>{msg}</p>
    <form method='post' action='/register'>
      <input name='name' placeholder='Patient Name' required>
      <input name='age' type='number' placeholder='Age' required>
      <select name='gender'><option>Male</option><option>Female</option><option>Other</option></select>
      <input name='mobile' placeholder='Mobile Number (unique)' required>
      <input name='disease' placeholder='Symptoms / Disease (e.g. Fever, Heart)' required>
      <select name='ptype'>
        <option value='OPD'>OPD (daily checkup - NO room)</option>
        <option value='IPD'>IPD (admit - room needed)</option>
      </select>
      <button>Register & Allot Doctor</button>
    </form>"""
    return PAGE.format(body)


def patients_list():
    rows = run("""SELECT p.patient_id, p.patient_name, p.age, p.gender,
        p.mobile, p.disease, p.patient_type, d.doctor_name, p.status
        FROM patient p LEFT JOIN doctor d ON p.doctor_id=d.doctor_id
        ORDER BY p.patient_id DESC""", fetch=True)
    tr = "".join(
        f"<tr><td>{r[0]}</td><td>{r[1]}</td><td>{r[2]}</td><td>{r[3]}</td>"
        f"<td>{r[4]}</td><td>{r[5]}</td><td>{r[6]}</td><td>{r[7]}</td>"
        f"<td>{r[8]}</td>"
        f"<td><a class='btn' href='/patient/{r[0]}'>Manage</a></td></tr>"
        for r in rows)
    body = f"""<h1>Patients</h1><table>
      <tr><th>ID</th><th>Name</th><th>Age</th><th>Gender</th><th>Mobile</th>
      <th>Disease</th><th>Type</th><th>Doctor</th><th>Status</th><th></th></tr>{tr}
    </table>"""
    return PAGE.format(body)


def patient_detail(pid, msg=""):
    p = run("""SELECT p.patient_name, p.age, p.gender, p.mobile, p.disease,
        p.patient_type, d.doctor_name, d.specialization, d.fee, r.room_number, p.status
        FROM patient p
        LEFT JOIN doctor d ON p.doctor_id=d.doctor_id
        LEFT JOIN room r   ON p.room_id=r.room_id
        WHERE p.patient_id=%s""", (pid,), fetch=True)
    if not p:
        return PAGE.format("<h1>Patient not found</h1>")
    p = p[0]

    used = run("""SELECT sv.service_name, sv.price FROM patient_service ps
        JOIN service sv ON ps.service_id=sv.service_id WHERE ps.patient_id=%s""",
        (pid,), fetch=True)
    used_html = "".join(f"<li>{u[0]} - ₹{u[1]}</li>" for u in used) or "<li>None</li>"

    meds = run("""SELECT md.medicine_name, pm.quantity, md.price FROM patient_medicine pm
        JOIN medicine md ON pm.medicine_id=md.medicine_id WHERE pm.patient_id=%s""",
        (pid,), fetch=True)
    meds_html = "".join(f"<li>{m[0]} x{m[1]} - ₹{m[2]}</li>" for m in meds) or "<li>None</li>"

    room_line = f"Room: <b>{p[9]}</b>" if p[9] else \
        ("Room: <b>Not allotted (OPD)</b>" if p[5] == "OPD" else "Room: <b>None available</b>")

    med_opts = MED_OPTIONS(p[4]) or "<option value=''>No medicine for this disease</option>"

    body = f"""<h1>{p[0]} <small>({p[5]})</small></h1><p class='ok'>{msg}</p>
    <div class='info'>
      <p>Age: <b>{p[1]}</b> | Gender: <b>{p[2]}</b> | Mobile: <b>{p[3]}</b></p>
      <p>Disease: <b>{p[4]}</b> | Allotted Doctor: <b>{p[6]}</b> ({p[7]}, ₹{p[8]})</p>
      <p>{room_line} | Status: <b>{p[10]}</b></p>
    </div>
    <div class='row'>
      <div><h3>➕ Add Service (consumed)</h3>
        <form method='post' action='/patient/{pid}/service'>
          <select name='service_id'>{SERVICE_OPTIONS()}</select>
          <button>Add Service</button></form></div>
      <div><h3>💊 Give Medicine (by disease)</h3>
        <form method='post' action='/patient/{pid}/medicine'>
          <select name='medicine_id'>{med_opts}</select>
          <input name='qty' type='number' value='1' min='1' style='width:70px'>
          <button>Give Medicine</button></form></div>
    </div>
    <div class='row'>
      <div><h3>Services used</h3><ul>{used_html}</ul></div>
      <div><h3>Medicines given</h3><ul>{meds_html}</ul></div>
    </div>
    <form method='post' action='/patient/{pid}/bill'>
      <button class='big'>🧾 Generate Bill & Discharge</button></form>"""
    return PAGE.format(body)


def bill_page(pid):
    b = run("""SELECT p.patient_name, p.mobile, b.bill_id, b.doctor_fee, b.services_total,
        b.medicines_total, b.room_total, b.grand_total, b.payment_status, b.bill_date
        FROM bill b JOIN patient p ON b.patient_id=p.patient_id
        WHERE b.patient_id=%s""", (pid,), fetch=True)
    if not b:
        return PAGE.format("<h1>No bill yet</h1>")
    b = b[0]
    qr = make_qr(pid)
    if qr:
        qr_html = f"""<div class='qr'><img src='{qr}' width='160'>
            <p>📱 Scan karke phone pe bill dekho<br>
            (phone same Wi-Fi / network mein ho)</p></div>"""
    else:
        qr_html = f"""<p class='hint'>QR ke liye: <code>pip install qrcode[pil]</code><br>
            Phone se kholo: <b>http://{lan_ip()}:{PORT}/mobile/bill/{pid}</b></p>"""

    # ---- PAYMENT SECTION: aapka fixed UPI QR + Paid/Pending ----
    if b[8] == 'Paid':
        payment_html = "<div class='paid-badge'>✅ PAYMENT PAID</div>"
    else:
        qr_path = None
        for cand in ("static/my_qr.png", "my_qr.png"):
            p = os.path.join(BASE_DIR, cand)
            if os.path.exists(p):
                qr_path = "/" + cand.replace("\\", "/")
                break
        qr_img = (f"<img src='{qr_path}' width='180' style='border-radius:12px'>"
                  if qr_path else
                  "<p class='hint'>Apna UPI QR yahan save karo: <code>static/my_qr.png</code></p>")
        payment_html = f"""<div class='pay-box'>
          <h3>💳 Payment - <span class='pending-badge'>PENDING ₹{b[7]}</span></h3>
          <p>Patient is QR se pay kare (same amount ₹{b[7]}):</p>
          <div class='qr'>{qr_img}</div>
          <form method='post' action='/bill/{pid}/pay'>
            <button class='big'>✅ Payment Received - Mark as Paid</button>
          </form>
          <a class='btn' style='background:#ffc107;color:#5a4300;box-shadow:none'
             href='/payments'>⏳ Payment Pending — baad mein karein</a>
        </div>"""

    # ---- WHATSAPP SHARE: full bill format + payment QR kisi aur ko bhejo ----
    d = run("""SELECT p.disease, p.patient_type, b.doctor_fee, b.services_total,
        b.medicines_total, b.room_total, b.grand_total, b.bill_date
        FROM bill b JOIN patient p ON b.patient_id=p.patient_id
        WHERE b.patient_id=%s""", (pid,), fetch=True)[0]
    bill_txt = (
        "*🏥 CityCare Hospital - BILL*\n"
        "--------------------------\n"
        f"👤 Patient : {b[0]}\n"
        f"📱 Mobile  : {b[1]}\n"
        f"🩺 Disease : {d[0]} ({d[1]})\n"
        f"📅 Date    : {d[7]}\n"
        "--------------------------\n"
        f"💵 Doctor Fee : ₹{d[2]}\n"
        f"🧪 Services   : ₹{d[3]}\n"
        f"💊 Medicines  : ₹{d[4]}\n"
        f"🛏️ Room       : ₹{d[5]}\n"
        "--------------------------\n"
        f"*🧾 GRAND TOTAL: ₹{d[6]}*\n\n"
        f"📄 Full Bill  : http://{lan_ip()}:{PORT}/mobile/bill/{pid}\n"
        f"💳 Payment QR : http://{lan_ip()}:{PORT}/my_qr.png\n"
        "(QR scan karke payment kar sakte ho)")
    wa_link = "https://wa.me/?text=" + quote(bill_txt)
    js_text = bill_txt.replace("*", "")   # native share mein bhi readable format
    share_html = f"""<div class='share-box'>
      <h3>📲 Bill WhatsApp pe share karo</h3>
      <p>Patient ka relative/duusra banda bhi QR scan karke pay kar sakta hai:</p>
      <a class='btn' id='waShare' style='background:#25d366;box-shadow:0 4px 12px rgba(37,211,102,.35)'
         href='{wa_link}' target='_blank'>📤 Share on WhatsApp</a>
    </div>
    <script>
    (async () => {{
      try {{
        const r = await fetch('/my_qr.png');
        if (!r.ok) return;
        const f = new File([await r.blob()], 'payment_qr.png', {{type:'image/png'}});
        if (navigator.canShare && navigator.canShare({{files:[f]}})) {{
          const btn = document.getElementById('waShare');
          const fallback = btn.href;
          btn.onclick = async (e) => {{
            e.preventDefault();
            try {{ await navigator.share({{files:[f], title:'Hospital Bill', text:{js_text!r}}}); }}
            catch(err) {{ window.open(fallback, '_blank'); }}
          }};
        }}
      }} catch(e) {{}}
    }})();
    </script>"""

    body = f"""<h1>🧾 Bill - {b[0]}</h1>
    <p>Mobile: {b[1]} | Date: {b[9]}</p>
    <table>
      <tr><td>Doctor Consultation Fee</td><td>₹{b[3]}</td></tr>
      <tr><td>Services Total</td><td>₹{b[4]}</td></tr>
      <tr><td>Medicines Total</td><td>₹{b[5]}</td></tr>
      <tr><td>Room Charges (IPD)</td><td>₹{b[6]}</td></tr>
      <tr class='total'><td><b>GRAND TOTAL</b></td><td><b>₹{b[7]}</b></td></tr>
    </table>{qr_html}
    {payment_html}
    {share_html}
    <a class='btn' href='/patient/{pid}'>⬅ Back</a>"""
    return PAGE.format(body)


def mobile_bill_page(pid):
    """Phone ke liye halka, simple bill view (QR scan karke yehi khulta hai)."""
    b = run("""SELECT p.patient_name, p.mobile, p.disease,
        b.doctor_fee, b.services_total, b.medicines_total,
        b.room_total, b.grand_total, b.bill_date
        FROM bill b JOIN patient p ON b.patient_id=p.patient_id
        WHERE b.patient_id=%s""", (pid,), fetch=True)
    if not b:
        return PAGE.format("<h1>Bill nahi mila</h1>")
    b = b[0]
    return PAGE.format(f"""<div style='max-width:420px;margin:auto'>
      <h1>🧾 CityCare Hospital</h1><hr>
      <p><b>{b[0]}</b><br>{b[1]}<br>Problem: {b[2]}</p><hr>
      <table><tr><td>Doctor Fee</td><td>₹{b[3]}</td></tr>
      <tr><td>Services</td><td>₹{b[4]}</td></tr>
      <tr><td>Medicines</td><td>₹{b[5]}</td></tr>
      <tr><td>Room</td><td>₹{b[6]}</td></tr>
      <tr class='total'><td><b>TOTAL</b></td><td><b>₹{b[7]}</b></td></tr></table>
      <p class='hint'>Bill date: {b[8]}</p></div>""")


def payments_page():
    """Do sections: PENDING payments aur PAID payments."""
    def rows(status):
        return run("""SELECT b.bill_id, p.patient_name, p.mobile, b.grand_total,
            b.bill_date FROM bill b JOIN patient p ON b.patient_id=p.patient_id
            WHERE b.payment_status=%s ORDER BY b.bill_id DESC""", (status,), fetch=True)

    def table(rs, pay_btn):
        if not rs:
            return "<p class='hint'>Koi bill nahi hai.</p>"
        tr = ""
        for r in rs:
            btn = (f"<form method='post' action='/bill/{r[0]}/pay' style='margin:0'>"
                   f"<button>✅ Mark Paid</button></form>") if pay_btn else "✅"
            tr += (f"<tr><td>{r[0]}</td><td>{r[1]}</td><td>{r[2]}</td>"
                   f"<td>₹{r[3]}</td><td>{r[4]}</td><td>{btn}</td></tr>")
        return ("<table><tr><th>Bill ID</th><th>Patient</th><th>Mobile</th>"
                "<th>Amount</th><th>Date</th><th>Action</th></tr>" + tr + "</table>")

    pending = rows('Pending')
    paid = rows('Paid')
    pend_total = sum(float(r[3]) for r in pending)
    paid_total = sum(float(r[3]) for r in paid)
    body = f"""<h1>💰 Payments</h1>
    <div class='row'>
      <div><h3>⏳ Pending (₹{pend_total})</h3>{table(pending, True)}</div>
    </div>
    <div class='row'>
      <div><h3>✅ Paid (₹{paid_total})</h3>{table(paid, False)}</div>
    </div>"""
    return PAGE.format(body)


def paid_page(pid):
    """Payment success page - jese hi 'Mark as Paid' dabate hain, bill auto-print hota hai."""
    b = run("SELECT grand_total, patient_id FROM bill WHERE patient_id=%s", (pid,), fetch=True)
    amt = b[0][0] if b else 0
    return PAGE.format(f"""<h1>✅ Payment Received!</h1>
    <div class='paid-badge'>₹{amt} &nbsp;—&nbsp; PAID</div>
    <p style='margin-top:18px'>Bill print ho raha hai... (dialog nahi aaye to button dabao)</p>
    <script>
      window.onload = function() {{ setTimeout(function() {{ window.print(); }}, 400); }};
      function printAgain() {{ window.print(); }}
    </script>
    <button onclick='printAgain()' class='big'>🖨️ Print Bill Again</button>
    <a class='btn' href='/bill/{pid}'>🧾 Bill Page</a>
    <a class='btn' style='background:#0d6efd' href='/payments'>💰 Payments</a>""")


# ---------------- Server ----------------
class Handler(BaseHTTPRequestHandler):
    def send_page(self, html, code=200):
        data = html.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def file(self, path):
        if path.endswith(".css"):
            ctype = "text/css"
        elif path.endswith(".png"):
            ctype = "image/png"
        else:
            return self.send_page("<h1>404</h1>", 404)
        fp = os.path.join(BASE_DIR, path.lstrip("/"))
        with open(fp, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        path = u.path.rstrip("/") or "/"
        try:
            if path == "/":
                self.send_page(home())
            elif path == "/register":
                self.send_page(reg_form())
            elif path == "/patients":
                self.send_page(patients_list())
            elif path.startswith("/patient/") and path.count("/") == 2:
                self.send_page(patient_detail(int(path.split("/")[2])))
            elif path.startswith("/bill/"):
                self.send_page(bill_page(int(path.split("/")[2])))
            elif path == "/payments":
                self.send_page(payments_page())
            elif path.startswith("/paid/"):
                self.send_page(paid_page(int(path.split("/")[2])))
            elif path.startswith("/mobile/bill/"):
                self.send_page(mobile_bill_page(int(path.split("/")[3])))
            elif path == "/style.css":
                data = STYLE_CSS.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/css; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            elif path.endswith((".png", ".jpg", ".jpeg")):
                # root folder YA static folder — dono jagah se image serve karo
                rel = path.lstrip("/")
                fp = None
                for cand in (rel, os.path.join("static", rel)):
                    p = os.path.join(BASE_DIR, cand)
                    if os.path.isfile(p):
                        fp = p
                        break
                if fp:
                    ctype = ("image/png" if fp.endswith(".png")
                             else "image/jpeg")
                    with open(fp, "rb") as f:
                        data = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    self.send_page("<h1>404 - image not found</h1>", 404)
            elif path.startswith("/static/"):
                self.file(path)
            else:
                self.send_page("<h1>404</h1>", 404)
        except Exception as e:
            self.send_page(PAGE.format(f"<h1>Error</h1><p>{e}</p>"))

    def do_POST(self):
        u = urlparse(self.path)
        path = u.path.rstrip("/")
        length = int(self.headers.get("Content-Length", 0))
        form = parse_qs(self.rfile.read(length).decode())
        val = lambda k: form.get(k, [""])[0]
        try:
            if path == "/register":
                try:
                    doc_id = auto_assign_doctor(val("disease"))
                    room_id = None
                    room_msg = "OPD hai, room allot nahi hua. Doctor se consent -> medicine -> discharge."
                    if val("ptype") == "IPD":
                        room_id, rno = allot_room()
                        room_msg = f"Room {rno} allot ho gaya." if rno else "Koi room available nahi!"
                    pid = run("INSERT INTO patient (patient_name, age, gender, mobile, "
                              "disease, patient_type, doctor_id, room_id, status) "
                              "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'Admitted')",
                              (val("name"), val("age"), val("gender"), val("mobile"),
                               val("disease"), val("ptype"), doc_id, room_id), last_id=True)
                    self.send_page(PAGE.format(
                        f"<h1>✅ Registered (ID: {pid})</h1>"
                        f"<p class='ok'>{room_msg}</p>"
                        f"<a class='btn' href='/patient/{pid}'>Patient Dashboard ➜</a>"))
                except mysql.connector.IntegrityError:
                    self.send_page(reg_form("❌ Ye mobile number pehle se registered hai!"))

            elif path.endswith("/service"):
                pid = int(path.split("/")[2])
                run("INSERT INTO patient_service (patient_id, service_id) "
                    "VALUES (%s,%s)", (pid, val("service_id")))
                self.send_page(patient_detail(pid, "✅ Service add ho gayi"))

            elif path.endswith("/medicine"):
                pid = int(path.split("/")[2])
                run("INSERT INTO patient_medicine (patient_id, medicine_id, quantity) "
                    "VALUES (%s,%s,%s)", (pid, val("medicine_id"), val("qty")))
                self.send_page(patient_detail(pid, "✅ Medicine add ho gayi"))

            elif path.endswith("/bill"):
                pid = int(path.split("/")[2])
                generate_bill(pid)
                self.send_response(302)
                self.send_header("Location", f"/bill/{pid}")
                self.end_headers()

            elif path.endswith("/pay"):
                bid = int(path.split("/")[2])
                run("UPDATE bill SET payment_status='Paid' WHERE bill_id=%s", (bid,))
                prow = run("SELECT patient_id FROM bill WHERE bill_id=%s", (bid,), fetch=True)
                pid = prow[0][0] if prow else 0
                self.send_response(302)
                self.send_header("Location", f"/paid/{pid}")
                self.end_headers()
            else:
                self.send_page("<h1>404</h1>", 404)
        except Exception as e:
            self.send_page(PAGE.format(f"<h1>Error</h1><p>{e}</p>"))

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ip = lan_ip()
    print("=" * 55)
    print("  HOSPITAL BILLING MANAGEMENT SYSTEM chal raha hai!")
    print("=" * 55)
    print(f"  PC browser  : http://localhost:{PORT}")
    print(f"  Phone (QR)  : http://{ip}:{PORT}   <- same Wi-Fi pe")
    if not QR_OK:
        print("  (QR ke liye: pip install qrcode[pil])")
    print("=" * 55)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()