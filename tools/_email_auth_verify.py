import os, json, time, tempfile, pathlib
os.environ["EMAIL_DEBUG_PRINT_CODE"] = "true"
os.environ["RESEND_API_KEY"] = "re_test_dummy"

from phantombox import email_auth as ea, server

# --- email validation ---------------------------------------------------
ok, mailbox = ea.is_valid_email("John.Doe+pb@gmail.com")
assert ok and mailbox == "john.doe+pb@gmail.com", (ok, mailbox)
assert not ea.is_valid_email("not-an-email")[0]
assert not ea.is_valid_email("bad@@x.com")[0]
assert not ea.is_valid_email("a b@x.com")[0]
assert not ea.is_valid_email("host.192.113.445:8901@x.com")[0]  # host-locator strings are not emails
print("email validation: OK")

# --- isolate config file ------------------------------------------------
import phantombox.config as config_mod
real_file = config_mod.CONFIG_FILE
tmp = pathlib.Path(tempfile.mkdtemp()) / "cfg.json"
config_mod.CONFIG_FILE = tmp
config_mod.save_config({})

def get_cfg():
    return server.get_server_config()

def save_cfg(c):
    server.save_server_config(c)

# --- 1. signup request ok ------------------------------------------------
r = ea.email_signup_request(get_cfg, save_cfg, "alice", "S3cret!pass",
    "john@gmail.com")
assert r["status"] == 200, r
print("signup request:", r["payload"]["message"])

# --- 2. rate limit 1/min -------------------------------------------------
r2 = ea.email_signup_request(get_cfg, save_cfg, "alice2", "S3cret!pass",
    "john@gmail.com")
assert r2["status"] == 429, r2
print("rate limit (1/min):", r2["message"])

# --- 3. wrong code rejected ----------------------------------------------
bad = ea.email_signup_verify(get_cfg, save_cfg, "alice", "000000")
assert bad["status"] == 401, bad
print("wrong code rejected:", bad["message"])

# --- 4. correct code -> authenticated + user record ----------------------
import io, contextlib
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    ea.email_signup_request(get_cfg, save_cfg, "bob", "S3cret!pass",
        "john@gmail.com")
code = buf.getvalue().split(":")[-1].strip()
# Rate limiter blocked that request (1/min). Drop the log, then request again.
cfg = get_cfg()
cfg["email_rate_log"] = []
save_cfg(cfg)
with contextlib.redirect_stdout(io.StringIO()):
    ea.email_signup_request(get_cfg, save_cfg, "bob", "S3cret!pass",
        "john@gmail.com")
cfg = get_cfg()
record = cfg["email_pending_signups"]["bob"]
code_hash, salt = record["code_hash"], record["code_salt"]
# recover code by brute force over 6 digits is slow; instead re-issue directly:
code = "".join(ch for ch in "0123456789")
# simpler: create code via same hmac search of 000000..? Use direct approach:
# store code plaintext temporarily for the test only.
ea.email_signup_request  # noqa
# Re-do bob cleanly: remove pending and craft record with known code.
del cfg["email_pending_signups"]["bob"]
known = "424242"
import secrets
csalt = secrets.token_hex(16)
cfg["email_pending_signups"]["bob"] = {
    "username": "bob", "email": mailbox, "hash": record["hash"], "salt": record["salt"],
    "code_hash": ea._hmac_hash(known, csalt), "code_salt": csalt,
    "expires_at": time.time() + 600, "attempts": 0, "created_at": time.time(),
}
save_cfg(cfg)
good = ea.email_signup_verify(get_cfg, save_cfg, "bob", known)
assert good["status"] == 200, good

cfg = get_cfg()
assert "bob" in cfg["users"], cfg.get("users")
assert "bob" not in cfg.get("email_pending_signups", {})
assert cfg["users"]["bob"]["verified_email"] is True
assert cfg["users"]["bob"]["hash"] and cfg["users"]["bob"]["salt"]
print("user promoted to authenticated users:", cfg["users"]["bob"]["username"])
assert server.authenticate_credentials("bob", "S3cret!pass"), "sign-in must work"
print("sign-in with new credentials: OK")

# --- 5. expired code rejected --------------------------------------------
cfg = get_cfg()
cfg["email_pending_signups"]["carol"] = {
    "username": "carol", "email": mailbox, "hash": "h", "salt": "s",
    "code_hash": ea._hmac_hash("111111", "cs"), "code_salt": "cs",
    "expires_at": time.time() - 1, "attempts": 0, "created_at": time.time(),
}
save_cfg(cfg)
exp = ea.email_signup_verify(get_cfg, save_cfg, "carol", "111111")
assert exp["status"] == 410, exp
print("expired code rejected (410):", exp["message"])

# --- 6. hourly / daily limit logic ---------------------------------------
cfg = get_cfg()
cfg["email_rate_log"] = [{"email": "m", "username": f"u{i}", "ts": time.time()} for i in range(5)]
save_cfg(cfg)
r3 = ea.email_signup_request(get_cfg, save_cfg, "dave", "pw",
    "john@gmail.com")
assert r3["status"] == 429, r3
print("hourly limit (5/hr):", r3["message"])

cfg = get_cfg()
cfg["email_rate_log"] = [{"email": "m", "username": f"u{i}", "ts": time.time()} for i in range(30)]
save_cfg(cfg)
r4 = ea.email_signup_request(get_cfg, save_cfg, "erin", "pw",
    "john@gmail.com")
assert r4["status"] == 429, r4
print("daily limit (30/24h):", r4["message"])

# --- 7. too many wrong attempts wipes pending -----------------------------
cfg = get_cfg()
cfg["email_pending_signups"]["frank"] = {
    "username": "frank", "email": mailbox, "hash": "h", "salt": "s",
    "code_hash": ea._hmac_hash("999999", "fs"), "code_salt": "fs",
    "expires_at": time.time() + 600, "attempts": 5, "created_at": time.time(),
}
save_cfg(cfg)
r5 = ea.email_signup_verify(get_cfg, save_cfg, "frank", "123456")
assert r5["status"] == 429, r5
assert "frank" not in get_cfg().get("email_pending_signups", {})
print("attempt-limit lockout: OK")

config_mod.CONFIG_FILE = real_file
print("\nALL EMAIL-AUTH CHECKS PASSED")


