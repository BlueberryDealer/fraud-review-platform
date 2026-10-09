"""The Cognito pre sign-up trigger admits SIT addresses only."""

import importlib.util
import os
from pathlib import Path
import unittest
from unittest.mock import patch

PATH = Path(__file__).resolve().parents[1] / "src/infra/cognito-presignup/lambda_function.py"
spec = importlib.util.spec_from_file_location("presignup", PATH)
presignup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(presignup)


def event(email, source="PreSignUp_SignUp"):
    return {"triggerSource": source, "userPoolId": "ap-southeast-1_example",
            "request": {"userAttributes": {"email": email}},
            "response": {"autoConfirmUser": False, "autoVerifyEmail": False}}


class PreSignUpTests(unittest.TestCase):
    def test_student_and_staff_addresses_are_admitted_unchanged(self):
        for email in ("2501922@sit.singaporetech.edu.sg", "Jane.Tan@SingaporeTech.edu.sg"):
            original = event(email)
            self.assertEqual(presignup.lambda_handler(original, None), event(email))

    def test_other_and_look_alike_domains_are_refused(self):
        for email in ("someone@gmail.com", "x@sit.singaporetech.edu.sg.example.com",
                      "x@evil-singaporetech.edu.sg", "x@mail.singaporetech.edu.sg",
                      "x@singaporetech.edu.sg.", "x@sіt.singaporetech.edu.sg"):
            with self.subTest(email=email), self.assertRaises(ValueError):
                presignup.lambda_handler(event(email), None)

    def test_malformed_or_missing_addresses_are_refused(self):
        for email in (None, "", "no-at-sign", "@sit.singaporetech.edu.sg",
                      "a@b@sit.singaporetech.edu.sg", "has space@sit.singaporetech.edu.sg", 42):
            with self.subTest(email=email), self.assertRaises(ValueError):
                presignup.lambda_handler(event(email), None)

    def test_accounts_created_by_an_administrator_are_checked_too(self):
        with self.assertRaises(ValueError):
            presignup.lambda_handler(event("someone@gmail.com", "PreSignUp_AdminCreateUser"), None)

    def test_the_trigger_never_skips_email_verification(self):
        result = presignup.lambda_handler(event("2501922@sit.singaporetech.edu.sg"), None)
        self.assertFalse(result["response"]["autoConfirmUser"])
        self.assertFalse(result["response"]["autoVerifyEmail"])

    def test_allowed_domains_can_be_changed_without_code(self):
        with patch.dict(os.environ, {"ALLOWED_EMAIL_DOMAINS": "sit.singaporetech.edu.sg"}):
            with self.assertRaises(ValueError):
                presignup.lambda_handler(event("jane.tan@singaporetech.edu.sg"), None)
            presignup.lambda_handler(event("2501922@sit.singaporetech.edu.sg"), None)

    def test_the_refusal_message_tells_the_user_what_is_allowed(self):
        with self.assertRaises(ValueError) as raised:
            presignup.lambda_handler(event("someone@gmail.com"), None)
        self.assertIn("@sit.singaporetech.edu.sg", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
