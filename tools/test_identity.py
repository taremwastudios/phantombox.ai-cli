"""Unit and integration tests for PhantomBox Identity CLI features."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import phantombox.identity_store as ids
from phantombox.identity import (
    AuthClient,
    get_auth_base_url,
    get_live_identity_status,
    print_identity_status,
    run_identity_signout,
    run_terminal_signin,
)
from phantombox.identity_store import IdentityCredentialStore


class TestIdentityCredentialStore(unittest.TestCase):
    def setUp(self):
        self._temp_dir = tempfile.TemporaryDirectory()
        self._orig_dir = ids.CREDENTIALS_DIR
        self._orig_file = ids.CREDENTIALS_FILE
        ids.CREDENTIALS_DIR = Path(self._temp_dir.name)
        ids.CREDENTIALS_FILE = ids.CREDENTIALS_DIR / "identity.enc"
        IdentityCredentialStore.revoke()

    def tearDown(self):
        try:
            IdentityCredentialStore.revoke()
        finally:
            ids.CREDENTIALS_DIR = self._orig_dir
            ids.CREDENTIALS_FILE = self._orig_file
            self._temp_dir.cleanup()

    def test_save_load_revoke_lifecycle(self):
        self.assertFalse(IdentityCredentialStore.is_signed_in())
        self.assertIsNone(IdentityCredentialStore.get_token())

        token = "test_cli_token_secret_998877"
        user = {"user_id": "usr_dev_1", "public_id": "pub_dev_1", "email": "dev@phantombox.ai"}
        expires = "2026-12-31T23:59:59Z"

        IdentityCredentialStore.save_credential(token, user=user, expires_at=expires)

        self.assertTrue(IdentityCredentialStore.is_signed_in())
        self.assertEqual(IdentityCredentialStore.get_token(), token)

        loaded = IdentityCredentialStore.load_credential()
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["token"], token)
        self.assertEqual(loaded["user"]["public_id"], "pub_dev_1")
        self.assertEqual(loaded["user"]["user_id"], "usr_dev_1")
        self.assertEqual(loaded["expires_at"], expires)

        # Test Revoke
        revoked = IdentityCredentialStore.revoke()
        self.assertTrue(revoked)
        self.assertFalse(IdentityCredentialStore.is_signed_in())
        self.assertIsNone(IdentityCredentialStore.get_token())


class TestAuthClient(unittest.TestCase):
    def test_default_base_url(self):
        url = get_auth_base_url()
        self.assertEqual(url, "https://login.phantom-illusions-studio.com")

    @patch("phantombox.identity.httpx.Client")
    def test_lookup_endpoint(self, mock_client_cls):
        mock_client = MagicMock()
        mock_client_cls.return_value.__enter__.return_value = mock_client

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "success": True,
            "account_exists": False,
            "message": "Looks like you are a new user.",
        }
        mock_client.post.return_value = mock_resp

        client = AuthClient()
        ok, data, err = client.lookup("test@example.com")
        self.assertTrue(ok)
        self.assertFalse(data["account_exists"])
        self.assertIsNone(err)

    @patch("phantombox.identity.httpx.Client")
    def test_register_and_verify(self, mock_client_cls):
        mock_client = MagicMock()
        mock_client_cls.return_value.__enter__.return_value = mock_client

        # Register response
        mock_resp1 = MagicMock()
        mock_resp1.status_code = 202
        mock_resp1.json.return_value = {
            "success": True,
            "message": "Verification code sent successfully.",
        }
        mock_client.post.return_value = mock_resp1

        client = AuthClient()
        ok, data, err = client.register("new@example.com", "Password123!", "Password123!")
        self.assertTrue(ok)
        self.assertIsNone(err)

        # Register verify response
        mock_resp2 = MagicMock()
        mock_resp2.status_code = 200
        mock_resp2.json.return_value = {
            "success": True,
            "token": "tok_reg_123",
            "user": {"user_id": "u_1", "public_id": "p_1", "email": "new@example.com"},
        }
        mock_client.post.return_value = mock_resp2

        ok_v, data_v, err_v = client.register_verify("new@example.com", "123456")
        self.assertTrue(ok_v)
        self.assertEqual(data_v["token"], "tok_reg_123")

    @patch("phantombox.identity.httpx.Client")
    def test_login_and_verify(self, mock_client_cls):
        mock_client = MagicMock()
        mock_client_cls.return_value.__enter__.return_value = mock_client

        mock_resp1 = MagicMock()
        mock_resp1.status_code = 200
        mock_resp1.json.return_value = {"success": True, "message": "Code sent"}
        mock_client.post.return_value = mock_resp1

        client = AuthClient()
        ok, data, err = client.login("user@example.com")
        self.assertTrue(ok)

        mock_resp2 = MagicMock()
        mock_resp2.status_code = 200
        mock_resp2.json.return_value = {
            "success": True,
            "token": "tok_login_456",
            "user": {"user_id": "u_2", "public_id": "p_2", "email": "user@example.com"},
        }
        mock_client.post.return_value = mock_resp2

        ok_v, data_v, err_v = client.login_verify("user@example.com", "654321")
        self.assertTrue(ok_v)
        self.assertEqual(data_v["token"], "tok_login_456")

    @patch("phantombox.identity.httpx.Client")
    def test_session_and_logout(self, mock_client_cls):
        mock_client = MagicMock()
        mock_client_cls.return_value.__enter__.return_value = mock_client

        mock_resp_session = MagicMock()
        mock_resp_session.status_code = 200
        mock_resp_session.json.return_value = {
            "success": True,
            "user": {"user_id": "u_3", "public_id": "p_3", "email": "user@example.com"},
        }
        mock_client.get.return_value = mock_resp_session

        client = AuthClient()
        ok_s, data_s, err_s = client.get_session("tok_test")
        self.assertTrue(ok_s)
        self.assertEqual(data_s["user"]["public_id"], "p_3")

        mock_resp_logout = MagicMock()
        mock_resp_logout.status_code = 200
        mock_resp_logout.content = b'{"success":true}'
        mock_resp_logout.json.return_value = {"success": True}
        mock_client.post.return_value = mock_resp_logout

        ok_l, _, _ = client.logout("tok_test")
        self.assertTrue(ok_l)


class TestTerminalSigninFlow(unittest.TestCase):
    def setUp(self):
        self._temp_dir = tempfile.TemporaryDirectory()
        self._orig_dir = ids.CREDENTIALS_DIR
        self._orig_file = ids.CREDENTIALS_FILE
        ids.CREDENTIALS_DIR = Path(self._temp_dir.name)
        ids.CREDENTIALS_FILE = ids.CREDENTIALS_DIR / "identity.enc"
        IdentityCredentialStore.revoke()

    def tearDown(self):
        try:
            IdentityCredentialStore.revoke()
        finally:
            ids.CREDENTIALS_DIR = self._orig_dir
            ids.CREDENTIALS_FILE = self._orig_file
            self._temp_dir.cleanup()

    def test_new_user_registration_flow(self):
        mock_client = MagicMock(spec=AuthClient)
        mock_client.lookup.return_value = (True, {"account_exists": False}, None)
        mock_client.register.return_value = (
            True,
            {"message": "Verification code sent to email."},
            None,
        )
        mock_client.register_verify.return_value = (
            True,
            {
                "token": "sess_tok_new_user",
                "user": {
                    "user_id": "uid_abc_123",
                    "public_id": "pub_def_456",
                    "email": "newuser@example.com",
                },
                "expires_at": "2026-12-09T00:00:00Z",
            },
            None,
        )

        # Simulation answers for input:
        # 1. email: "newuser@example.com"
        # 2. password: "StrongPassword123!"
        # 3. confirm password: "StrongPassword123!"
        # 4. OTP: "123456"
        answers = [
            "newuser@example.com",
            "StrongPassword123!",
            "StrongPassword123!",
            "123456",
        ]
        input_queue = list(answers)

        def mock_input(prompt, is_pw=False):
            return input_queue.pop(0)

        logs = []
        result = run_terminal_signin(
            client=mock_client,
            feedback_callback=logs.append,
            input_callback=mock_input,
        )

        self.assertTrue(result)
        self.assertTrue(IdentityCredentialStore.is_signed_in())
        self.assertEqual(IdentityCredentialStore.get_token(), "sess_tok_new_user")
        user = IdentityCredentialStore.get_user_info()
        self.assertEqual(user.get("user_id"), "uid_abc_123")
        self.assertEqual(user.get("public_id"), "pub_def_456")
        self.assertEqual(user.get("email"), "newuser@example.com")

        # Verify welcome message content
        all_logs = " ".join(logs)
        self.assertIn("Looks like you're a new user. We welcome you", all_logs)
        self.assertIn("Welcome newuser@example.com.", all_logs)
        self.assertIn("Your User Id is uid_abc_123", all_logs)
        self.assertIn("Your Public Id is pub_def_456", all_logs)

    def test_existing_user_login_flow(self):
        mock_client = MagicMock(spec=AuthClient)
        mock_client.lookup.return_value = (True, {"account_exists": True}, None)
        mock_client.login.return_value = (
            True,
            {"message": "Verification code sent to your email."},
            None,
        )
        mock_client.login_verify.return_value = (
            True,
            {
                "token": "sess_tok_existing_user",
                "user": {
                    "user_id": "uid_exist_789",
                    "public_id": "pub_exist_012",
                    "email": "existing@example.com",
                },
                "expires_at": "2026-12-09T00:00:00Z",
            },
            None,
        )

        # Simulation answers:
        # 1. email: "existing@example.com"
        # 2. password: "SecretPassword123!"
        # 3. OTP: "654321"
        answers = [
            "existing@example.com",
            "SecretPassword123!",
            "654321",
        ]
        input_queue = list(answers)

        def mock_input(prompt, is_pw=False):
            return input_queue.pop(0)

        logs = []
        result = run_terminal_signin(
            client=mock_client,
            feedback_callback=logs.append,
            input_callback=mock_input,
        )

        self.assertTrue(result)
        self.assertTrue(IdentityCredentialStore.is_signed_in())
        self.assertEqual(IdentityCredentialStore.get_token(), "sess_tok_existing_user")
        user = IdentityCredentialStore.get_user_info()
        self.assertEqual(user.get("user_id"), "uid_exist_789")
        self.assertEqual(user.get("public_id"), "pub_exist_012")

        all_logs = " ".join(logs)
        mock_client.login.assert_called_once_with("existing@example.com", password="SecretPassword123!")
        self.assertIn("Welcome existing@example.com.", all_logs)
        self.assertIn("Your User Id is uid_exist_789", all_logs)
        self.assertIn("Your Public Id is pub_exist_012", all_logs)

    def test_already_signed_in_guard(self):
        # Pre-seed credentials
        IdentityCredentialStore.save_credential(
            "active_sess_tok",
            user={
                "user_id": "uid_stored_1",
                "public_id": "pub_stored_1",
                "email": "cached@example.com",
            },
        )

        mock_client = MagicMock(spec=AuthClient)
        mock_client.get_session.return_value = (
            True,
            {
                "success": True,
                "user": {
                    "user_id": "uid_stored_1",
                    "public_id": "pub_stored_1",
                    "email": "cached@example.com",
                },
                "expires_at": "2026-12-09T00:00:00Z",
            },
            None,
        )

        logs = []
        result = run_terminal_signin(
            client=mock_client,
            feedback_callback=logs.append,
            input_callback=lambda prompt, is_pw=False: "new@example.com",
        )

        self.assertTrue(result)
        # Sign-in should have been rejected without asking email or looking up
        mock_client.lookup.assert_not_called()
        mock_client.login.assert_not_called()
        mock_client.register.assert_not_called()
        all_logs = " ".join(logs)
        self.assertIn("Already signed in as cached@example.com", all_logs)

    def test_status_display_fetches_from_server(self):
        IdentityCredentialStore.save_credential(
            "test_session_active",
            user={"email": "status@example.com"},
        )

        mock_client = MagicMock(spec=AuthClient)
        mock_client.get_session.return_value = (
            True,
            {
                "success": True,
                "user": {
                    "user_id": "server_uid_999",
                    "public_id": "server_pub_888",
                    "email": "status@example.com",
                },
            },
            None,
        )
        mock_client.get_wallet.return_value = (
            True,
            {
                "balance": "150.000000000",
                "available_balance": "99.500000000",
                "currency": "USD",
            },
            None,
        )

        logs = []
        print_identity_status(client=mock_client, feedback_callback=logs.append)
        all_logs = " ".join(logs)
        mock_client.get_session.assert_called_once_with("test_session_active")
        mock_client.get_wallet.assert_called_once_with("test_session_active")
        self.assertIn("User Id: [bold]server_uid_999[/bold]", all_logs)
        self.assertIn("Public Id: [bold]server_pub_888[/bold]", all_logs)
        self.assertIn("Username: [bold]status@example.com[/bold]", all_logs)
        self.assertIn("Wallet Balance: [bold]150.00 USD", all_logs)
        self.assertIn("Available Balance: [bold]99.50 USD", all_logs)
        self.assertIn("Currency: [bold]USD", all_logs)

    def test_status_display_wallet_unavailable(self):
        IdentityCredentialStore.save_credential(
            "test_session_active",
            user={"email": "status@example.com"},
        )

        mock_client = MagicMock(spec=AuthClient)
        mock_client.get_session.return_value = (
            True,
            {
                "success": True,
                "user": {
                    "user_id": "server_uid_999",
                    "public_id": "server_pub_888",
                    "email": "status@example.com",
                },
            },
            None,
        )
        mock_client.get_wallet.return_value = (False, {}, "Wallet information unavailable (HTTP 500)")

        logs = []
        print_identity_status(client=mock_client, feedback_callback=logs.append)
        all_logs = " ".join(logs)
        self.assertIn("User Id: [bold]server_uid_999[/bold]", all_logs)
        self.assertIn("Wallet: [yellow]Unavailable[/yellow]", all_logs)
        self.assertIn("Wallet information unavailable", all_logs)

    def test_get_live_identity_status(self):
        # When not signed in
        self.assertIsNone(get_live_identity_status())

        # When signed in
        IdentityCredentialStore.save_credential(
            "tok_active_live",
            user={"email": "live@example.com"},
        )
        mock_client = MagicMock(spec=AuthClient)
        mock_client.get_session.return_value = (
            True,
            {
                "success": True,
                "user": {
                    "user_id": "uid_live_123",
                    "public_id": "pub_live_456",
                    "email": "live@example.com",
                },
            },
            None,
        )
        res = get_live_identity_status(client=mock_client)
        self.assertIsNotNone(res)
        self.assertEqual(res["user_id"], "uid_live_123")
        self.assertEqual(res["public_id"], "pub_live_456")
        self.assertEqual(res["email"], "live@example.com")

    def test_signout_flow(self):
        IdentityCredentialStore.save_credential(
            "tok_to_logout",
            user={"email": "logout@example.com"},
        )
        self.assertTrue(IdentityCredentialStore.is_signed_in())

        mock_client = MagicMock(spec=AuthClient)
        mock_client.logout.return_value = (True, {"success": True}, None)

        logs = []
        ok = run_identity_signout(client=mock_client, feedback_callback=logs.append)
        self.assertTrue(ok)
        mock_client.logout.assert_called_once_with("tok_to_logout")
        self.assertFalse(IdentityCredentialStore.is_signed_in())


if __name__ == "__main__":
    unittest.main()
