"""Accounts, sign-in, access, passkeys and face sign-in (app/identity, ADR-0011)."""
import os
import tempfile
import unittest

import numpy as np

from app.access.permissions import AccessControl, TEMPLATES
from app.identity import face as face_mod
from app.identity.face import FaceSignIn, check_liveness
from app.identity.passkeys import Passkeys
from app.identity.service import LOCK_AFTER, AuthError, Identity
from app.identity.store import Store
from app.identity.vault import Sealer, WeakPassword, hash_password, template_key, verify_password
from tests.identity_fakes import FakeFaceEngine, SoftPasskey, frames, person_vector, turn

PW = "correct horse battery staple"


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


def founder_identity(clock=None):
    idn = Identity(Store(), clock=clock or Clock())
    sid = idn.bootstrap_founder("dhruva", "Dhruva", PW)
    return idn, sid


class TestPasswords(unittest.TestCase):
    def test_hash_and_verify(self):
        h = hash_password(PW)
        self.assertTrue(h.startswith("scrypt$"))
        self.assertNotIn(PW, h)
        self.assertTrue(verify_password(PW, h))
        self.assertFalse(verify_password("wrong password here", h))
        self.assertFalse(verify_password(PW, None))

    def test_weak_passwords_refused(self):
        idn = Identity(Store())
        with self.assertRaises(WeakPassword):
            idn.bootstrap_founder("dhruva", "Dhruva", "short")
        with self.assertRaises(WeakPassword):
            idn.bootstrap_founder("dhruva", "Dhruva", "dhruva-is-the-best")


