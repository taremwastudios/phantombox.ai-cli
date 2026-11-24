"""End-to-end verification of the Server Integrity Signature."""
import json
import sys
import threading
import urllib.request

sys.path.insert(0, "src")

from phantombox import server as srv

# Fresh config
cfg = srv.get_server_config()
cfg["users"] = {}
cfg["signature"] = {}
srv.save_server_config(cfg)

# 1. Status when nothing exists
st = srv.signature_status()
assert st["exists"] is False, st
print("PASS: fresh status -> no signature")

# 2. Create signature
ok, msg = srv.create_signature("hunter2hunter2")
assert ok, msg
assert srv.signature_exists()
assert srv.verify_signature_password("hunter2hunter2")
assert not srv.verify_signature_password("wrong")
print("PASS: signature created + password verifies")

# 3. Enroll a user
srv.set_user("alice", "alicepw")
ok, msg = srv.enroll_signature_user("alice", "hunter2hunter2")
assert ok, msg
ok, mac = srv.get_user_signature("alice", "hunter2hunter2")
assert ok and len(mac) == 64, (ok, mac)
assert srv.is_user_signature_enrolled("alice")
print("PASS: alice enrolled, handshake obtained")

# 4. Wrong password cannot enroll / cannot get handshake
ok, _ = srv.enroll_signature_user("alice", "nope")
assert not ok
ok, _ = srv.get_user_signature("alice", "nope")
assert not ok
print("PASS: wrong password rejected")

# 5. Signature-protected user cannot be deleted
assert srv.remove_user("alice") is False
assert "alice" in srv.list_users()
print("PASS: enrolled user protected from deletion")

# 6. Unenroll then delete
ok, msg = srv.unenroll_signature_user("alice", "wrongpw")
assert not ok
ok, msg = srv.unenroll_signature_user("alice", "hunter2hunter2")
assert ok, msg
assert srv.remove_user("alice") is True
print("PASS: unenroll requires correct password; then deletion works")

# Re-enroll for HTTP test
srv.set_user("alice", "alicepw")
srv.enroll_signature_user("alice", "hunter2hunter2")
_, mac = srv.get_user_signature("alice", "hunter2hunter2")

# 7. HTTP: start server and hit the endpoints
httpd = srv._start_server(8765) if hasattr(srv, "_start_server") else None
if httpd is None:
    httpd = srv.PhantomBoxServerHandler if False else None

from phantombox.server import ThreadingHTTPServer, PhantomBoxServerHandler
import phantombox.server as s

# Find the actual handler class name
cls = None
for name in dir(s):
    obj = getattr(s, name)
    if isinstance(obj, type) and "Handler" in name and hasattr(obj, "do_POST"):
        cls = obj
        print("handler class:", name)
        break
assert cls, "no handler found"

httpd = ThreadingHTTPServer(("127.0.0.1", 8765), cls)
t = threading.Thread(target=httpd.serve_forever, daemon=True)
t.start()

def post(path, payload):
    req = urllib.request.Request(
        "http://127.0.0.1:8765" + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())

def get(path):
    try:
        with urllib.request.urlopen("http://127.0.0.1:8765" + path) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())

# 7a. public status endpoint
code, body = get("/v1/signature/status")
assert code == 200 and body["exists"] and body["enrolled_count"] == 1, body
print("PASS: GET /v1/signature/status ->", body)

# 7b. signature login success -> 200
code, body = post("/v1/auth/signature-login",
                  {"username": "alice", "password": "alicepw", "signature": mac})
assert code == 200 and body.get("signature_verified") and body.get("token"), body
print("PASS: signature-login 200 OK, token issued")

# 7c. wrong signature -> 401
code, body = post("/v1/auth/signature-login",
                  {"username": "alice", "password": "alicepw", "signature": "0" * 64})
assert code == 401 and "Signature" in body.get("error", ""), body
print("PASS: wrong signature -> 401", body["message"])

# 7d. wrong password -> 401 invalid credentials
code, body = post("/v1/auth/signature-login",
                  {"username": "alice", "password": "bad", "signature": mac})
assert code == 401 and body.get("error") == "Invalid credentials", body
print("PASS: wrong password -> 401", body["message"])

# 7e. not-enrolled user -> 403
srv.set_user("bob", "bobpw")
code, body = post("/v1/auth/signature-login",
                  {"username": "bob", "password": "bobpw", "signature": mac})
assert code == 403 and body.get("error") == "Not enrolled", body
print("PASS: non-enrolled user -> 403", body["message"])

httpd.shutdown()
print("\nALL CHECKS PASSED")