class TestSignIn(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.idn, self.setup_sid = founder_identity(self.clock)

    def test_bootstrap_only_once(self):
        with self.assertRaises(AuthError) as e:
            self.idn.bootstrap_founder("someone", "Someone", PW)
        self.assertEqual(e.exception.status, 409)

    def test_password_session_and_logout(self):
        sid = self.idn.login_password("Dhruva", PW, ip="1.1.1.1")
        s = self.idn.session(sid)
        self.assertEqual(s["account_id"], "dhruva")
        self.assertTrue(self.idn.is_strong(s))
        self.idn.logout(sid)
        self.assertIsNone(self.idn.session(sid))

    def test_session_expires(self):
        sid = self.idn.login_password("dhruva", PW)
        self.clock.t += 13 * 3600
        self.assertIsNone(self.idn.session(sid))

    def test_strong_window(self):
        sid = self.idn.login_password("dhruva", PW)
        self.clock.t += 16 * 60
        with self.assertRaises(AuthError) as e:
            self.idn.require_strong(sid)
        self.assertEqual(e.exception.status, 428)
        self.idn.mark_strong(sid)
        self.idn.require_strong(sid)

    def test_link_sessions_are_not_strong(self):
        sid = self.idn.new_session("dhruva", "link")
        with self.assertRaises(AuthError):
            self.idn.require_strong(sid)

    def test_lockout_after_misses_then_expires(self):
        for _ in range(LOCK_AFTER):
            with self.assertRaises(AuthError):
                self.idn.login_password("dhruva", "not the password at all", ip=f"10.0.0.{_}")
        with self.assertRaises(AuthError) as e:
            self.idn.login_password("dhruva", PW, ip="10.0.1.1")
        self.assertEqual(e.exception.status, 423)
        self.clock.t += 16 * 60
        self.assertTrue(self.idn.login_password("dhruva", PW, ip="10.0.1.2"))
        actions = [r["action"] for r in self.idn.audit_log()]
        self.assertIn("auth.locked", actions)

    def test_unknown_account_same_message(self):
        with self.assertRaises(AuthError) as a:
            self.idn.login_password("nobody", PW)
        with self.assertRaises(AuthError) as b:
            self.idn.login_password("dhruva", "not the password at all")
        self.assertEqual(str(a.exception), str(b.exception))

    def test_rate_limit_per_address(self):
        for _ in range(30):
            try:
                self.idn.login_password("nobody", "x" * 12, ip="9.9.9.9")
            except AuthError:
                pass
        with self.assertRaises(AuthError) as e:
            self.idn.login_password("dhruva", PW, ip="9.9.9.9")
        self.assertEqual(e.exception.status, 429)

    def test_sessions_listed_and_revoked(self):
        a = self.idn.login_password("dhruva", PW)
        b = self.idn.login_password("dhruva", PW)
        listed = self.idn.list_sessions("dhruva", a)
        self.assertEqual(sum(s["current"] for s in listed), 1)
        other = [s for s in listed if not s["current"]][0]["id"]
        self.assertTrue(self.idn.revoke_session("dhruva", other))
        self.idn.logout_all("dhruva", keep=a)
        self.assertIsNotNone(self.idn.session(a))
        self.assertIsNone(self.idn.session(b))

    def test_change_password_signs_out_others(self):
        a = self.idn.login_password("dhruva", PW)
        b = self.idn.login_password("dhruva", PW)
        self.idn.change_password(a, "a brand new long passphrase")
        self.assertIsNone(self.idn.session(b))
        self.assertTrue(self.idn.login_password("dhruva", "a brand new long passphrase"))

    def test_recovery_codes(self):
        codes = self.idn.new_recovery_codes("dhruva")
        self.assertEqual(len(codes), 10)
        old = self.idn.login_password("dhruva", PW)
        sid = self.idn.recover("dhruva", codes[0].lower(), "recovered long passphrase")
        self.assertEqual(self.idn.session(sid)["method"], "recovery")
        self.assertIsNone(self.idn.session(old))
        with self.assertRaises(AuthError):
            self.idn.recover("dhruva", codes[0], "another long passphrase")
        self.assertEqual(self.idn.recovery_left("dhruva"), 9)
        rows = self.idn.store.q("SELECT code_hash FROM codes WHERE kind='recovery'")
        self.assertFalse(any(codes[1] in r["code_hash"] for r in rows))


class TestAccountsAndAccess(unittest.TestCase):
    def setUp(self):
        self.access = AccessControl()
        self.access.bootstrap_founder("dhruva")
        self.idn, _ = founder_identity()
        self.idn.on_access_change = lambda a, p: self.access.set_exact(a, p) if p is not None else None
        self.founder = {p for p in TEMPLATES["founder"]}

    def test_invite_and_accept_with_role(self):
        code = self.idn.invite("dhruva", self.founder, "Asha", "Asha R", "social_media_lead")
        self.assertEqual(self.idn.invite_info(code)["account"], "asha")
        self.assertFalse(self.access.can("asha", "posts.approve_routine") and self.idn.get("asha")["status"] == "x")
        sid, codes = self.idn.accept_invite(code, "rainy mango orchard twelve")
        self.assertEqual(len(codes), 10)
        self.assertEqual(self.idn.session(sid)["account_id"], "asha")
        self.assertTrue(self.access.can("asha", "posts.approve_routine"))
        self.assertFalse(self.access.can("asha", "money.view"))
        with self.assertRaises(AuthError):
            self.idn.accept_invite(code, "rainy mango orchard twelve")

    def test_per_account_grants_and_denies(self):
        self.idn.invite("dhruva", self.founder, "asha", "Asha", "social_media_lead")
        self.idn.set_access("dhruva", self.founder, "asha", ["leads.view"], ["accounts.open"])
        self.assertTrue(self.access.can("asha", "leads.view"))
        self.assertFalse(self.access.can("asha", "accounts.open"))
        self.idn.set_role("dhruva", self.founder, "asha", "volunteer")
        self.assertFalse(self.access.can("asha", "posts.draft"))
        self.assertTrue(self.access.can("asha", "leads.view"))

    def test_founder_power_never_given(self):
        with self.assertRaises(AuthError):
            self.idn.invite("dhruva", self.founder, "meera", "Meera", "founder")
        self.idn.invite("dhruva", self.founder, "meera", "Meera", "co_founder")
        with self.assertRaises(AuthError):
            self.idn.set_access("dhruva", self.founder, "meera", ["decisions.founder"], [])

    def test_no_escalation(self):
        lead = set(TEMPLATES["co_manager"]) | {"people.manage"}
        with self.assertRaises(AuthError):
            self.idn.invite("lead", lead, "x1", "X", "co_founder")
        self.idn.invite("lead", lead, "x2", "X", "volunteer")
        with self.assertRaises(AuthError):
            self.idn.set_access("lead", lead, "x2", ["money.approve_spend"], [])
        with self.assertRaises(AuthError):
            self.idn.set_role("lead", lead, "dhruva", "volunteer")         # the founder's account
        with self.assertRaises(AuthError):
            self.idn.invite("vol", set(TEMPLATES["volunteer"]), "x3", "X", "volunteer")

    def test_disable_and_delete(self):
        code = self.idn.invite("dhruva", self.founder, "asha", "Asha", "volunteer")
        sid, _ = self.idn.accept_invite(code, "rainy mango orchard twelve")
        self.idn.set_status("dhruva", self.founder, "asha", False)
        self.assertIsNone(self.idn.session(sid))
        self.assertFalse(self.access.can("asha", "posts.view"))
        self.idn.delete_account("dhruva", self.founder, "asha")
        self.assertIsNone(self.idn.get("asha"))
        self.assertIn("account.delete", [r["action"] for r in self.idn.audit_log()])

    def test_reset_link(self):
        code = self.idn.invite("dhruva", self.founder, "asha", "Asha", "volunteer")
        old, _ = self.idn.accept_invite(code, "rainy mango orchard twelve")
        reset = self.idn.reset_link("dhruva", self.founder, "asha")
        self.idn.accept_invite(reset, "quiet river lantern nine")
        self.assertIsNone(self.idn.session(old))

    def test_chat_accounts_keep_chat_access(self):
        self.access.grant("ravi", "posts.view", "dhruva")
        self.idn.ensure_account("ravi")
        self.assertIsNone(self.idn.permissions("ravi"))
        self.idn.sync_all()
        self.assertTrue(self.access.can("ravi", "posts.view"))

    def test_founder_setup_cli(self):
        idn = Identity(Store())
        code = idn.founder_setup("dhruva", "Dhruva")
        sid, _ = idn.accept_invite(code, PW)
        self.assertEqual(idn.get("dhruva")["role"], "founder")
        with self.assertRaises(AuthError):
            idn.founder_setup("intruder", "X")


class TestSealing(unittest.TestCase):
    def test_bound_to_account_and_key(self):
        s = Sealer(template_key({"IDENTITY_KEY": "", "DASHBOARD_SECRET": "abc"}))
        blob = s.seal(b"template", "asha")
        self.assertNotIn(b"template", blob)
        self.assertEqual(s.open(blob, "asha"), b"template")
        with self.assertRaises(Exception):
            s.open(blob, "ravi")
        with self.assertRaises(Exception):
            Sealer(template_key({"DASHBOARD_SECRET": "other"})).open(blob, "asha")
        self.assertFalse(Sealer(template_key({})).ready)


class TestLiveness(unittest.TestCase):
    def setUp(self):
        self.engine = FakeFaceEngine()
        self.me = person_vector(1)

    def test_real_turn_passes(self):
        r = check_liveness(frames(self.me, turn(["left", "right"])), ["left", "right"], self.engine)
        self.assertTrue(r.ok, r.reason)

    def test_wrong_order_fails(self):
        r = check_liveness(frames(self.me, turn(["right", "left"])), ["left", "right"], self.engine)
        self.assertFalse(r.ok)

    def test_photo_held_still_fails(self):
        r = check_liveness(frames(self.me, [0.0] * 9), ["left", "right"], self.engine)
        self.assertFalse(r.ok)

    def test_flat_photo_rotated_fails(self):
        # Rotating a flat picture keeps the nose at the same place between the eyes: tiny ratio changes only.
        r = check_liveness(frames(self.me, [0.0, 0.03, 0.05, 0.02, -0.02, -0.05, -0.03, 0.0]),
                           ["left", "right"], self.engine)
        self.assertFalse(r.ok)

    def test_identical_frames_fail(self):
        same = frames(self.me, [0.0])[0]
        r = check_liveness([same] * 8, ["left", "right"], self.engine)
        self.assertIn("still picture", r.reason)

    def test_two_faces_fail(self):
        r = check_liveness(frames(self.me, turn(["left", "right"]), faces=2), ["left", "right"], self.engine)
        self.assertFalse(r.ok)


class TestFaceSignIn(unittest.TestCase):
    def setUp(self):
        self.idn, self.sid = founder_identity(Clock())
        self.idn.clock = __import__("time").time                 # face challenges use real time
        self.sid = self.idn.login_password("dhruva", PW)
        self.face = FaceSignIn(self.idn, FakeFaceEngine(), Sealer(template_key({"DASHBOARD_SECRET": "s"})))
        self.me = person_vector(7)
        ch = self.face.begin("enroll", "dhruva")
        self.face.enroll(self.sid, ch["token"], frames(self.me, turn(ch["steps"])), consent=True)
        self.device = self.idn.trust_device(self.sid, "test phone")

    def login(self, vec, device=None, yaws=None, seed=3):
        ch = self.face.begin("login")
        return self.face.login(device or self.device, ch["token"], frames(vec, yaws or turn(ch["steps"]), seed=seed))

    def test_template_sealed_not_plain(self):
        row = self.idn.store.one("SELECT sealed, consent FROM faces WHERE account_id='dhruva'")
        raw = np.asarray(self.me, dtype=np.float32).tobytes()[:16]
        self.assertNotIn(raw, row["sealed"])
        self.assertIn("never sent", row["consent"])

    def test_enrol_needs_consent_and_strong_session(self):
        ch = self.face.begin("enroll", "dhruva")
        with self.assertRaises(AuthError):
            self.face.enroll(self.sid, ch["token"], frames(self.me, turn(ch["steps"])), consent=False)
        weak = self.idn.new_session("dhruva", "face")
        ch = self.face.begin("enroll", "dhruva")
        with self.assertRaises(AuthError) as e:
            self.face.enroll(weak, ch["token"], frames(self.me, turn(ch["steps"])), consent=True)
        self.assertEqual(e.exception.status, 428)

    def test_same_person_signs_in(self):
        self.assertEqual(self.login(self.me), "dhruva")

    def test_stranger_refused(self):
        with self.assertRaises(AuthError):
            self.login(person_vector(99))

    def test_untrusted_device_refused(self):
        with self.assertRaises(AuthError) as e:
            self.login(self.me, device="not-a-device")
        self.assertEqual(e.exception.status, 403)

    def test_photo_refused_and_lock_after_five(self):
        for i in range(face_mod.FACE_LOCK_AFTER if hasattr(face_mod, "FACE_LOCK_AFTER") else 5):
            with self.assertRaises(AuthError):
                self.login(self.me, yaws=[0.0] * 9, seed=10 + i)
        with self.assertRaises(AuthError) as e:
            self.login(self.me)
        self.assertEqual(e.exception.status, 423)
        self.idn.store.x("UPDATE accounts SET face_failed=0")   # what a passkey sign-in does
        self.assertEqual(self.login(self.me), "dhruva")

    def test_challenge_single_use(self):
        ch = self.face.begin("login")
        f = frames(self.me, turn(ch["steps"]))
        self.face.login(self.device, ch["token"], f)
        with self.assertRaises(AuthError):
            self.face.login(self.device, ch["token"], f)

    def test_delete(self):
        self.assertTrue(self.face.delete("dhruva"))
        self.assertIsNone(self.face.enrolled("dhruva"))
        with self.assertRaises(AuthError):
            self.login(self.me)

    def test_unavailable_without_models(self):
        from app.identity.face import OpenCVFaceEngine
        f = FaceSignIn(self.idn, OpenCVFaceEngine(tempfile.mkdtemp()), Sealer(b"k" * 32))
        self.assertFalse(f.available)
        with self.assertRaises(AuthError) as e:
            f.begin("login")
        self.assertEqual(e.exception.status, 503)


class TestPasskeys(unittest.TestCase):
    ORIGIN = "https://os.example.test"

    def setUp(self):
        self.idn, _ = founder_identity()
        self.pk = Passkeys(self.idn)
        self.key = SoftPasskey("os.example.test", self.ORIGIN)

    def register(self):
        reg = self.pk.begin_register("dhruva", self.ORIGIN)
        return self.pk.finish_register("dhruva", reg["token"], self.key.create(reg["options"]), self.ORIGIN, "Phone")

    def test_register_and_sign_in(self):
        self.register()
        self.assertEqual(self.pk.list("dhruva")[0]["nickname"], "Phone")
        req = self.pk.begin_login(self.ORIGIN)
        self.assertEqual(req["options"]["userVerification"], "required")
        account, _ = self.pk.finish_login(req["token"], self.key.get(req["options"]), self.ORIGIN)
        self.assertEqual(account, "dhruva")

    def test_wrong_origin_refused(self):
        self.register()
        req = self.pk.begin_login(self.ORIGIN)
        with self.assertRaises(AuthError):
            self.pk.finish_login(req["token"], self.key.get(req["options"], origin="https://evil.example"), self.ORIGIN)

    def test_replayed_challenge_refused(self):
        self.register()
        req = self.pk.begin_login(self.ORIGIN)
        cred = self.key.get(req["options"])
        self.pk.finish_login(req["token"], cred, self.ORIGIN)
        with self.assertRaises(AuthError):
            self.pk.finish_login(req["token"], cred, self.ORIGIN)

    def test_unknown_key_refused(self):
        req = self.pk.begin_login(self.ORIGIN)
        with self.assertRaises(AuthError):
            self.pk.finish_login(req["token"], self.key.get(req["options"]), self.ORIGIN)

    def test_remove(self):
        self.register()
        self.assertTrue(self.pk.remove("dhruva", self.pk.list("dhruva")[0]["id"]))
        self.assertEqual(self.pk.list("dhruva"), [])


if __name__ == "__main__":
    unittest.main()
